from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Row, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.meta.entity import MetaApp, MetaConnection
from app.modules.tenant.entity import STATUS_ACTIVE, Tenant


@dataclass(frozen=True)
class ConnectionContext:
    """Semua yang dibutuhkan pemroses webhook untuk satu event, hasil satu kali query."""

    tenant_id: str
    connection_id: str
    tenant_slug: str
    phone_number_id: str
    access_token: str


class MetaAppRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_by_app_id(self, app_id: str) -> MetaApp | None:
        stmt = (
            select(MetaApp)
            .where(MetaApp.app_id == app_id, MetaApp.status == STATUS_ACTIVE)
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalars().first()

    async def find_single_active(self) -> MetaApp | None:
        """Dipakai saat META_APP_ID kosong dan hanya ada satu app aktif di meta_apps."""
        stmt = select(MetaApp).where(MetaApp.status == STATUS_ACTIVE).limit(2)
        rows = (await self._session.execute(stmt)).scalars().all()
        return rows[0] if len(rows) == 1 else None


class MetaConnectionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_by_tenant(self, tenant_id: str) -> list[tuple[MetaConnection, str]]:
        """Semua koneksi tenant, aktif maupun tidak, beserta app_id Meta-nya."""
        stmt = (
            select(MetaConnection, MetaApp.app_id)
            .join(MetaApp, MetaApp.id == MetaConnection.meta_app_id)
            .where(MetaConnection.tenant_id == tenant_id)
            .order_by(MetaConnection.created_at)
        )
        return [(conn, app_id) for conn, app_id in (await self._session.execute(stmt)).all()]

    async def find_by_id_in_tenant(
        self, *, tenant_id: str, connection_id: str
    ) -> tuple[MetaConnection, MetaApp] | None:
        stmt = (
            select(MetaConnection, MetaApp)
            .join(MetaApp, MetaApp.id == MetaConnection.meta_app_id)
            .where(MetaConnection.id == connection_id, MetaConnection.tenant_id == tenant_id)
            .limit(1)
        )
        row = (await self._session.execute(stmt)).first()
        return (row[0], row[1]) if row is not None else None

    async def tenant_id_by_phone_number_id(self, phone_number_id: str) -> str | None:
        stmt = select(MetaConnection.tenant_id).where(
            MetaConnection.wa_phone_number_id == phone_number_id
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def upsert(
        self,
        *,
        tenant_id: str,
        meta_app_id: str,
        waba_id: str,
        phone_number_id: str,
        display_number: str | None,
        access_token: str,
        token_expires_at: datetime | None,
    ) -> MetaConnection | None:
        """None berarti nomornya sudah dimiliki tenant lain; koneksi mereka tidak disentuh."""
        values = {
            "meta_app_id": meta_app_id,
            "wa_business_id": waba_id,
            "display_number": display_number,
            "access_token": access_token,
            "token_expires_at": token_expires_at,
            "status": STATUS_ACTIVE,
        }
        stmt = (
            insert(MetaConnection)
            .values(tenant_id=tenant_id, wa_phone_number_id=phone_number_id, **values)
            .on_conflict_do_update(
                index_elements=[MetaConnection.wa_phone_number_id],
                set_=values,
                where=MetaConnection.tenant_id == tenant_id,
            )
            .returning(MetaConnection)
        )
        result = await self._session.execute(stmt, execution_options={"populate_existing": True})
        return result.scalar_one_or_none()

    async def find_context_by_phone_number_id(
        self, phone_number_id: str
    ) -> ConnectionContext | None:
        """Routing multitenant: nomor tujuan di event Meta menentukan tenant dan token-nya."""
        stmt = (
            select(
                MetaConnection.id.label("connection_id"),
                MetaConnection.tenant_id,
                Tenant.slug,
                MetaConnection.wa_phone_number_id,
                MetaConnection.access_token,
            )
            .join(Tenant, Tenant.id == MetaConnection.tenant_id)
            .where(
                MetaConnection.wa_phone_number_id == phone_number_id,
                MetaConnection.status == STATUS_ACTIVE,
                Tenant.status == STATUS_ACTIVE,
            )
            .limit(1)
        )
        return _to_context((await self._session.execute(stmt)).first())

    async def find_context_by_id(self, connection_id: str) -> ConnectionContext | None:
        stmt = (
            select(
                MetaConnection.id.label("connection_id"),
                MetaConnection.tenant_id,
                Tenant.slug,
                MetaConnection.wa_phone_number_id,
                MetaConnection.access_token,
            )
            .join(Tenant, Tenant.id == MetaConnection.tenant_id)
            .where(
                MetaConnection.id == connection_id,
                MetaConnection.status == STATUS_ACTIVE,
                Tenant.status == STATUS_ACTIVE,
            )
            .limit(1)
        )
        return _to_context((await self._session.execute(stmt)).first())


def _to_context(row: Row[Any] | None) -> ConnectionContext | None:
    if row is None:
        return None
    return ConnectionContext(
        tenant_id=row.tenant_id,
        connection_id=row.connection_id,
        tenant_slug=row.slug or row.tenant_id,
        phone_number_id=row.wa_phone_number_id,
        access_token=row.access_token or "",
    )
