"""Pekerja agent balasan yang menjalankan LangGraph di luar jalur webhook."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core import constants
from app.db.session import session_scope
from app.modules.agents.repository import AgentRepository
from app.modules.agents.whatsapp_reply.graph import build_reply_graph
from app.modules.agents.whatsapp_reply.pipeline_client import AilenePipelineClient
from app.modules.agents.whatsapp_reply.repository import AgentReplyRepository, ClaimedReply
from app.modules.memory.service import CustomerMemory
from app.modules.meta.repository import MetaConnectionRepository
from app.modules.whatsapp.entity import DIRECTION_OUTBOUND, SENDER_TYPE_AGENT, WaLead
from app.modules.whatsapp.meta_client import MetaMessageClient
from app.modules.whatsapp.repository import WaChatRepository
from app.shared.agent_cache import AgentCache

logger = logging.getLogger(__name__)
SWEEP_SECONDS = 0.5
STUCK_MINUTES = 5
MAX_ATTEMPTS = 5
BATCH_SIZE = 10
MAX_TEXT_LENGTH = 4096
MAX_REPLY_BUBBLES = 2
MAX_KNOWLEDGE_CHARS = 64000
CUSTOMER_WINDOW = timedelta(hours=24)


def _wib_tz():
    try:
        return ZoneInfo(constants.STAT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone(timedelta(hours=7))


def _format_transcript(chats: list) -> str:
    """Sertakan waktu tiap pesan agar AI membedakan percakapan baru dari riwayat lama."""
    tz = _wib_tz()
    lines: list[str] = []
    for chat in reversed(chats):
        role = "Pelanggan" if chat.direction == "inbound" else "Tim"
        body = chat.message or f"[{chat.type}]"
        created_at = getattr(chat, "created_at", None)
        if isinstance(created_at, datetime):
            dt = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
            prefix = f"[{dt.astimezone(tz).strftime('%Y-%m-%d %H:%M')} WIB] "
        else:
            prefix = ""
        lines.append(f"{prefix}{role}: {body}")
    return "\n".join(lines)[-8000:]


def _reply_bodies(decision) -> list[str]:
    bodies = [
        item.strip()[:MAX_TEXT_LENGTH]
        for item in decision.messages
        if isinstance(item, str) and item.strip()
    ]
    if not bodies and decision.message.strip():
        bodies = [decision.message.strip()[:MAX_TEXT_LENGTH]]
    return bodies[:MAX_REPLY_BUBBLES]


def _transfer_bodies(decision, conv) -> list[str]:
    bodies = _reply_bodies(decision)
    if bodies:
        return bodies
    name = (conv.full_name or "").strip().split()[0] if conv.full_name else ""
    greeting = f"Baik, {name}." if name else "Baik."
    return [f"{greeting} Saya alihkan ke staf lain untuk membantu lebih lanjut."]


class AgentReplyWorker:
    def __init__(
        self,
        *,
        messages: MetaMessageClient,
        cache: AgentCache,
        pipelines: AilenePipelineClient,
        memory: CustomerMemory,
    ) -> None:
        self._messages = messages
        self._cache = cache
        self._pipelines = pipelines
        self._memory = memory
        self._graph = build_reply_graph()

    async def run_forever(self) -> None:
        while True:
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("agent reply: sweep gagal")
            await asyncio.sleep(SWEEP_SECONDS)

    async def sweep(self) -> int:
        async with session_scope() as session:
            repo = AgentReplyRepository(session)
            unknown = await repo.mark_unknown_stale(STUCK_MINUTES)
            jobs = await repo.claim_due(BATCH_SIZE, STUCK_MINUTES)
            await session.commit()
        if unknown:
            logger.warning("agent reply: %s kirim tidak diketahui hasilnya", unknown)
        await asyncio.gather(*(self._process(job) for job in jobs))
        return len(jobs)

    async def _process(self, job: ClaimedReply) -> None:
        sending = False
        try:
            context = await self._load(job)
            if context is None:
                await self._finish(job)
                return
            conv, config, transcript, knowledge, connection, company_name = context
            if not connection.access_token:
                raise RuntimeError("active WhatsApp connection has no access token")
            pipeline = None
            if connection.tenant_slug == "ailene" and self._pipelines.enabled:
                pipeline = await self._pipelines.context(job.conv_id)
            memory = await self._memory.recall(conv_id=job.conv_id, query=transcript)
            state = await self._graph.ainvoke(
                {
                    "provider": config["provider"],
                    "api_model": config["api_model"],
                    "name": config["name"],
                    "personality": config.get("personality"),
                    "system_prompt": config["system_prompt"],
                    "transfer_conditions": config["transfer_conditions"],
                    "transcript": transcript,
                    "knowledge": knowledge,
                    "memory": memory,
                    "customer_name": (conv.full_name or "").strip(),
                    "company_name": company_name,
                    "pipeline": pipeline,
                }
            )
            if state.get("error"):
                raise RuntimeError(state["error"])
            decision = state.get("decision")
            if decision is not None:
                logger.info(
                    "agent reply: conv_id=%s action=%s pipeline_stage=%s reason=%s",
                    job.conv_id,
                    decision.action,
                    decision.pipeline_stage,
                    decision.reason,
                )
            if decision is not None and pipeline is not None and decision.pipeline_stage:
                async with session_scope() as session:
                    repo = AgentReplyRepository(session)
                    if not await repo.guard_processing_locked(
                        job, agent_id=config["agent_id"], version=config["version"]
                    ):
                        await repo.requeue(job)
                        await session.commit()
                        await self._cache.delete_agent(conv.tenant_id)
                        await self._cache.delete_mode(job.conv_id)
                        return
                    await self._pipelines.update_stage(
                        conv_id=job.conv_id,
                        chat_id=job.latest_inbound_chat_id,
                        context=pipeline,
                        stage=decision.pipeline_stage,
                        reason=decision.pipeline_reason,
                    )
                    await session.commit()
            if decision is None or decision.action == "skip":
                await self._finish(job)
                return
            if decision.action == "transfer":
                bodies = _transfer_bodies(decision, conv)
                if bodies and await self._window_open(job):
                    sending = True
                    send_result = await self._deliver(
                        job, conv, config, connection, bodies, hold_processing=True
                    )
                    if send_result == "requeued":
                        await self._cache.delete_agent(conv.tenant_id)
                        return
                async with session_scope() as session:
                    repo = AgentReplyRepository(session)
                    transferred = await repo.transfer(
                        job, agent_id=config["agent_id"], version=config["version"]
                    )
                    if transferred:
                        await repo.finish(job)
                    else:
                        await repo.requeue(job)
                    await session.commit()
                if transferred:
                    await self._cache.delete_mode(job.conv_id)
                else:
                    await self._cache.delete_agent(conv.tenant_id)
                return
            bodies = _reply_bodies(decision)
            if not bodies:
                await self._finish(job)
                return
            if not await self._window_open(job):
                await self._finish(job)
                return
            sending = True
            send_result = await self._deliver(
                job, conv, config, connection, bodies, hold_processing=False
            )
            if send_result == "requeued":
                sending = False
                await self._cache.delete_agent(conv.tenant_id)
                return
            await self._finish(job)
        except Exception as exc:
            logger.exception("agent reply: gagal memproses conv_id=%s", job.conv_id)
            try:
                async with session_scope() as session:
                    repo = AgentReplyRepository(session)
                    if sending:
                        await repo.finish(job, unknown=True)
                    else:
                        await repo.retry(
                            job, error=f"{type(exc).__name__}: {exc}", max_attempts=MAX_ATTEMPTS
                        )
                    await session.commit()
            except Exception:
                logger.exception("agent reply: gagal mencatat error conv_id=%s", job.conv_id)

    async def _load(self, job: ClaimedReply):
        async with session_scope() as session:
            repo = AgentReplyRepository(session)
            conv = await repo.conversation(job.conv_id)
            if conv is None or await repo.is_internal(job.conv_id):
                return None
            config = await self._cache.get_agent(conv.tenant_id)
            if config is None:
                config = await repo.active_config(conv.tenant_id)
                if config is None:
                    return None
                await self._cache.set_agent(conv.tenant_id, config)
            if not await self._cache.get_ai_mode(job.conv_id):
                if await repo.mode(job.conv_id) != "ai":
                    return None
                await self._cache.set_ai_mode(job.conv_id)
            if not conv.meta_connection_id:
                raise RuntimeError("conversation has no WhatsApp connection")
            connection = await MetaConnectionRepository(session).find_context_by_id(
                conv.meta_connection_id
            )
            if connection is None or connection.tenant_id != conv.tenant_id:
                raise RuntimeError("WhatsApp connection not active for conversation tenant")
            chats = await WaChatRepository(session).list_by_conversation(
                conv_id=job.conv_id, limit=30, skip=0
            )
            transcript = _format_transcript(chats)
            sources = await AgentRepository(session).active_sources(config["agent_id"])
            knowledge = "\n\n".join(f"{row.title}: {row.content}" for row in sources)[
                :MAX_KNOWLEDGE_CHARS
            ]
            lead = await session.get(WaLead, job.conv_id)
            company_name = (lead.brand_name or "").strip() if lead is not None else ""
            return conv, config, transcript, knowledge, connection, company_name

    async def _window_open(self, job: ClaimedReply) -> bool:
        async with session_scope() as session:
            last_inbound_at = await WaChatRepository(session).last_inbound_at(job.conv_id)
            return (
                last_inbound_at is not None
                and datetime.now(timezone.utc) - last_inbound_at < CUSTOMER_WINDOW
            )

    async def _deliver(
        self,
        job: ClaimedReply,
        conv,
        config: dict,
        connection,
        bodies: list[str],
        *,
        hold_processing: bool,
    ) -> str:
        async with session_scope() as session:
            repo = AgentReplyRepository(session)
            if hold_processing:
                allowed = await repo.guard_processing_locked(
                    job, agent_id=config["agent_id"], version=config["version"]
                )
            else:
                allowed = await repo.start_sending(
                    job, agent_id=config["agent_id"], version=config["version"]
                )
            if not allowed:
                await repo.requeue(job)
                await session.commit()
                return "requeued"
            await session.commit()
        async with session_scope() as session:
            repo = AgentReplyRepository(session)
            chats = WaChatRepository(session)
            for body in bodies:
                if hold_processing:
                    allowed = await repo.guard_processing_locked(
                        job, agent_id=config["agent_id"], version=config["version"]
                    )
                else:
                    allowed = await repo.guard_send_locked(
                        job, agent_id=config["agent_id"], version=config["version"]
                    )
                if not allowed:
                    return "blocked"
                wam_id = await self._messages.send_text(
                    access_token=connection.access_token,
                    phone_number_id=connection.phone_number_id,
                    to=conv.phone_number,
                    body=body,
                )
                await chats.upsert_message(
                    conv_id=job.conv_id,
                    wam_id=wam_id,
                    direction=DIRECTION_OUTBOUND,
                    sender_type=SENDER_TYPE_AGENT,
                    msg_type="text",
                    message=body,
                    agent_id=config["agent_id"],
                    sent_at=datetime.now(timezone.utc),
                )
                await session.commit()
        return "sent"

    async def _finish(self, job: ClaimedReply) -> None:
        async with session_scope() as session:
            await AgentReplyRepository(session).finish(job)
            await session.commit()
