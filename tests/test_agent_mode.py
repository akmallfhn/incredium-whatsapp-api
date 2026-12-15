import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import Settings, settings
from app.db.session import normalize_database_url
from app.modules.agents.whatsapp_reply.repository import AgentReplyRepository, ClaimedReply
from app.modules.agents.whatsapp_reply.service import AgentReplyWorker
from app.modules.whatsapp.repository import WaConversationRepository

TEST_PHONE = "6281234567890"
OTHER_PHONE = "6281234567891"


class TestModeConfigTest(unittest.TestCase):
    def test_test_mode_is_enabled_by_default(self) -> None:
        config = Settings(_env_file=None)
        self.assertTrue(config.ailene_ai_test_mode)


class TestModeWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_contact_does_not_load_cached_agent_or_call_llm(self) -> None:
        cache = SimpleNamespace(get_agent=AsyncMock())
        worker = AgentReplyWorker(
            messages=SimpleNamespace(), cache=cache, pipelines=SimpleNamespace()
        )
        worker._graph = SimpleNamespace(ainvoke=AsyncMock())
        repo = SimpleNamespace(
            conversation=AsyncMock(return_value=SimpleNamespace(tenant_id="pilot-ailene")),
            allows_ai=AsyncMock(return_value=False),
            is_internal=AsyncMock(),
        )

        @asynccontextmanager
        async def session_scope():
            yield SimpleNamespace()

        with (
            patch("app.modules.agents.whatsapp_reply.service.session_scope", session_scope),
            patch(
                "app.modules.agents.whatsapp_reply.service.AgentReplyRepository", return_value=repo
            ),
        ):
            self.assertIsNone(await worker._load(ClaimedReply("blocked-conv", 1, "inbound-a")))
        cache.get_agent.assert_not_awaited()
        worker._graph.ainvoke.assert_not_awaited()


class TestModePostgresTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        database_url = os.getenv("INCREDIUM_TEST_DATABASE_URL", "")
        if not database_url:
            self.skipTest("INCREDIUM_TEST_DATABASE_URL belum diisi untuk database lokal sementara")
        if urlsplit(database_url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise RuntimeError("Tes pilot hanya boleh memakai database lokal sementara")
        url, connect_args = normalize_database_url(database_url)
        self.engine = create_async_engine(url, connect_args=connect_args)
        self.addAsyncCleanup(self.engine.dispose)
        self.connection = await self.engine.connect()
        self.addAsyncCleanup(self.connection.close)
        transaction = await self.connection.begin()
        self.addAsyncCleanup(transaction.rollback)
        self.session = AsyncSession(bind=self.connection, expire_on_commit=False)
        self.addAsyncCleanup(self.session.close)
        self.enterContext(patch.object(settings, "ailene_ai_test_mode", True))
        for statement in (
            "INSERT INTO tenants(id,name,slug) VALUES ('pilot-ailene','Pilot Ailene','ailene'),"
            "('pilot-other','Pilot Other','pilot-other')",
            "INSERT INTO agents(id,tenant_id,name,system_prompt,transfer_conditions) VALUES"
            "('pilot-agent-000000001','pilot-ailene','Pilot','Prompt','Transfer'),"
            "('other-agent-000000001','pilot-other','Other','Prompt','Transfer')",
            "UPDATE tenants SET active_agent_id=CASE WHEN id='pilot-ailene' "
            "THEN 'pilot-agent-000000001' ELSE 'other-agent-000000001' END "
            "WHERE id IN ('pilot-ailene','pilot-other')",
            "INSERT INTO meta_apps(id,name,app_id,app_secret,webhook_verify_token) "
            "VALUES('pilot-app','Pilot','pilot-app','synthetic-secret','synthetic-token')",
            "INSERT INTO meta_connections(id,tenant_id,meta_app_id,wa_business_id,"
            "wa_phone_number_id) "
            "VALUES('pilot-connection','pilot-ailene','pilot-app','pilot-waba','pilot-phone'),"
            "('pilot-conn-other','pilot-other','pilot-app','other-waba','other-phone')",
        ):
            await self.session.execute(text(statement))

    async def conversation(self, phone: str, *, other_tenant=False):
        return await WaConversationRepository(self.session).find_or_create(
            tenant_id="pilot-other" if other_tenant else "pilot-ailene",
            meta_connection_id="pilot-conn-other" if other_tenant else "pilot-connection",
            full_name="Synthetic contact",
            phone_number=phone,
        )

    async def mode(self, conv_id: str) -> str:
        return (
            await self.session.execute(
                text("SELECT mode::text FROM wa_leads WHERE conv_id=:id"), {"id": conv_id}
            )
        ).scalar_one()

    async def job(self, conv_id: str) -> ClaimedReply:
        chat_id = (
            await self.session.execute(
                text(
                    "INSERT INTO wa_chats(conv_id,wam_id,direction,sender_type,type,message) "
                    "VALUES(:id,:wam,'inbound','user','text','Synthetic inbound') RETURNING id"
                ),
                {"id": conv_id, "wam": conv_id},
            )
        ).scalar_one()
        await AgentReplyRepository(self.session).enqueue(conv_id=conv_id, chat_id=chat_id)
        await self.session.execute(
            text(
                "UPDATE agent_reply_jobs SET status='processing', claimed_generation=generation, "
                "due_at=now()-INTERVAL '1 second' WHERE conv_id=:id"
            ),
            {"id": conv_id},
        )
        return ClaimedReply(conv_id, 1, chat_id)

    async def test_test_mode_starts_all_ailene_contacts_as_human(self) -> None:
        for phone in (TEST_PHONE, OTHER_PHONE):
            conv = await self.conversation(phone)
            self.assertEqual(await self.mode(conv.id), "human")
            self.assertFalse(await AgentReplyRepository(self.session).allows_ai(conv.id))
        other = await self.conversation(OTHER_PHONE, other_tenant=True)
        self.assertEqual(await self.mode(other.id), "ai")
        self.assertTrue(await AgentReplyRepository(self.session).allows_ai(other.id))

    async def test_no_agent_and_existing_human_stay_human(self) -> None:
        await self.session.execute(
            text("UPDATE tenants SET active_agent_id=NULL WHERE id='pilot-ailene'")
        )
        conv = await self.conversation(TEST_PHONE)
        self.assertEqual(await self.mode(conv.id), "human")
        await self.session.execute(
            text(
                "UPDATE tenants SET active_agent_id='pilot-agent-000000001' WHERE id='pilot-ailene'"
            )
        )
        await self.conversation(TEST_PHONE)
        self.assertEqual(await self.mode(conv.id), "human")

    async def test_send_and_pipeline_guards_block_even_if_mode_is_manually_ai(self) -> None:
        conv = await self.conversation(TEST_PHONE)
        await self.session.execute(
            text("UPDATE wa_leads SET mode='ai' WHERE conv_id=:id"), {"id": conv.id}
        )
        job = await self.job(conv.id)
        repo = AgentReplyRepository(self.session)
        credentials = {"agent_id": "pilot-agent-000000001", "version": 1}
        self.assertFalse(await repo.allows_ai(conv.id))
        self.assertFalse(await repo.guard_processing_locked(job, **credentials))
        self.assertFalse(await repo.start_sending(job, **credentials))
        settings.ailene_ai_test_mode = False
        self.assertTrue(await repo.allows_ai(conv.id))
        self.assertTrue(await repo.guard_processing_locked(job, **credentials))
        self.assertTrue(await repo.start_sending(job, **credentials))
        self.assertTrue(await repo.guard_send_locked(job, **credentials))
        settings.ailene_ai_test_mode = True
        self.assertFalse(await repo.guard_send_locked(job, **credentials))

    async def test_disabling_test_mode_restores_normal_new_conversation_rules(self) -> None:
        existing = await self.conversation(TEST_PHONE)
        settings.ailene_ai_test_mode = False
        conv = await self.conversation(OTHER_PHONE)
        self.assertEqual(await self.mode(conv.id), "ai")
        self.assertTrue(await AgentReplyRepository(self.session).allows_ai(conv.id))
        await self.conversation(TEST_PHONE)
        self.assertEqual(await self.mode(existing.id), "human")
