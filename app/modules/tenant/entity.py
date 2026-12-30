from datetime import datetime

from sqlalchemy import CHAR, Boolean, String, Text, text
from sqlalchemy.dialects.postgresql import ENUM
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

STATUS_ACTIVE = "active"
STATUS_INACTIVE = "inactive"

# create_type=False: enum-nya sudah ada di Postgres, dibuat lewat DDL di docs/db.
STATUS_ENUM = ENUM(STATUS_ACTIVE, STATUS_INACTIVE, name="status_enum", create_type=False)
NEW_CHAT_MODE_ENUM = ENUM("ai", "human", name="wa_mode_enum", create_type=False)


class Tenant(Base):
    """Satu klinik/brand. Kredensial WhatsApp-nya ada di meta_connections, bukan di sini."""

    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(CHAR(21), primary_key=True, server_default=text("nanoid()"))
    name: Mapped[str] = mapped_column(String)
    slug: Mapped[str] = mapped_column(String)
    image_url: Mapped[str | None] = mapped_column(Text)
    legal_name: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(STATUS_ENUM, server_default=text("'active'"))
    active_agent_id: Mapped[str | None] = mapped_column(CHAR(21))
    # Penangan awal pelanggan baru; ai hanya berlaku bila ada agent aktif.
    new_chat_mode: Mapped[str] = mapped_column(NEW_CHAT_MODE_ENUM, server_default=text("'human'"))
    # True mengirim chat tenant ke Honcho dan memakai ingatannya di balasan AI.
    is_honcho_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("FALSE"))
    # Diisi trigger database setiap kali Honcho dinyalakan.
    honcho_enabled_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("CURRENT_TIMESTAMP"), onupdate=text("CURRENT_TIMESTAMP")
    )
