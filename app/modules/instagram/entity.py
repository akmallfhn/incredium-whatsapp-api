from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    ForeignKey,
    ForeignKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM, JSON, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.modules.tenant.entity import STATUS_ENUM
from app.modules.whatsapp.entity import MODE_ENUM, MODE_HUMAN

DIRECTION_INBOUND = "inbound"
DIRECTION_OUTBOUND = "outbound"

SENDER_TYPE_USER = "user"
SENDER_TYPE_ADMIN = "admin"
SENDER_TYPE_AGENT = "agent"

CHAT_TYPES = (
    "audio",
    "edit",
    "file",
    "image",
    "like_heart",
    "postback",
    "reaction",
    "reel",
    "referral",
    "revoke",
    "share",
    "sticker",
    "story",
    "story_mention",
    "story_reply",
    "template",
    "text",
    "unsupported",
    "video",
)

EVENT_STATUS_PENDING = "pending"
EVENT_STATUS_PROCESSING = "processing"
EVENT_STATUS_DONE = "done"
EVENT_STATUS_IGNORED = "ignored"
EVENT_STATUS_FAILED = "failed"

CHAT_STATUS_SENT = "sent"
CHAT_STATUS_DELIVERED = "delivered"
CHAT_STATUS_READ = "read"
CHAT_STATUS_FAILED = "failed"

# create_type=False: enum-nya sudah ada di Postgres, dibuat lewat DDL di docs/db.
DIRECTION_ENUM = ENUM(
    DIRECTION_INBOUND, DIRECTION_OUTBOUND, name="igc_direction_enum", create_type=False
)
SENDER_TYPE_ENUM = ENUM(
    SENDER_TYPE_USER,
    SENDER_TYPE_ADMIN,
    SENDER_TYPE_AGENT,
    name="igc_sender_type_enum",
    create_type=False,
)
CHAT_TYPE_ENUM = ENUM(*CHAT_TYPES, name="igc_type_enum", create_type=False)
WEBHOOK_EVENT_STATUS_ENUM = ENUM(
    EVENT_STATUS_PENDING,
    EVENT_STATUS_PROCESSING,
    EVENT_STATUS_DONE,
    EVENT_STATUS_IGNORED,
    EVENT_STATUS_FAILED,
    name="igwe_status_enum",
    create_type=False,
)
CHAT_STATUS_ENUM = ENUM(
    CHAT_STATUS_SENT,
    CHAT_STATUS_DELIVERED,
    CHAT_STATUS_READ,
    CHAT_STATUS_FAILED,
    name="igc_status_enum",
    create_type=False,
)


class IgConnection(Base):
    """Satu akun Instagram profesional milik tenant; routing webhook lewat ig_user_id."""

    __tablename__ = "ig_connections"
    __table_args__ = (UniqueConstraint("tenant_id", "id"),)

    id: Mapped[str] = mapped_column(CHAR(21), primary_key=True, server_default=text("nanoid()"))
    tenant_id: Mapped[str] = mapped_column(CHAR(21), ForeignKey("tenants.id"))
    meta_app_id: Mapped[str] = mapped_column(CHAR(21), ForeignKey("meta_apps.id"))
    ig_user_id: Mapped[str] = mapped_column(String)
    page_id: Mapped[str | None] = mapped_column(String)
    username: Mapped[str | None] = mapped_column(String)
    access_token: Mapped[str | None] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(STATUS_ENUM, server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("CURRENT_TIMESTAMP"), onupdate=text("CURRENT_TIMESTAMP")
    )


class IgConversation(Base):
    """Satu thread antara satu akun Instagram bisnis dan satu IGSID pelanggan."""

    __tablename__ = "ig_conversations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "ig_connection_id"],
            ["ig_connections.tenant_id", "ig_connections.id"],
        ),
        UniqueConstraint("ig_connection_id", "igsid"),
        UniqueConstraint("tenant_id", "id"),
    )

    id: Mapped[str] = mapped_column(CHAR(21), primary_key=True, server_default=text("nanoid()"))
    tenant_id: Mapped[str] = mapped_column(CHAR(21), ForeignKey("tenants.id"))
    ig_connection_id: Mapped[str] = mapped_column(CHAR(21))
    igsid: Mapped[str] = mapped_column(String)
    username: Mapped[str | None] = mapped_column(String)
    full_name: Mapped[str] = mapped_column(String)
    last_read_id: Mapped[str | None] = mapped_column(CHAR(21))
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("CURRENT_TIMESTAMP"), onupdate=text("CURRENT_TIMESTAMP")
    )


class IgLead(Base):
    """Data lead satu percakapan Instagram; stage-nya tetap wa_lead_stages milik tenant."""

    __tablename__ = "ig_leads"

    conv_id: Mapped[str] = mapped_column(
        CHAR(21), ForeignKey("ig_conversations.id", ondelete="CASCADE"), primary_key=True
    )
    stage_id: Mapped[str | None] = mapped_column(CHAR(21), ForeignKey("wa_lead_stages.id"))
    handler_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    mode: Mapped[str] = mapped_column(MODE_ENUM, server_default=text(f"'{MODE_HUMAN}'"))
    is_internal: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    brand_name: Mapped[str | None] = mapped_column(String)
    project_value: Mapped[int | None] = mapped_column(BigInteger)
    winning_rate: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    note: Mapped[str | None] = mapped_column(String)
    evaluated_last_chat_id: Mapped[str | None] = mapped_column(CHAR(21), ForeignKey("ig_chats.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("CURRENT_TIMESTAMP"), onupdate=text("CURRENT_TIMESTAMP")
    )


class IgChat(Base):
    """Satu pesan Instagram, arah masuk maupun keluar."""

    __tablename__ = "ig_chats"

    id: Mapped[str] = mapped_column(CHAR(21), primary_key=True, server_default=text("nanoid()"))
    conv_id: Mapped[str] = mapped_column(CHAR(21), ForeignKey("ig_conversations.id"))
    mid: Mapped[str] = mapped_column(String)
    direction: Mapped[str] = mapped_column(DIRECTION_ENUM)
    sender_type: Mapped[str] = mapped_column(SENDER_TYPE_ENUM)
    agent_id: Mapped[str | None] = mapped_column(CHAR(21), ForeignKey("agents.id"))
    reply_to_id: Mapped[str | None] = mapped_column(CHAR(21), ForeignKey("ig_chats.id"))
    type: Mapped[str] = mapped_column(CHAT_TYPE_ENUM)
    message: Mapped[str] = mapped_column(String)
    attachment: Mapped[Any | None] = mapped_column(JSON(none_as_null=True))
    status: Mapped[str | None] = mapped_column(CHAT_STATUS_ENUM)
    sent_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    read_at: Mapped[datetime | None]
    failed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("CURRENT_TIMESTAMP"), onupdate=text("CURRENT_TIMESTAMP")
    )


class IgWebhookEvent(Base):
    """Satu event webhook Instagram apa adanya; ditulis sebelum 200 dibalas supaya tidak hilang."""

    __tablename__ = "ig_webhook_events"

    id: Mapped[str] = mapped_column(CHAR(21), primary_key=True, server_default=text("nanoid()"))
    app_id: Mapped[str] = mapped_column(String)
    payload: Mapped[Any] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(WEBHOOK_EVENT_STATUS_ENUM, server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    claimed_at: Mapped[datetime | None]
    processed_at: Mapped[datetime | None]


class IgAgentReplyJob(Base):
    """Antrean balasan AI satu percakapan Instagram; worker-nya menyusul setelah inbox."""

    __tablename__ = "ig_agent_reply_jobs"

    conv_id: Mapped[str] = mapped_column(
        CHAR(21), ForeignKey("ig_conversations.id"), primary_key=True
    )
    latest_inbound_chat_id: Mapped[str] = mapped_column(CHAR(21), ForeignKey("ig_chats.id"))
    generation: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    claimed_generation: Mapped[int | None] = mapped_column(BigInteger)
    due_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    claimed_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("CURRENT_TIMESTAMP"), onupdate=text("CURRENT_TIMESTAMP")
    )
