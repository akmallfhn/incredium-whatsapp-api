"""Pemrosesan webhook Instagram: pesan, echo, seen, reaction, dan edit."""

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import constants
from app.modules.instagram.entity import (
    DIRECTION_INBOUND,
    DIRECTION_OUTBOUND,
    SENDER_TYPE_ADMIN,
    SENDER_TYPE_AGENT,
    SENDER_TYPE_USER,
)
from app.modules.instagram.graph_client import IgGraphClient, attachment_url
from app.modules.instagram.repository import (
    IgChatRepository,
    IgConnectionContext,
    IgConnectionRepository,
    IgConversationRepository,
    IgReplyJobRepository,
)
from app.modules.instagram.schema import IgWebhookBody, IgWebhookEntry
from app.shared.pdf_process import shrink_pdf_isolated
from app.shared.storage import SupabaseStorage

logger = logging.getLogger(__name__)

PDF_MIME = "application/pdf"
PDF_QUEUE_TIMEOUT_SECONDS = 60

MESSAGING_FIELDS = {
    "messages",
    "message_echoes",
    "messaging_seen",
    "message_reactions",
    "messaging_postbacks",
    "messaging_referral",
    "message_edit",
    "messaging_optins",
}

ATTACHMENT_TYPE_MAP = {
    "audio": "audio",
    "file": "file",
    "image": "image",
    "video": "video",
    "share": "share",
    "ig_post": "share",
    "story_mention": "story_mention",
    "reel": "reel",
    "ig_reel": "reel",
    "story": "story",
    "ig_story": "story",
    "like_heart": "like_heart",
    "sticker": "sticker",
    "media": "image",
}

MEDIA_TYPES = {"audio", "file", "image", "video", "sticker"}


@dataclass(frozen=True)
class ProcessOutcome:
    handled: int
    skipped: tuple[str, ...]


def meta_timestamp_to_datetime(value: Any) -> datetime:
    """Instagram biasanya milidetik; WhatsApp detik. Keduanya diterima."""
    try:
        ts = int(value)
    except (TypeError, ValueError):
        ts = 0
    if ts > 10_000_000_000:
        ts = ts / 1000
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def messaging_events(entry: IgWebhookEntry) -> tuple[list[dict[str, Any]], list[str]]:
    """Satukan bentuk messaging[] dan changes[] supaya pemroses tidak peduli setup login."""
    events = [item for item in entry.messaging if isinstance(item, dict)]
    events.extend(item for item in entry.standby if isinstance(item, dict))
    skipped: list[str] = []
    for change in entry.changes:
        field = change.field or ""
        if field not in MESSAGING_FIELDS:
            if field:
                skipped.append(field)
            continue
        value = change.value or {}
        nested = value.get("messaging")
        if isinstance(nested, list):
            events.extend(item for item in nested if isinstance(item, dict))
            continue
        if (
            value.get("sender")
            or value.get("message")
            or value.get("read")
            or value.get("reaction")
        ):
            events.append(value)
            continue
        skipped.append(field)
    return events, skipped


def customer_igsid(event: dict[str, Any], ig_user_id: str) -> str:
    sender = str((event.get("sender") or {}).get("id") or "")
    recipient = str((event.get("recipient") or {}).get("id") or "")
    message = event.get("message") if isinstance(event.get("message"), dict) else {}
    if message.get("is_echo") or sender == ig_user_id:
        return recipient
    return sender


class InstagramWebhookService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        connections: IgConnectionRepository,
        conversations: IgConversationRepository,
        chats: IgChatRepository,
        replies: IgReplyJobRepository,
        graph: IgGraphClient,
        storage: SupabaseStorage,
        pdf_semaphore: asyncio.Semaphore,
    ) -> None:
        self._session = session
        self._connections = connections
        self._conversations = conversations
        self._chats = chats
        self._replies = replies
        self._graph = graph
        self._storage = storage
        self._pdf_semaphore = pdf_semaphore

    async def process(self, payload: IgWebhookBody) -> ProcessOutcome:
        handled = 0
        skipped: list[str] = []

        for entry in payload.entry:
            events, entry_skipped = messaging_events(entry)
            skipped.extend(entry_skipped)
            if not events:
                continue

            ig_user_id = entry.id
            ctx = await self._lookup(ig_user_id)
            if ctx is None:
                for event in events:
                    other = str((event.get("recipient") or {}).get("id") or "")
                    sender = str((event.get("sender") or {}).get("id") or "")
                    ctx = await self._lookup(other) or await self._lookup(sender)
                    if ctx is not None:
                        break
            if ctx is None:
                logger.info(f"ig-meta webhook: no active connection for ig_user_id={ig_user_id}")
                continue

            for event in events:
                try:
                    if await self._handle_event(ctx, event):
                        handled += 1
                    await self._session.commit()
                except Exception:
                    await self._session.rollback()
                    logger.exception("ig-meta webhook: failed to store messaging event")

        return ProcessOutcome(handled=handled, skipped=tuple(skipped))

    async def _lookup(self, ig_user_id: str) -> IgConnectionContext | None:
        if not ig_user_id:
            return None
        try:
            return await self._connections.find_context_by_ig_user_id(ig_user_id)
        except Exception:
            await self._session.rollback()
            logger.exception(f"ig-meta webhook: connection lookup failed for {ig_user_id}")
            return None

    async def _handle_event(self, ctx: IgConnectionContext, event: dict[str, Any]) -> bool:
        if event.get("read"):
            return await self._handle_seen(event)
        if event.get("reaction"):
            return await self._handle_reaction(ctx, event)
        if event.get("postback"):
            return await self._handle_postback(ctx, event)
        if event.get("message_edit"):
            return await self._handle_edit(ctx, event)
        if event.get("referral") and not event.get("message"):
            return await self._handle_referral(ctx, event)
        if event.get("message"):
            return await self._handle_message(ctx, event)
        return False

    async def _handle_message(self, ctx: IgConnectionContext, event: dict[str, Any]) -> bool:
        message = event.get("message") or {}
        if message.get("is_self"):
            return False

        mid = str(message.get("mid") or "")
        if not mid:
            return False

        igsid = customer_igsid(event, ctx.ig_user_id)
        if not igsid:
            return False

        is_echo = bool(message.get("is_echo"))
        occurred_at = meta_timestamp_to_datetime(event.get("timestamp"))
        conv = await self._conversation(ctx, igsid, fetch_profile=not is_echo)
        # Commit thread dulu supaya unduhan media yang lama tidak menahan baris percakapan.
        await self._session.commit()

        if message.get("is_deleted"):
            existing = await self._chats.find_by_mid(mid, conv_id=conv.id)
            if existing is None:
                await self._chats.upsert_message(
                    conv_id=conv.id,
                    mid=mid,
                    direction=DIRECTION_INBOUND if not is_echo else DIRECTION_OUTBOUND,
                    sender_type=SENDER_TYPE_USER if not is_echo else SENDER_TYPE_ADMIN,
                    msg_type="revoke",
                    message="",
                    created_at=occurred_at,
                )
            else:
                await self._chats.mark_revoked(mid=mid, conv_id=conv.id)
            return True

        msg_type, text, attachment = await self._classify_message(ctx, message)
        reply_to_id = await self._reply_to_id(conv.id, message)

        if is_echo:
            await self._chats.upsert_message(
                conv_id=conv.id,
                mid=mid,
                direction=DIRECTION_OUTBOUND,
                sender_type=SENDER_TYPE_ADMIN,
                msg_type=msg_type,
                message=text,
                attachment=attachment,
                reply_to_id=reply_to_id,
                created_at=occurred_at,
                sent_at=occurred_at,
            )
            existing = await self._chats.find_by_mid(mid, conv_id=conv.id)
            takeover = existing is not None and existing.sender_type != SENDER_TYPE_AGENT
            if takeover:
                await self._conversations.set_human_mode(conv.id)
            return True

        chat_id, inserted = await self._chats.upsert_message(
            conv_id=conv.id,
            mid=mid,
            direction=DIRECTION_INBOUND,
            sender_type=SENDER_TYPE_USER,
            msg_type=msg_type,
            message=text,
            attachment=attachment,
            reply_to_id=reply_to_id,
            created_at=occurred_at,
        )
        if inserted:
            await self._replies.enqueue(conv_id=conv.id, chat_id=chat_id)
        return True

    async def _handle_seen(self, event: dict[str, Any]) -> bool:
        mid = str((event.get("read") or {}).get("mid") or "")
        if not mid:
            return False
        await self._chats.mark_read(
            mid=mid, occurred_at=meta_timestamp_to_datetime(event.get("timestamp"))
        )
        return True

    async def _handle_reaction(self, ctx: IgConnectionContext, event: dict[str, Any]) -> bool:
        reaction = event.get("reaction") or {}
        target_mid = str(reaction.get("mid") or "")
        igsid = customer_igsid(event, ctx.ig_user_id)
        if not target_mid or not igsid:
            return False

        conv = await self._conversation(ctx, igsid, fetch_profile=True)
        action = str(reaction.get("action") or "react")
        emoji = str(reaction.get("emoji") or reaction.get("reaction") or "")
        mid = f"{target_mid}:reaction:{igsid}"
        reply_to = await self._chats.find_by_mid(target_mid, conv_id=conv.id)
        await self._chats.upsert_message(
            conv_id=conv.id,
            mid=mid,
            direction=DIRECTION_INBOUND,
            sender_type=SENDER_TYPE_USER,
            msg_type="reaction" if action != "unreact" else "revoke",
            message="" if action == "unreact" else emoji,
            attachment={"action": action, "mid": target_mid, "reaction": reaction.get("reaction")},
            reply_to_id=reply_to.id if reply_to else None,
            created_at=meta_timestamp_to_datetime(event.get("timestamp")),
        )
        return True

    async def _handle_postback(self, ctx: IgConnectionContext, event: dict[str, Any]) -> bool:
        postback = event.get("postback") or {}
        mid = str(postback.get("mid") or "")
        igsid = customer_igsid(event, ctx.ig_user_id)
        if not mid or not igsid:
            return False
        conv = await self._conversation(ctx, igsid, fetch_profile=True)
        title = str(postback.get("title") or "")
        chat_id, inserted = await self._chats.upsert_message(
            conv_id=conv.id,
            mid=mid,
            direction=DIRECTION_INBOUND,
            sender_type=SENDER_TYPE_USER,
            msg_type="postback",
            message=title,
            attachment={"payload": postback.get("payload"), "title": title},
            created_at=meta_timestamp_to_datetime(event.get("timestamp")),
        )
        if inserted:
            await self._replies.enqueue(conv_id=conv.id, chat_id=chat_id)
        return True

    async def _handle_edit(self, ctx: IgConnectionContext, event: dict[str, Any]) -> bool:
        edit = event.get("message_edit") or {}
        mid = str(edit.get("mid") or "")
        igsid = customer_igsid(event, ctx.ig_user_id)
        if not mid or not igsid:
            return False
        conv = await self._conversation(ctx, igsid, fetch_profile=False)
        text = str(edit.get("text") or "")
        updated = await self._chats.apply_edit(mid=mid, conv_id=conv.id, message=text)
        if not updated:
            await self._chats.upsert_message(
                conv_id=conv.id,
                mid=mid,
                direction=DIRECTION_INBOUND,
                sender_type=SENDER_TYPE_USER,
                msg_type="edit",
                message=text,
                created_at=meta_timestamp_to_datetime(event.get("timestamp")),
            )
        return True

    async def _handle_referral(self, ctx: IgConnectionContext, event: dict[str, Any]) -> bool:
        igsid = customer_igsid(event, ctx.ig_user_id)
        if not igsid:
            return False
        referral = event.get("referral") or {}
        occurred_at = meta_timestamp_to_datetime(event.get("timestamp"))
        mid = f"referral:{igsid}:{int(occurred_at.timestamp() * 1000)}"
        conv = await self._conversation(ctx, igsid, fetch_profile=True)
        await self._chats.upsert_message(
            conv_id=conv.id,
            mid=mid,
            direction=DIRECTION_INBOUND,
            sender_type=SENDER_TYPE_USER,
            msg_type="referral",
            message=str(referral.get("ref") or referral.get("source") or ""),
            attachment=referral,
            created_at=occurred_at,
        )
        return True

    async def _conversation(
        self, ctx: IgConnectionContext, igsid: str, *, fetch_profile: bool
    ) -> object:
        full_name = igsid
        username = None
        if fetch_profile:
            profile = await self._graph.fetch_profile(access_token=ctx.access_token, igsid=igsid)
            username = profile.get("username") or None
            full_name = profile.get("name") or username or igsid
        return await self._conversations.find_or_create(
            tenant_id=ctx.tenant_id,
            ig_connection_id=ctx.connection_id,
            igsid=igsid,
            full_name=full_name,
            username=username,
        )

    async def _reply_to_id(self, conv_id: str, message: dict[str, Any]) -> str | None:
        reply_to = message.get("reply_to") if isinstance(message.get("reply_to"), dict) else {}
        mid = str(reply_to.get("mid") or "")
        if not mid:
            return None
        replied = await self._chats.find_by_mid(mid, conv_id=conv_id)
        return replied.id if replied else None

    async def _classify_message(
        self, ctx: IgConnectionContext, message: dict[str, Any]
    ) -> tuple[str, str, Any | None]:
        text = str(message.get("text") or "")
        reply_to = message.get("reply_to") if isinstance(message.get("reply_to"), dict) else {}
        attachments = (
            message.get("attachments") if isinstance(message.get("attachments"), list) else []
        )
        first = attachments[0] if attachments and isinstance(attachments[0], dict) else None

        if message.get("is_unsupported"):
            return "unsupported", text, first

        if reply_to.get("story"):
            stored = await self._store_attachment(
                ctx, "story_reply", first or reply_to.get("story")
            )
            return "story_reply", text, stored

        if first is not None:
            raw_type = str(first.get("type") or "unsupported")
            msg_type = ATTACHMENT_TYPE_MAP.get(raw_type, "unsupported")
            stored = await self._store_attachment(ctx, msg_type, first)
            return msg_type, text, stored

        if message.get("quick_reply"):
            return "text", text, {"quick_reply": message.get("quick_reply")}

        if text:
            return "text", text, None
        return "unsupported", "", None

    async def _store_attachment(
        self, ctx: IgConnectionContext, media_type: str, attachment: Any
    ) -> Any:
        if not isinstance(attachment, dict):
            return attachment
        url = attachment_url(attachment)
        if media_type not in MEDIA_TYPES or not url or not self._storage.enabled:
            return attachment

        digest = hashlib.sha256(url.encode()).hexdigest()
        existing_url = await self._find_existing_media(ctx, digest)
        if existing_url:
            return {**attachment, "sha256": digest, "storage_url": existing_url}

        try:
            content, mime_type = await self._graph.fetch_media(
                url=url, access_token=ctx.access_token
            )
            if mime_type == PDF_MIME:
                content = await self._shrink_pdf(content, digest)
            object_path = self._storage.object_path(
                ctx.tenant_slug, media_type, digest[:16], mime_type
            )
            storage_url = await self._storage.upload(object_path, content, mime_type)
            return {**attachment, "sha256": digest, "storage_url": storage_url}
        except httpx.HTTPStatusError as e:
            body = e.response.text[:500]
            logger.exception(f"ig-meta webhook: failed to save media ({body})")
            return attachment
        except Exception:
            logger.exception("ig-meta webhook: failed to save media")
            return attachment

    async def _find_existing_media(self, ctx: IgConnectionContext, sha256: str) -> str | None:
        try:
            return await self._chats.find_storage_url_by_sha256(
                tenant_id=ctx.tenant_id, sha256=sha256
            )
        except Exception:
            await self._session.rollback()
            logger.exception(f"ig-meta webhook: lookup sha256 {sha256} gagal")
            return None

    async def _shrink_pdf(self, content: bytes, media_id: str) -> bytes:
        try:
            await asyncio.wait_for(self._pdf_semaphore.acquire(), PDF_QUEUE_TIMEOUT_SECONDS)
        except TimeoutError:
            logger.warning("ig-meta webhook: antrean pdf %s penuh, file asli dipakai", media_id)
            return content
        try:
            shrunk = await shrink_pdf_isolated(content, constants.SUPABASE_MAX_OBJECT_BYTES)
        finally:
            self._pdf_semaphore.release()
        return shrunk
