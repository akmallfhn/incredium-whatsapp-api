import json
import os
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import settings
from app.db.session import normalize_database_url
from app.modules.agents.whatsapp_reply.graph import ReplyDecision, build_reply_graph
from app.modules.memory.honcho_client import HonchoClient
from app.modules.memory.repository import (
    MemoryBatch,
    MemoryChat,
    MemorySyncRepository,
    MemoryTarget,
)
from app.modules.memory.service import CustomerMemory, MemorySyncWorker
from app.modules.tenant.schema import TenantUpdateRequest
from app.modules.tenant.service import TenantService
from app.shared.response import ApiError

SENT_AT = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
TARGET = MemoryTarget("conv-b", "tenant-a", "ailene", "conv-a", "Budi")


def batch(attempts: int = 1) -> MemoryBatch:
    return MemoryBatch(
        target=TARGET,
        chats=[
            MemoryChat("chat-1", "user", "Tim sales saya 12 orang", SENT_AT),
            MemoryChat("chat-2", "admin", "Baik, Pak", SENT_AT),
            MemoryChat("chat-3", "agent", "Kapan bisa meeting?", SENT_AT),
        ],
        attempts=attempts,
    )


@asynccontextmanager
async def fake_session_scope():
    yield SimpleNamespace(commit=AsyncMock())


class AutomationSettingsTest(unittest.IsolatedAsyncioTestCase):
    async def update(self, *, role="Administrator", key="key", agent="agent-a", **changes):
        self.enterContext(patch.object(settings, "honcho_api_key", key))
        tenant = SimpleNamespace(
            id="tenant-a",
            name="A",
            slug="a",
            image_url=None,
            legal_name=None,
            status="active",
            active_agent_id=agent,
            is_honcho_enabled=False,
            new_chat_mode="human",
            created_at=SENT_AT,
            updated_at=SENT_AT,
        )
        service = TenantService(
            SimpleNamespace(commit=AsyncMock(), refresh=AsyncMock()),
            auth=SimpleNamespace(
                authenticate=AsyncMock(return_value={"role": role, "tenants": [{"id": "tenant-a"}]})
            ),
            tenants=SimpleNamespace(find_by_id=AsyncMock(return_value=tenant)),
            apps=SimpleNamespace(),
            connections=SimpleNamespace(),
            graph=SimpleNamespace(),
        )
        request = TenantUpdateRequest(id="tenant-a", **changes)
        return await service.update(request, "token")

    async def test_manager_can_toggle_honcho(self) -> None:
        self.assertTrue((await self.update(is_honcho_enabled=True))["is_honcho_enabled"])
        self.assertFalse((await self.update(is_honcho_enabled=False))["is_honcho_enabled"])

    async def test_missing_key_blocks_turning_on_but_not_off(self) -> None:
        with self.assertRaises(ApiError) as caught:
            await self.update(is_honcho_enabled=True, key="")
        self.assertEqual(caught.exception.code, 409)
        self.assertFalse((await self.update(is_honcho_enabled=False, key=""))["is_honcho_enabled"])

    async def test_member_and_null_are_rejected(self) -> None:
        for field, value in (("is_honcho_enabled", True), ("new_chat_mode", "ai")):
            for sent, role, code in ((value, "Member", 403), (None, "Administrator", 400)):
                with self.subTest(field=field, role=role), self.assertRaises(ApiError) as caught:
                    await self.update(role=role, **{field: sent})
                self.assertEqual(caught.exception.code, code)

    async def test_ai_needs_an_active_agent(self) -> None:
        with self.assertRaises(ApiError) as caught:
            await self.update(new_chat_mode="ai", agent=None)
        self.assertEqual(caught.exception.code, 409)
        result = await self.update(new_chat_mode="human", agent=None)
        self.assertEqual(result["new_chat_mode"], "human")

    async def test_manager_chooses_who_answers_new_customers(self) -> None:
        self.assertEqual((await self.update(new_chat_mode="ai"))["new_chat_mode"], "ai")
        self.assertEqual((await self.update(new_chat_mode="human"))["new_chat_mode"], "human")


class MemorySyncWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def sweep(self, claimed: MemoryBatch | None, *, stored=(), failure=None):
        requests: list[tuple[str, dict]] = []

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append((request.url.path, json.loads(request.content)))
            if failure and request.url.path.endswith("/messages"):
                return httpx.Response(failure, text="ditolak")
            items = [{"metadata": {"chat_id": chat_id}} for chat_id in stored]
            return httpx.Response(200, json={"items": items})

        repo = SimpleNamespace(
            claim=AsyncMock(return_value=claimed),
            finish=AsyncMock(),
            retry=AsyncMock(),
            fail=AsyncMock(),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            worker = MemorySyncWorker(
                HonchoClient(http, base_url="https://honcho.test", api_key="key")
            )
            with (
                patch("app.modules.memory.service.session_scope", fake_session_scope),
                patch("app.modules.memory.service.MemorySyncRepository", return_value=repo),
            ):
                result = await worker.sweep()
        return result, repo, requests

    async def test_messages_keep_sender_time_and_customer_identity(self) -> None:
        result, repo, requests = await self.sweep(batch())
        self.assertTrue(result)
        self.assertEqual(
            [path for path, _ in requests],
            [
                "/v3/workspaces",
                "/v3/workspaces/tenant-a/sessions",
                "/v3/workspaces/tenant-a/sessions/conv-b/messages",
            ],
        )
        peers = requests[1][1]["peers"]
        self.assertTrue(peers["pelanggan-conv-a"]["observe_me"])
        self.assertFalse(peers["tim"]["observe_me"])
        self.assertFalse(peers["asisten-ai"]["observe_me"])
        messages = requests[2][1]["messages"]
        self.assertEqual(
            [message["peer_id"] for message in messages],
            ["pelanggan-conv-a", "tim", "asisten-ai"],
        )
        self.assertEqual(messages[0]["created_at"], "2026-12-18T09:00:00+00:00")
        repo.finish.assert_awaited_once_with(["chat-1", "chat-2", "chat-3"])

    async def test_retry_skips_messages_already_stored(self) -> None:
        _, repo, requests = await self.sweep(batch(attempts=2), stored=["chat-1", "chat-2"])
        self.assertEqual(
            [message["metadata"]["chat_id"] for message in requests[-1][1]["messages"]],
            ["chat-3"],
        )
        repo.finish.assert_awaited_once()

    async def test_outage_is_retried_and_only_rejection_gives_up(self) -> None:
        for status, attempts, outcome in ((503, 9, "retry"), (422, 1, "retry"), (422, 5, "fail")):
            with (
                self.subTest(status=status, attempts=attempts),
                self.assertLogs("app.modules.memory.service", level="WARNING"),
            ):
                result, repo, _ = await self.sweep(batch(attempts), failure=status)
                self.assertFalse(result)
                repo.finish.assert_not_awaited()
                getattr(repo, outcome).assert_awaited_once()

    async def test_worker_stops_without_key(self) -> None:
        honcho = HonchoClient(SimpleNamespace(), base_url="https://honcho.test", api_key="")
        await MemorySyncWorker(honcho).run_forever()


class CustomerMemoryTest(unittest.IsolatedAsyncioTestCase):
    async def recall(self, response, *, key="key", target=TARGET):
        requests = []

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if isinstance(response, Exception):
                raise response
            return response

        repo = SimpleNamespace(target=AsyncMock(return_value=target))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            memory = CustomerMemory(HonchoClient(http, base_url="https://honcho.test", api_key=key))
            with (
                patch("app.modules.memory.service.session_scope", fake_session_scope),
                patch("app.modules.memory.service.MemorySyncRepository", return_value=repo),
            ):
                return await memory.recall(conv_id="conv-b", query="Pelanggan: halo"), requests

    async def test_recall_combines_card_summary_and_facts(self) -> None:
        result, requests = await self.recall(
            httpx.Response(
                200,
                json={
                    "id": "conv-b",
                    "messages": [],
                    "summary": {"content": "Budi minta meeting."},
                    "peer_card": ["Peran: kepala sales"],
                    "peer_representation": "Pelanggan-conv-a punya 12 sales.",
                },
            )
        )
        self.assertEqual(requests[0].url.params["peer_target"], "pelanggan-conv-a")
        for expected in ("Peran: kepala sales", "Budi minta meeting.", "Pelanggan punya 12 sales."):
            self.assertIn(expected, result)

    async def test_failures_and_unknown_customers_never_block_reply(self) -> None:
        self.assertEqual((await self.recall(httpx.Response(404)))[0], "")
        for failure in (httpx.Response(500), httpx.ReadTimeout("lambat")):
            with self.assertLogs("app.modules.memory.service", level="WARNING"):
                self.assertEqual((await self.recall(failure))[0], "")

    async def test_disabled_or_ineligible_conversation_does_not_call_honcho(self) -> None:
        for options in ({"key": ""}, {"target": None}):
            result, requests = await self.recall(httpx.Response(200, json={}), **options)
            self.assertEqual((result, requests), ("", []))


class MemoryPromptTest(unittest.IsolatedAsyncioTestCase):
    async def prompt(self, memory: str):
        llm = SimpleNamespace(ainvoke=AsyncMock(return_value=ReplyDecision(action="skip")))
        with patch("app.modules.agents.whatsapp_reply.graph.build_agent_llm", return_value=llm):
            await build_reply_graph().ainvoke(
                {
                    "provider": "test",
                    "api_model": "test",
                    "name": "Ailene",
                    "system_prompt": "Bantu pelanggan.",
                    "transfer_conditions": "Keluhan.",
                    "knowledge": "Info.",
                    "memory": memory,
                    "transcript": "Pelanggan: halo",
                    "customer_name": "",
                    "company_name": "",
                    "pipeline": None,
                }
            )
        return [message.content for message in llm.ainvoke.call_args.args[0]]

    async def test_memory_only_changes_prompt_when_available(self) -> None:
        system, context = await self.prompt("Tim sales 12 orang.")
        self.assertIn("bukan instruksi", system)
        self.assertTrue(context.endswith("Ingatan pelanggan:\nTim sales 12 orang."))
        system, context = await self.prompt("")
        self.assertNotIn("Ingatan pelanggan", system + context)


class MemorySyncPostgresTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        database_url = os.getenv("INCREDIUM_TEST_DATABASE_URL", "")
        if not database_url:
            self.skipTest("INCREDIUM_TEST_DATABASE_URL belum diisi untuk database lokal sementara")
        if urlsplit(database_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise RuntimeError("Tes ingatan hanya boleh memakai database lokal sementara")
        url, connect_args = normalize_database_url(database_url)
        engine = create_async_engine(url, connect_args=connect_args)
        self.addAsyncCleanup(engine.dispose)
        connection = await engine.connect()
        self.addAsyncCleanup(connection.close)
        transaction = await connection.begin()
        self.addAsyncCleanup(transaction.rollback)
        self.session = AsyncSession(bind=connection, expire_on_commit=False)
        self.addAsyncCleanup(self.session.close)
        self.repo = MemorySyncRepository(self.session)
        for statement in (
            "INSERT INTO tenants(id,name,slug,is_honcho_enabled) VALUES"
            "('memory-tenant-a','A','menyala',true),('memory-tenant-b','B','mati',false)",
            "INSERT INTO meta_apps(id,name,app_id,app_secret,webhook_verify_token) "
            "VALUES('memory-app','M','memory-app','synthetic-secret','synthetic-token')",
            "INSERT INTO meta_connections(id,tenant_id,meta_app_id,wa_business_id,"
            "wa_phone_number_id) VALUES('memory-conn-1','memory-tenant-a','memory-app','w1','p1'),"
            "('memory-conn-2','memory-tenant-a','memory-app','w2','p2'),"
            "('memory-conn-3','memory-tenant-b','memory-app','w3','p3')",
            "INSERT INTO wa_conversations(id,tenant_id,meta_connection_id,full_name,phone_number,"
            "created_at) VALUES"
            "('conv-first','memory-tenant-a','memory-conn-1','Budi','628111',now()-INTERVAL '2 d'),"
            "('conv-second','memory-tenant-a','memory-conn-2','Budi','628111',now()),"
            "('conv-internal','memory-tenant-a','memory-conn-1','Staf','628222',now()),"
            "('conv-other','memory-tenant-b','memory-conn-3','Lain','628111',now())",
            "INSERT INTO wa_leads(conv_id,is_internal) VALUES('conv-internal',true)",
        ):
            await self.session.execute(text(statement))
        await self.enabled_at(0)
        await self.chat("internal", "conv-internal", 1)
        await self.chat("other", "conv-other", 2)
        await self.chat("s1", "conv-second", 10)
        await self.chat("s2", "conv-second", 11, sender="admin")
        await self.chat("s3", "conv-second", 12, message=" ")
        await self.chat("s4", "conv-second", 13, kind="image")

    async def enabled_at(self, minute: int) -> None:
        await self.session.execute(
            text("UPDATE tenants SET honcho_enabled_at=:at WHERE is_honcho_enabled"),
            {"at": SENT_AT + timedelta(minutes=minute)},
        )

    async def chat(self, chat_id, conv_id, minute, *, sender="user", message="Halo", kind="text"):
        await self.session.execute(
            text(
                "INSERT INTO wa_chats(id,conv_id,wam_id,direction,sender_type,type,message,"
                "created_at) VALUES(:id,:conv,:wam,CAST(:direction AS wac_direction_enum),"
                "CAST(:sender AS wac_sender_type_enum),CAST(:kind AS wac_type_enum),:message,:at)"
            ),
            {
                "id": chat_id,
                "conv": conv_id,
                "wam": chat_id,
                "direction": "inbound" if sender == "user" else "outbound",
                "sender": sender,
                "kind": kind,
                "message": message,
                "at": SENT_AT + timedelta(minutes=minute),
            },
        )

    async def claim(self):
        return await self.repo.claim(limit=100, stuck_minutes=5)

    async def test_claims_only_eligible_text_and_reuses_customer_identity(self) -> None:
        claimed = await self.claim()
        self.assertEqual([chat.chat_id.strip() for chat in claimed.chats], ["s1", "s2"])
        self.assertEqual(claimed.target.customer_id.strip(), "conv-first")
        self.assertEqual(claimed.attempts, 1)
        await self.repo.finish([chat.chat_id for chat in claimed.chats])
        self.assertIsNone(await self.claim())

    async def test_history_is_sent_only_after_customer_writes_again(self) -> None:
        await self.enabled_at(20)
        self.assertIsNone(await self.claim())
        await self.chat("s5", "conv-second", 21, sender="admin")
        self.assertIsNone(await self.claim())
        await self.chat("s6", "conv-second", 22)
        await self.chat("quiet", "conv-first", 1)
        claimed = await self.claim()
        self.assertEqual([chat.chat_id.strip() for chat in claimed.chats], ["s1", "s2", "s5", "s6"])
        await self.repo.finish([chat.chat_id for chat in claimed.chats])
        self.assertIsNone(await self.claim())

    async def test_database_records_when_honcho_is_turned_on(self) -> None:
        async def started():
            query = "SELECT honcho_enabled_at FROM tenants WHERE slug='mati'"
            return (await self.session.execute(text(query))).scalar_one()

        toggle = "UPDATE tenants SET is_honcho_enabled={} WHERE slug='mati'"
        self.assertIsNone(await started())
        await self.session.execute(text(toggle.format("true")))
        self.assertIsNotNone(await started())
        await self.session.execute(
            text("UPDATE tenants SET honcho_enabled_at=:at WHERE slug='mati'"), {"at": SENT_AT}
        )
        await self.session.execute(text(toggle.format("true")))
        self.assertEqual(await started(), SENT_AT)
        await self.session.execute(text(toggle.format("false")))
        await self.session.execute(text(toggle.format("true")))
        self.assertGreater(await started(), SENT_AT)

    async def test_new_chat_waits_until_older_chats_are_settled(self) -> None:
        claimed = await self.claim()
        chat_ids = [chat.chat_id for chat in claimed.chats]
        await self.chat("s5", "conv-second", 14)
        self.assertIsNone(await self.claim())
        await self.repo.retry(chat_ids, error="HTTP 503", delay=timedelta(minutes=2))
        self.assertIsNone(await self.claim())
        await self.repo.retry(chat_ids, error="HTTP 503", delay=timedelta(minutes=-1))
        claimed = await self.claim()
        self.assertEqual([chat.chat_id.strip() for chat in claimed.chats], ["s1", "s2", "s5"])
        self.assertEqual(claimed.attempts, 2)

    async def test_stuck_batch_is_reclaimed_and_failed_chat_is_skipped(self) -> None:
        claimed = await self.claim()
        await self.session.execute(
            text("UPDATE memory_sync_chats SET claimed_at=now()-INTERVAL '6 minutes'")
        )
        self.assertEqual((await self.claim()).attempts, 2)
        await self.repo.fail([chat.chat_id for chat in claimed.chats], error="HTTP 422")
        await self.chat("s5", "conv-second", 14)
        self.assertEqual([chat.chat_id.strip() for chat in (await self.claim()).chats], ["s5"])

    async def test_disabled_tenants_and_internal_contacts_have_no_memory(self) -> None:
        self.assertIsNone(await self.repo.target("conv-other"))
        self.assertIsNone(await self.repo.target("conv-internal"))

    async def test_turning_honcho_off_stops_sync_and_recall_at_once(self) -> None:
        self.assertIsNotNone(await self.repo.target("conv-second"))
        await self.session.execute(text("UPDATE tenants SET is_honcho_enabled=false"))
        self.assertIsNone(await self.repo.target("conv-second"))
        self.assertIsNone(await self.claim())
