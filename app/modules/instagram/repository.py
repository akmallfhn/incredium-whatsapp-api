from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, case, cast, delete, func, literal_column, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.instagram.entity import (
    CHAT_STATUS_DELIVERED,
    CHAT_STATUS_FAILED,
    CHAT_STATUS_READ,
    CHAT_STATUS_SENT,
    EVENT_STATUS_DONE,
    EVENT_STATUS_FAILED,
    EVENT_STATUS_IGNORED,
    EVENT_STATUS_PENDING,
    EVENT_STATUS_PROCESSING,
    SENDER_TYPE_AGENT,
    IgAgentReplyJob,
    IgChat,
    IgConnection,
    IgConversation,
    IgLead,
    IgWebhookEvent,
)
from app.modules.tenant.entity import STATUS_ACTIVE, Tenant
from app.modules.whatsapp.entity import MODE_AI, MODE_ENUM, MODE_HUMAN, WaLeadStage


def _next_chat_status(current: Any, incoming: Any) -> Any:
    return case(
        (current == CHAT_STATUS_READ, current),
        (incoming == CHAT_STATUS_READ, incoming),
        (current == CHAT_STATUS_DELIVERED, current),
        (incoming == CHAT_STATUS_DELIVERED, incoming),
        (current == CHAT_STATUS_FAILED, current),
        else_=incoming,
    )


@dataclass(frozen=True)
class IgConnectionContext:
    """Konteks webhook: akun IG tujuan menentukan tenant dan token-nya."""

    tenant_id: str
    connection_id: str
    tenant_slug: str
    ig_user_id: str
    access_token: str


class IgConnectionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_context_by_ig_user_id(self, ig_user_id: str) -> IgConnectionContext | None:
        stmt = (
            select(
                IgConnection.id.label("connection_id"),
                IgConnection.tenant_id,
                Tenant.slug,
                IgConnection.ig_user_id,
                IgConnection.access_token,
            )
            .join(Tenant, Tenant.id == IgConnection.tenant_id)
            .where(
                IgConnection.ig_user_id == ig_user_id,
                IgConnection.status == STATUS_ACTIVE,
                Tenant.status == STATUS_ACTIVE,
            )
            .limit(1)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return IgConnectionContext(
            tenant_id=row.tenant_id,
            connection_id=row.connection_id,
            tenant_slug=row.slug or row.tenant_id,
            ig_user_id=row.ig_user_id,
            access_token=row.access_token or "",
        )


class IgConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_or_create(
        self,
        *,
        tenant_id: str,
        ig_connection_id: str,
        igsid: str,
        full_name: str,
        username: str | None,
    ) -> IgConversation:
        """Upsert per akun bisnis dan IGSID agar event Meta yang balapan tetap satu thread."""
        stmt = (
            pg_insert(IgConversation)
            .values(
                tenant_id=tenant_id,
                ig_connection_id=ig_connection_id,
                igsid=igsid,
                full_name=full_name or igsid,
                username=username,
            )
            .on_conflict_do_update(
                index_elements=[IgConversation.ig_connection_id, IgConversation.igsid],
                set_={
                    "full_name": func.coalesce(
                        func.nullif(pg_insert(IgConversation).excluded.full_name, ""),
                        IgConversation.full_name,
                    ),
                    "username": func.coalesce(
                        func.nullif(pg_insert(IgConversation).excluded.username, ""),
                        IgConversation.username,
                    ),
                },
            )
            .returning(IgConversation)
        )
        result = await self._session.execute(stmt, execution_options={"populate_existing": True})
        conv = result.scalars().one()
        await self._ensure_lead(conv_id=conv.id, tenant_id=tenant_id)
        return conv

    async def _ensure_lead(self, *, conv_id: str, tenant_id: str) -> None:
        """Baris ig_leads mulai di stage pertama tenant; DO NOTHING supaya aman saat replay."""
        first_stage = (
            select(WaLeadStage.id)
            .where(WaLeadStage.tenant_id == tenant_id, WaLeadStage.status == STATUS_ACTIVE)
            .order_by(WaLeadStage.position)
            .limit(1)
            .scalar_subquery()
        )
        starts_with_ai = (
            select(Tenant.id)
            .where(
                Tenant.id == tenant_id,
                Tenant.active_agent_id.is_not(None),
                Tenant.new_chat_mode == MODE_AI,
            )
            .exists()
        )
        await self._session.execute(
            pg_insert(IgLead)
            .values(
                conv_id=conv_id,
                stage_id=first_stage,
                mode=cast(case((starts_with_ai, MODE_AI), else_=MODE_HUMAN), MODE_ENUM),
            )
            .on_conflict_do_nothing(index_elements=[IgLead.conv_id])
        )

    async def set_human_mode(self, conv_id: str) -> None:
        await self._session.execute(
            update(IgLead)
            .where(IgLead.conv_id == conv_id, IgLead.mode == MODE_AI)
            .values(mode=MODE_HUMAN)
        )


class IgChatRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_by_mid(self, mid: str, conv_id: str | None = None) -> IgChat | None:
        stmt = select(IgChat).where(IgChat.mid == mid)
        if conv_id is not None:
            stmt = stmt.where(IgChat.conv_id == conv_id)
        return (await self._session.execute(stmt.limit(1))).scalars().first()

    async def find_storage_url_by_sha256(self, *, tenant_id: str, sha256: str) -> str | None:
        sha_expr = IgChat.attachment.op("->>")(literal_column("'sha256'"))
        url_expr = IgChat.attachment.op("->>")(literal_column("'storage_url'"))
        stmt = (
            select(url_expr)
            .join(IgConversation, IgConversation.id == IgChat.conv_id)
            .where(
                sha_expr == sha256,
                url_expr.is_not(None),
                IgConversation.tenant_id == tenant_id,
            )
            .order_by(IgChat.created_at)
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def upsert_message(
        self,
        *,
        conv_id: str,
        mid: str,
        direction: str,
        sender_type: str,
        msg_type: str,
        message: str,
        attachment: Any | None = None,
        reply_to_id: str | None = None,
        created_at: datetime | None = None,
        sent_at: datetime | None = None,
        agent_id: str | None = None,
    ) -> tuple[str, bool]:
        """Isi pesan menang atas baris penampung; sender agent tidak ditimpa echo belakangan."""
        values: dict[str, Any] = {
            "conv_id": conv_id,
            "mid": mid,
            "direction": direction,
            "sender_type": sender_type,
            "type": msg_type,
            "message": message,
            "attachment": attachment,
            "reply_to_id": reply_to_id,
            "agent_id": agent_id,
        }
        if created_at is not None:
            values["created_at"] = created_at
        if sent_at is not None:
            values["status"] = CHAT_STATUS_SENT
            values["sent_at"] = sent_at

        stmt = pg_insert(IgChat).values(**values)
        set_: dict[str, Any] = {
            col: stmt.excluded[col]
            for col in ("direction", "type", "message", "attachment", "reply_to_id")
        }
        set_["sender_type"] = case(
            (IgChat.sender_type == SENDER_TYPE_AGENT, IgChat.sender_type),
            else_=stmt.excluded.sender_type,
        )
        set_["agent_id"] = func.coalesce(IgChat.agent_id, stmt.excluded.agent_id)
        if created_at is not None:
            set_["created_at"] = stmt.excluded.created_at
        if sent_at is not None:
            set_["status"] = func.coalesce(IgChat.status, stmt.excluded.status)
            set_["sent_at"] = func.coalesce(IgChat.sent_at, stmt.excluded.sent_at)

        result = await self._session.execute(
            stmt.on_conflict_do_update(index_elements=[IgChat.mid], set_=set_).returning(
                IgChat.id, literal_column("(xmax = 0)")
            )
        )
        chat_id, inserted = result.one()
        return chat_id, bool(inserted)

    async def mark_revoked(self, *, mid: str, conv_id: str) -> None:
        await self._session.execute(
            update(IgChat)
            .where(IgChat.mid == mid, IgChat.conv_id == conv_id)
            .values(type="revoke", message="")
            .execution_options(synchronize_session=False)
        )

    async def apply_edit(self, *, mid: str, conv_id: str, message: str) -> bool:
        result = await self._session.execute(
            update(IgChat)
            .where(IgChat.mid == mid, IgChat.conv_id == conv_id)
            .values(message=message)
            .execution_options(synchronize_session=False)
        )
        return bool(result.rowcount)

    async def mark_read(self, *, mid: str, occurred_at: datetime) -> None:
        """Status tidak mundur walau webhook seen datang ulang."""
        chat = await self.find_by_mid(mid)
        if chat is None:
            return
        await self._session.execute(
            update(IgChat)
            .where(IgChat.id == chat.id)
            .values(
                status=_next_chat_status(IgChat.status, CHAT_STATUS_READ),
                read_at=func.coalesce(IgChat.read_at, occurred_at),
            )
            .execution_options(synchronize_session=False)
        )


class IgReplyJobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def enqueue(self, *, conv_id: str, chat_id: str) -> None:
        due_at = func.current_timestamp() + text("INTERVAL '2 seconds'")
        stmt = pg_insert(IgAgentReplyJob).values(
            conv_id=conv_id,
            latest_inbound_chat_id=chat_id,
            due_at=due_at,
            status="pending",
        )
        await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=[IgAgentReplyJob.conv_id],
                set_={
                    "latest_inbound_chat_id": stmt.excluded.latest_inbound_chat_id,
                    "generation": IgAgentReplyJob.generation + 1,
                    "due_at": stmt.excluded.due_at,
                    "status": case(
                        (
                            IgAgentReplyJob.status.in_(("processing", "sending")),
                            IgAgentReplyJob.status,
                        ),
                        else_="pending",
                    ),
                    "attempts": case(
                        (IgAgentReplyJob.status.in_(("failed", "send_unknown")), 0),
                        else_=IgAgentReplyJob.attempts,
                    ),
                },
            )
        )


class IgWebhookEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(self, *, app_id: str, payload: Any) -> str:
        """Catat event apa adanya. Dipanggil sebelum 200 dibalas ke Meta, jadi harus murah."""
        stmt = (
            pg_insert(IgWebhookEvent)
            .values(app_id=app_id, payload=payload)
            .returning(IgWebhookEvent.id)
        )
        return (await self._session.execute(stmt)).scalar_one()

    async def claim_one(self, *, event_id: str, max_attempts: int) -> IgWebhookEvent | None:
        stmt = (
            update(IgWebhookEvent)
            .where(
                IgWebhookEvent.id == event_id,
                IgWebhookEvent.status == EVENT_STATUS_PENDING,
                IgWebhookEvent.attempts < max_attempts,
            )
            .values(
                status=EVENT_STATUS_PROCESSING,
                claimed_at=func.current_timestamp(),
                attempts=IgWebhookEvent.attempts + 1,
            )
            .returning(IgWebhookEvent)
            .execution_options(synchronize_session=False)
        )
        return (await self._session.execute(stmt)).scalars().first()

    async def claim_batch(
        self, *, limit: int, max_attempts: int, stuck_before: datetime
    ) -> list[IgWebhookEvent]:
        ids = (
            (
                await self._session.execute(
                    select(IgWebhookEvent.id)
                    .where(
                        IgWebhookEvent.attempts < max_attempts,
                        or_(
                            IgWebhookEvent.status == EVENT_STATUS_PENDING,
                            and_(
                                IgWebhookEvent.status == EVENT_STATUS_PROCESSING,
                                IgWebhookEvent.claimed_at < stuck_before,
                            ),
                        ),
                    )
                    .order_by(IgWebhookEvent.received_at)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
        if not ids:
            return []

        stmt = (
            update(IgWebhookEvent)
            .where(IgWebhookEvent.id.in_(ids))
            .values(
                status=EVENT_STATUS_PROCESSING,
                claimed_at=func.current_timestamp(),
                attempts=IgWebhookEvent.attempts + 1,
            )
            .returning(IgWebhookEvent)
            .execution_options(synchronize_session=False)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def mark_done(self, event_id: str) -> None:
        await self._session.execute(
            update(IgWebhookEvent)
            .where(IgWebhookEvent.id == event_id)
            .values(
                status=EVENT_STATUS_DONE,
                processed_at=func.current_timestamp(),
                error=None,
            )
            .execution_options(synchronize_session=False)
        )

    async def mark_ignored(self, event_id: str) -> None:
        await self._session.execute(
            update(IgWebhookEvent)
            .where(IgWebhookEvent.id == event_id)
            .values(status=EVENT_STATUS_IGNORED, processed_at=func.current_timestamp())
            .execution_options(synchronize_session=False)
        )

    async def mark_failed(self, *, event_id: str, error: str) -> None:
        await self._session.execute(
            update(IgWebhookEvent)
            .where(IgWebhookEvent.id == event_id)
            .values(
                status=EVENT_STATUS_FAILED,
                processed_at=func.current_timestamp(),
                error=error[:2000],
            )
            .execution_options(synchronize_session=False)
        )

    async def release(self, *, event_id: str, error: str, max_attempts: int) -> None:
        status = case(
            (IgWebhookEvent.attempts >= max_attempts, EVENT_STATUS_FAILED),
            else_=EVENT_STATUS_PENDING,
        )
        await self._session.execute(
            update(IgWebhookEvent)
            .where(IgWebhookEvent.id == event_id)
            .values(status=status, claimed_at=None, error=error[:2000])
            .execution_options(synchronize_session=False)
        )

    async def prune_done(self, *, processed_before: datetime) -> int:
        result = await self._session.execute(
            delete(IgWebhookEvent).where(
                IgWebhookEvent.status == EVENT_STATUS_DONE,
                IgWebhookEvent.processed_at < processed_before,
            )
        )
        return result.rowcount or 0
