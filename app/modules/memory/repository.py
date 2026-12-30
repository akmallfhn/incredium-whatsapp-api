"""Antrean chat yang belum masuk Honcho, dihitung dari wa_chats tanpa mengubah jalur webhook."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.memory.entity import (
    SYNC_DONE,
    SYNC_FAILED,
    SYNC_PENDING,
    SYNC_PROCESSING,
    MemorySyncChat,
)
from app.modules.tenant.entity import STATUS_ACTIVE, Tenant
from app.modules.whatsapp.entity import DIRECTION_INBOUND, WaChat, WaConversation, WaLead

# Kunci advisory supaya dua instance tidak mengklaim percakapan yang sama saat deploy bertumpuk.
CLAIM_LOCK_KEY = 4_870_231_001

ELIGIBLE = (
    Tenant.is_honcho_enabled.is_(True),
    Tenant.status == STATUS_ACTIVE,
    func.coalesce(WaLead.is_internal, False).is_(False),
)


@dataclass(frozen=True)
class MemoryTarget:
    """Identitas percakapan di Honcho; semuanya ID internal, bukan nomor telepon."""

    conv_id: str
    tenant_id: str
    tenant_slug: str
    customer_id: str
    customer_name: str


@dataclass(frozen=True)
class MemoryChat:
    chat_id: str
    sender_type: str
    message: str
    created_at: datetime


@dataclass(frozen=True)
class MemoryBatch:
    target: MemoryTarget
    chats: list[MemoryChat]
    attempts: int


class MemorySyncRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def target(self, conv_id: str) -> MemoryTarget | None:
        """Tenant yang mematikan Honcho dan kontak internal tidak punya ingatan."""
        first = aliased(WaConversation)
        # Percakapan tertua milik nomor yang sama jadi identitas pelanggan lintas koneksi tenant.
        customer_id = (
            select(first.id)
            .where(
                first.tenant_id == WaConversation.tenant_id,
                first.phone_number == WaConversation.phone_number,
            )
            .order_by(first.created_at, first.id)
            .limit(1)
            .correlate(WaConversation)
            .scalar_subquery()
        )
        stmt = (
            select(
                WaConversation.id,
                WaConversation.tenant_id,
                WaConversation.full_name,
                Tenant.slug,
                customer_id.label("customer_id"),
            )
            .join(Tenant, Tenant.id == WaConversation.tenant_id)
            .outerjoin(WaLead, WaLead.conv_id == WaConversation.id)
            .where(WaConversation.id == conv_id, *ELIGIBLE)
        )
        row = (await self._session.execute(stmt)).first()
        if row is None:
            return None
        return MemoryTarget(
            conv_id=row.id,
            tenant_id=row.tenant_id,
            tenant_slug=row.slug,
            customer_id=row.customer_id,
            customer_name=row.full_name,
        )

    async def claim(self, *, limit: int, stuck_minutes: int) -> MemoryBatch | None:
        """Ambil chat tertua dari satu percakapan yang aktif sejak Honcho dinyalakan."""
        locked = await self._session.execute(select(func.pg_try_advisory_xact_lock(CLAIM_LOCK_KEY)))
        if not locked.scalar_one():
            return None

        stuck_before = datetime.now(timezone.utc) - timedelta(minutes=stuck_minutes)
        other = aliased(MemorySyncChat)
        busy = exists().where(
            other.conv_id == WaConversation.id,
            or_(
                and_(other.status == SYNC_PENDING, other.due_at > func.now()),
                and_(other.status == SYNC_PROCESSING, other.claimed_at >= stuck_before),
            ),
        )
        recent = aliased(WaChat)
        last_inbound_at = (
            select(recent.created_at)
            .where(recent.conv_id == WaConversation.id, recent.direction == DIRECTION_INBOUND)
            .order_by(recent.created_at.desc())
            .limit(1)
            .correlate(WaConversation)
            .scalar_subquery()
        )
        waiting = (
            WaChat.type == "text",
            func.btrim(WaChat.message) != "",
            or_(
                MemorySyncChat.chat_id.is_(None),
                MemorySyncChat.status.in_((SYNC_PENDING, SYNC_PROCESSING)),
            ),
        )
        unsent = (
            select(WaChat.id)
            .outerjoin(MemorySyncChat, MemorySyncChat.chat_id == WaChat.id)
            .where(WaChat.conv_id == WaConversation.id, *waiting)
            .correlate(WaConversation)
            .exists()
        )
        # Chat masuk baru membuka seluruh riwayat percakapannya; percakapan diam tidak dikirim.
        ready = (
            select(WaConversation.id)
            .join(Tenant, Tenant.id == WaConversation.tenant_id)
            .outerjoin(WaLead, WaLead.conv_id == WaConversation.id)
            .where(*ELIGIBLE, last_inbound_at >= Tenant.honcho_enabled_at, unsent, ~busy)
            .limit(1)
        )
        conv_id = (await self._session.execute(ready)).scalar_one_or_none()
        if conv_id is None:
            return None
        target = await self.target(conv_id)
        if target is None:
            return None

        rows = (
            await self._session.execute(
                select(WaChat.id, WaChat.sender_type, WaChat.message, WaChat.created_at)
                .outerjoin(MemorySyncChat, MemorySyncChat.chat_id == WaChat.id)
                .where(WaChat.conv_id == conv_id, *waiting)
                .order_by(WaChat.created_at, WaChat.id)
                .limit(limit)
            )
        ).all()
        now = datetime.now(timezone.utc)
        stmt = pg_insert(MemorySyncChat).values(
            [
                {
                    "chat_id": row.id,
                    "conv_id": conv_id,
                    "status": SYNC_PROCESSING,
                    "attempts": 1,
                    "claimed_at": now,
                }
                for row in rows
            ]
        )
        claimed = await self._session.execute(
            stmt.on_conflict_do_update(
                index_elements=[MemorySyncChat.chat_id],
                set_={
                    "status": SYNC_PROCESSING,
                    "attempts": MemorySyncChat.attempts + 1,
                    "claimed_at": now,
                },
            ).returning(MemorySyncChat.attempts)
        )
        return MemoryBatch(
            target=target,
            chats=[
                MemoryChat(row.id, row.sender_type, row.message, row.created_at) for row in rows
            ],
            attempts=max(claimed.scalars().all()),
        )

    async def finish(self, chat_ids: list[str]) -> None:
        await self._set(chat_ids, status=SYNC_DONE, claimed_at=None, error=None)

    async def retry(self, chat_ids: list[str], *, error: str, delay: timedelta) -> None:
        await self._set(
            chat_ids,
            status=SYNC_PENDING,
            claimed_at=None,
            error=error[:2000],
            due_at=datetime.now(timezone.utc) + delay,
        )

    async def fail(self, chat_ids: list[str], *, error: str) -> None:
        await self._set(chat_ids, status=SYNC_FAILED, claimed_at=None, error=error[:2000])

    async def _set(self, chat_ids: list[str], **values) -> None:
        await self._session.execute(
            update(MemorySyncChat).where(MemorySyncChat.chat_id.in_(chat_ids)).values(**values)
        )
