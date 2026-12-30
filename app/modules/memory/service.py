"""Ingatan pelanggan: worker pengirim chat ke Honcho dan pembaca konteks untuk agent."""

import asyncio
import logging
import re
from datetime import timedelta
from typing import Any

import httpx

from app.db.session import session_scope
from app.modules.memory.honcho_client import MAX_MESSAGES, HonchoClient
from app.modules.memory.repository import MemoryBatch, MemorySyncRepository, MemoryTarget
from app.modules.whatsapp.entity import SENDER_TYPE_AGENT, SENDER_TYPE_USER

logger = logging.getLogger(__name__)

SWEEP_SECONDS = 15
STUCK_MINUTES = 5
MAX_REJECTED_ATTEMPTS = 5
MAX_RETRY_DELAY = timedelta(hours=1)
# Isi yang ditolak tidak akan diterima dengan diulang; gangguan lain dicoba terus.
REJECTED_STATUS = {400, 413, 422}

RECALL_TIMEOUT = 5.0
RECALL_TOKENS = 2000
MAX_QUERY_LENGTH = 1000
MAX_MEMORY_LENGTH = 4000

STAFF_PEER = "tim"
AGENT_PEER = "asisten-ai"
WORKSPACE_CONFIGURATION = {
    "custom_instructions": (
        "Percakapan WhatsApp bisnis antara pelanggan dan tim. Tulis semua hasil dalam bahasa "
        "Indonesia. Utamakan kebutuhan bisnis, peran dan perusahaan pelanggan, ukuran tim, "
        "preferensi jadwal, keberatan, dan janji yang belum selesai. Jangan mencatat kata sandi, "
        "kode OTP, nomor kartu atau rekening, nomor identitas, dan data kesehatan."
    )
}


def _customer_peer(target: MemoryTarget) -> str:
    return f"pelanggan-{target.customer_id}"


class MemorySyncWorker:
    """Mengirim chat tenant yang menyalakan Honcho di luar jalur webhook dan balasan."""

    def __init__(self, honcho: HonchoClient) -> None:
        self._honcho = honcho
        self._workspaces: set[str] = set()

    async def run_forever(self) -> None:
        if not self._honcho.enabled:
            return
        while True:
            sent = False
            try:
                sent = await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("memory sync: sweep gagal")
            if not sent:
                await asyncio.sleep(SWEEP_SECONDS)

    async def sweep(self) -> bool:
        """Kirim satu batch; False berarti tidak ada pekerjaan atau Honcho sedang bermasalah."""
        async with session_scope() as session:
            batch = await MemorySyncRepository(session).claim(
                limit=MAX_MESSAGES, stuck_minutes=STUCK_MINUTES
            )
            await session.commit()
        if batch is None:
            return False

        chat_ids = [chat.chat_id for chat in batch.chats]
        try:
            await self._send(batch, chat_ids)
        except Exception as exc:
            logger.warning(
                "memory sync: gagal mengirim conv_id=%s percobaan=%s (%s)",
                batch.target.conv_id,
                batch.attempts,
                _describe(exc),
            )
            await self._release(batch, chat_ids, exc)
            return False
        async with session_scope() as session:
            await MemorySyncRepository(session).finish(chat_ids)
            await session.commit()
        return True

    async def _send(self, batch: MemoryBatch, chat_ids: list[str]) -> None:
        target = batch.target
        customer = _customer_peer(target)
        if target.tenant_id not in self._workspaces:
            await self._honcho.ensure_workspace(
                target.tenant_id,
                metadata={"tenant_slug": target.tenant_slug},
                configuration=WORKSPACE_CONFIGURATION,
            )
            self._workspaces.add(target.tenant_id)
        await self._honcho.ensure_session(
            target.tenant_id,
            target.conv_id,
            metadata={"customer_name": target.customer_name},
            peers={
                customer: {"observe_me": True},
                STAFF_PEER: {"observe_me": False},
                AGENT_PEER: {"observe_me": False},
            },
        )
        stored: set[str] = set()
        if batch.attempts > 1:
            # Kiriman sebelumnya bisa saja berhasil tetapi jawabannya tidak sampai.
            stored = await self._honcho.stored_chat_ids(target.tenant_id, target.conv_id, chat_ids)
        senders = {SENDER_TYPE_USER: customer, SENDER_TYPE_AGENT: AGENT_PEER}
        messages = [
            {
                "peer_id": senders.get(chat.sender_type, STAFF_PEER),
                "content": chat.message,
                "metadata": {"chat_id": chat.chat_id},
                "created_at": chat.created_at.isoformat(),
            }
            for chat in batch.chats
            if chat.chat_id not in stored
        ]
        if messages:
            await self._honcho.add_messages(target.tenant_id, target.conv_id, messages)

    async def _release(self, batch: MemoryBatch, chat_ids: list[str], exc: Exception) -> None:
        rejected = (
            isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in REJECTED_STATUS
        )
        async with session_scope() as session:
            repo = MemorySyncRepository(session)
            if rejected and batch.attempts >= MAX_REJECTED_ATTEMPTS:
                await repo.fail(chat_ids, error=_describe(exc))
            else:
                delay = min(timedelta(minutes=2 ** min(batch.attempts, 10)), MAX_RETRY_DELAY)
                await repo.retry(chat_ids, error=_describe(exc), delay=delay)
            await session.commit()


class CustomerMemory:
    """Pembaca ingatan untuk agent; kegagalan Honcho tidak pernah menahan balasan."""

    def __init__(self, honcho: HonchoClient) -> None:
        self._honcho = honcho

    async def recall(self, *, conv_id: str, query: str) -> str:
        if not self._honcho.enabled:
            return ""
        try:
            async with session_scope() as session:
                target = await MemorySyncRepository(session).target(conv_id)
            if target is None:
                return ""
            customer = _customer_peer(target)
            context = await self._honcho.context(
                target.tenant_id,
                target.conv_id,
                customer=customer,
                query=query[-MAX_QUERY_LENGTH:],
                tokens=RECALL_TOKENS,
                timeout=RECALL_TIMEOUT,
            )
        except Exception as exc:
            logger.warning("memory recall: dilewati conv_id=%s (%s)", conv_id, _describe(exc))
            return ""
        return _format_memory(context, customer) if context else ""


def _format_memory(context: dict[str, Any], customer: str) -> str:
    sections = (
        ("Profil", "\n".join(context.get("peer_card") or [])),
        ("Ringkasan percakapan lama", (context.get("summary") or {}).get("content") or ""),
        ("Fakta dan kesimpulan", context.get("peer_representation") or ""),
    )
    text = "\n\n".join(f"{title}:\n{body.strip()}" for title, body in sections if body.strip())
    # Honcho menyebut pelanggan dengan ID peer; di prompt cukup kata Pelanggan.
    text = re.sub(re.escape(customer), "Pelanggan", text, flags=re.IGNORECASE)
    return text[:MAX_MEMORY_LENGTH]


def _describe(exc: Exception) -> str:
    """Kode status dan jawaban Honcho saja; header berisi API key tidak ikut tercatat."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}: {exc.response.text[:300]}"
    return f"{type(exc).__name__}: {exc}"
