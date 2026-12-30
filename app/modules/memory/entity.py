from datetime import datetime

from sqlalchemy import CHAR, ForeignKey, SmallInteger, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

SYNC_PENDING = "pending"
SYNC_PROCESSING = "processing"
SYNC_DONE = "done"
SYNC_FAILED = "failed"


class MemorySyncChat(Base):
    """Catatan pengiriman satu chat ke Honcho; chat tanpa baris di sini belum pernah dikirim."""

    __tablename__ = "memory_sync_chats"

    chat_id: Mapped[str] = mapped_column(
        CHAR(21), ForeignKey("wa_chats.id", ondelete="CASCADE"), primary_key=True
    )
    conv_id: Mapped[str] = mapped_column(
        CHAR(21), ForeignKey("wa_conversations.id", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(String(16), server_default=text("'processing'"))
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("1"))
    due_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    claimed_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=text("CURRENT_TIMESTAMP"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=text("CURRENT_TIMESTAMP"), onupdate=text("CURRENT_TIMESTAMP")
    )
