import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.modules.whatsapp.schema import ConversationListRequest
from app.modules.whatsapp.service import (
    AILENE_SDR_OPENING_MESSAGE,
    WhatsAppInboxService,
    WhatsAppWebhookService,
)


class _Auth:
    async def authenticate(self, token: str) -> dict:
        return {"tenants": [{"id": "tenant-a"}]}


class _Tenants:
    def __init__(self, active_agent_id: str | None) -> None:
        self._tenant = SimpleNamespace(active_agent_id=active_agent_id)
        self.calls = 0

    async def find_by_id(self, tenant_id: str) -> SimpleNamespace:
        self.calls += 1
        return self._tenant


class _Conversations:
    async def count_filtered(self, filters: object) -> int:
        return 0

    async def list_filtered(self, filters: object, *, limit: int, skip: int) -> list:
        return []


class WhatsAppConversationMetaPagingTest(unittest.IsolatedAsyncioTestCase):
    async def test_has_active_agent_is_true_when_tenant_has_an_active_agent(self) -> None:
        data, tenants = await self._conversations("agent-a")

        self.assertEqual(tenants.calls, 1)
        self.assertEqual(
            data["metapaging"],
            {
                "total_data": 0,
                "total_page": 0,
                "current_page": 1,
                "page_size": 20,
                "has_active_agent": True,
            },
        )

    async def test_has_active_agent_is_false_for_empty_list_without_active_agent(self) -> None:
        data, tenants = await self._conversations(None)

        self.assertEqual(tenants.calls, 1)
        self.assertEqual(data["list"], [])
        self.assertEqual(
            data["metapaging"],
            {
                "total_data": 0,
                "total_page": 0,
                "current_page": 1,
                "page_size": 20,
                "has_active_agent": False,
            },
        )

    async def _conversations(self, active_agent_id: str | None) -> tuple[dict, _Tenants]:
        tenants = _Tenants(active_agent_id)
        service = WhatsAppInboxService(
            session=SimpleNamespace(),
            auth=_Auth(),
            tenants=tenants,
            connections=SimpleNamespace(),
            conversations=_Conversations(),
            chats=SimpleNamespace(),
            messages=SimpleNamespace(),
            cache=SimpleNamespace(),
        )
        data = await service.conversations(ConversationListRequest(tenant_id="tenant-a"), "token")
        return data, tenants


class WhatsAppPdfQueueTest(unittest.IsolatedAsyncioTestCase):
    async def test_busy_pdf_queue_uses_original(self) -> None:
        service = WhatsAppWebhookService(
            SimpleNamespace(),
            connections=SimpleNamespace(),
            conversations=SimpleNamespace(),
            chats=SimpleNamespace(),
            media=SimpleNamespace(),
            storage=SimpleNamespace(),
            replies=SimpleNamespace(),
            cache=SimpleNamespace(),
            pdf_semaphore=asyncio.Semaphore(0),
        )

        with patch("app.modules.whatsapp.service.PDF_QUEUE_TIMEOUT_SECONDS", 0.001):
            result = await service._shrink_pdf(b"original", "media-id")

        self.assertEqual(result, b"original")


class WhatsAppStaffEchoTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_ailene_opening_preserves_the_current_mode(self) -> None:
        for tenant_slug, message, takeover in (
            ("ailene", AILENE_SDR_OPENING_MESSAGE, False),
            ("ailene", AILENE_SDR_OPENING_MESSAGE.replace(". ", ".\n"), False),
            ("ailene", "Halo, saya dari tim SDR.", True),
            ("other", AILENE_SDR_OPENING_MESSAGE, True),
        ):
            with self.subTest(tenant_slug=tenant_slug, message=message):
                conversations = SimpleNamespace(
                    find_or_create=AsyncMock(return_value=SimpleNamespace(id="conv-a")),
                    set_human_mode=AsyncMock(),
                )
                chats = SimpleNamespace(
                    upsert_message=AsyncMock(),
                    find_by_wam_id=AsyncMock(return_value=SimpleNamespace(sender_type="admin")),
                )
                cache = SimpleNamespace(delete_mode=AsyncMock())
                replies = SimpleNamespace(lock_for_echo=AsyncMock(), enqueue=AsyncMock())
                service = WhatsAppWebhookService(
                    SimpleNamespace(commit=AsyncMock()),
                    connections=SimpleNamespace(),
                    conversations=conversations,
                    chats=chats,
                    media=SimpleNamespace(),
                    storage=SimpleNamespace(),
                    replies=replies,
                    cache=cache,
                    pdf_semaphore=asyncio.Semaphore(1),
                )
                await service._handle_echoes(
                    SimpleNamespace(
                        tenant_slug=tenant_slug, tenant_id="tenant-a", connection_id="phone-id"
                    ),
                    {
                        "message_echoes": [
                            {
                                "id": "wam-id",
                                "type": "text",
                                "timestamp": "1796976000",
                                "to": "6281234567890",
                                "text": {"body": message},
                            }
                        ]
                    },
                )
                self.assertEqual(conversations.set_human_mode.await_count, int(takeover))
                self.assertEqual(cache.delete_mode.await_count, int(takeover))
                chats.upsert_message.assert_awaited_once()
                replies.enqueue.assert_not_awaited()


class WhatsAppInboundTestModeTest(unittest.IsolatedAsyncioTestCase):
    async def test_inbound_becomes_human_when_test_mode_blocks_ai(self) -> None:
        for allowed, inserted in ((False, True), (True, True), (False, False)):
            with self.subTest(allowed=allowed, inserted=inserted):
                conversations = SimpleNamespace(
                    find_or_create=AsyncMock(return_value=SimpleNamespace(id="conv-a")),
                    set_human_mode=AsyncMock(),
                )
                chats = SimpleNamespace(upsert_message=AsyncMock(return_value=("chat-a", inserted)))
                replies = SimpleNamespace(
                    allows_ai=AsyncMock(return_value=allowed), enqueue=AsyncMock()
                )
                cache = SimpleNamespace(delete_mode=AsyncMock())
                service = WhatsAppWebhookService(
                    SimpleNamespace(),
                    connections=SimpleNamespace(),
                    conversations=conversations,
                    chats=chats,
                    media=SimpleNamespace(),
                    storage=SimpleNamespace(),
                    replies=replies,
                    cache=cache,
                    pdf_semaphore=asyncio.Semaphore(1),
                )
                await service._append_inbound_chat(
                    tenant_id="tenant-a",
                    meta_connection_id="connection-a",
                    full_name="Contact",
                    phone_number="6281234567890",
                    wam_id="wam-a",
                    msg_type="text",
                    message="Halo",
                    attachment=None,
                    sent_at_unix="1796976000",
                    context_wam_id=None,
                )
                chats.upsert_message.assert_awaited_once()
                self.assertEqual(replies.enqueue.await_count, int(inserted and allowed))
                self.assertEqual(
                    conversations.set_human_mode.await_count, int(inserted and not allowed)
                )
                self.assertEqual(cache.delete_mode.await_count, int(inserted and not allowed))
