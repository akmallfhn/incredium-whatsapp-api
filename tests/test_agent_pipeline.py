import json
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from app.modules.agents.whatsapp_reply.graph import ReplyDecision, build_reply_graph
from app.modules.agents.whatsapp_reply.pipeline_client import AilenePipelineClient, PipelineContext
from app.modules.agents.whatsapp_reply.repository import ClaimedReply
from app.modules.agents.whatsapp_reply.service import AgentReplyWorker


def pipeline_context() -> PipelineContext:
    return PipelineContext.model_validate(
        {
            "pipeline_id": 12,
            "stage_code": "triaging",
            "updated_at": "2026-12-14T01:00:00.123456Z",
            "linked_at": "2026-12-14T00:00:00Z",
            "allowed_stages": [{"code": "qualified", "name": "Qualified"}],
        }
    )


class PipelineClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_context_and_update_use_server_identity_and_version(self) -> None:
        requests = []

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            data = pipeline_context().model_dump(mode="json")
            return httpx.Response(200, json={"data": data})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            client = AilenePipelineClient(
                http, base_url="https://ailene.test/", client_secret="key"
            )
            context = await client.context("conversation-a")
            self.assertTrue(
                await client.update_stage(
                    conv_id="conversation-a",
                    chat_id="inbound-a",
                    context=context,
                    stage="qualified",
                    reason="Pelanggan bersedia meeting untuk kebutuhan tim.",
                )
            )
        self.assertEqual(requests[0].url.path, "/api/v2/whatsapp/automation/pipeline")
        self.assertEqual(requests[1].headers["Authorization"], "Bearer key")
        body = json.loads(requests[1].content)
        self.assertEqual(body["pipeline_id"], 12)
        self.assertEqual(body["conv_id"], "conversation-a")
        self.assertEqual(body["chat_id"], "inbound-a")
        self.assertEqual(body["expected_stage"], "triaging")
        self.assertEqual(body["expected_updated_at"], "2026-12-14T01:00:00.123456+00:00")
        self.assertEqual(body["expected_linked_at"], "2026-12-14T00:00:00+00:00")

    async def test_unlinked_and_invalid_stage_do_not_mutate_pipeline(self) -> None:
        handle = Mock(return_value=httpx.Response(200, json={"data": None}))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            client = AilenePipelineClient(http, base_url="https://ailene.test", client_secret="key")
            self.assertIsNone(await client.context("conversation-a"))
            for stage, reason in [("closed_won", "Won"), ("qualified", " ")]:
                self.assertFalse(
                    await client.update_stage(
                        conv_id="conversation-a",
                        chat_id="inbound-a",
                        context=pipeline_context(),
                        stage=stage,
                        reason=reason,
                    )
                )
        self.assertEqual(handle.call_count, 1)

    async def test_conflicts_are_ignored_and_outages_raise_for_job_retry(self) -> None:
        for status in (409, 503):
            with self.subTest(status=status):
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda _: httpx.Response(status))
                ) as http:
                    client = AilenePipelineClient(
                        http, base_url="https://ailene.test", client_secret="key"
                    )
                    call = client.update_stage(
                        conv_id="conversation-a",
                        chat_id="inbound-a",
                        context=pipeline_context(),
                        stage="qualified",
                        reason="Bersedia meeting.",
                    )
                    if status == 409:
                        self.assertFalse(await call)
                    else:
                        with self.assertRaises(httpx.HTTPStatusError):
                            await call


class PipelineGraphTest(unittest.IsolatedAsyncioTestCase):
    async def test_transfer_can_carry_pipeline_progress(self) -> None:
        decision = ReplyDecision(
            action="transfer",
            pipeline_stage="qualified",
            pipeline_reason="Bersedia meeting dengan kebutuhan bisnis jelas.",
        )
        llm = SimpleNamespace(ainvoke=AsyncMock(return_value=decision))
        with patch("app.modules.agents.whatsapp_reply.graph.build_agent_llm", return_value=llm):
            state = await build_reply_graph().ainvoke(
                {
                    "provider": "test",
                    "api_model": "test",
                    "name": "Ailene",
                    "system_prompt": "Bantu first meeting.",
                    "transfer_conditions": "Jadwal lengkap.",
                    "knowledge": "Konsultasi awal.",
                    "transcript": "Pelanggan: Tim HR butuh AI. Bisa 18 Desember, 10 WIB.",
                    "pipeline": pipeline_context(),
                }
            )
        self.assertEqual(state["decision"], decision)
        messages = llm.ainvoke.call_args.args[0]
        self.assertIn('"allowed_stages"', messages[1].content)


class PipelineWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def run_worker(
        self, *, slug="ailene", current=True, enabled=True, linked=True, update_error=None
    ):
        pipelines = SimpleNamespace(
            enabled=enabled,
            context=AsyncMock(return_value=pipeline_context() if linked else None),
            update_stage=AsyncMock(return_value=True, side_effect=update_error),
        )
        cache = SimpleNamespace(delete_agent=AsyncMock(), delete_mode=AsyncMock())
        worker = AgentReplyWorker(
            messages=SimpleNamespace(send_text=AsyncMock(return_value="wamid-handoff")),
            cache=cache,
            pipelines=pipelines,
            memory=SimpleNamespace(recall=AsyncMock(return_value="")),
        )
        worker._load = AsyncMock(
            return_value=(
                SimpleNamespace(tenant_id="tenant-a", full_name="Budi", phone_number="62811"),
                {
                    "agent_id": "agent-a",
                    "version": 1,
                    "provider": "test",
                    "api_model": "test",
                    "name": "AI",
                    "system_prompt": "Prompt",
                    "transfer_conditions": "Transfer",
                },
                "Pelanggan: Siap meeting.",
                "Knowledge",
                SimpleNamespace(access_token="token", tenant_slug=slug, phone_number_id="phone-a"),
                "",
            )
        )
        worker._graph = SimpleNamespace(
            ainvoke=AsyncMock(
                return_value={
                    "decision": ReplyDecision(
                        action="transfer",
                        pipeline_stage="qualified",
                        pipeline_reason="Siap meeting.",
                    )
                }
            )
        )
        repo = SimpleNamespace(
            guard_processing_locked=AsyncMock(return_value=current),
            requeue=AsyncMock(),
            transfer=AsyncMock(return_value=True),
            finish=AsyncMock(),
            retry=AsyncMock(),
        )
        chats = SimpleNamespace(
            last_inbound_at=AsyncMock(return_value=datetime.now(timezone.utc)),
            upsert_message=AsyncMock(),
        )
        operations = Mock()
        operations.attach_mock(pipelines.update_stage, "update_stage")
        operations.attach_mock(repo.transfer, "transfer")
        session = SimpleNamespace(commit=AsyncMock())

        @asynccontextmanager
        async def session_scope():
            yield session

        with (
            patch("app.modules.agents.whatsapp_reply.service.session_scope", session_scope),
            patch(
                "app.modules.agents.whatsapp_reply.service.AgentReplyRepository", return_value=repo
            ),
            patch("app.modules.agents.whatsapp_reply.service.WaChatRepository", return_value=chats),
        ):
            await worker._process(ClaimedReply("conversation-a", 3, "inbound-a"))
        return pipelines, repo, operations

    async def test_pipeline_update_runs_before_human_transfer(self) -> None:
        pipelines, repo, operations = await self.run_worker()
        pipelines.update_stage.assert_awaited_once()
        repo.transfer.assert_awaited_once()
        self.assertEqual(pipelines.update_stage.call_args.kwargs["chat_id"], "inbound-a")
        self.assertEqual([call[0] for call in operations.mock_calls], ["update_stage", "transfer"])

    async def test_stale_job_cannot_change_pipeline_or_transfer(self) -> None:
        pipelines, repo, _ = await self.run_worker(current=False)
        pipelines.update_stage.assert_not_awaited()
        repo.transfer.assert_not_awaited()
        repo.requeue.assert_awaited_once()

    async def test_other_tenants_do_not_call_ailene(self) -> None:
        pipelines, repo, _ = await self.run_worker(slug="other")
        pipelines.context.assert_not_awaited()
        pipelines.update_stage.assert_not_awaited()
        repo.transfer.assert_awaited_once()

    async def test_disabled_integration_preserves_existing_action(self) -> None:
        pipelines, repo, _ = await self.run_worker(enabled=False)
        pipelines.context.assert_not_awaited()
        pipelines.update_stage.assert_not_awaited()
        repo.transfer.assert_awaited_once()

    async def test_unlinked_conversation_preserves_existing_action(self) -> None:
        pipelines, repo, _ = await self.run_worker(linked=False)
        pipelines.context.assert_awaited_once()
        pipelines.update_stage.assert_not_awaited()
        repo.transfer.assert_awaited_once()

    async def test_api_failure_retries_before_human_transfer(self) -> None:
        with self.assertLogs("app.modules.agents.whatsapp_reply.service", level="ERROR"):
            pipelines, repo, _ = await self.run_worker(update_error=RuntimeError("API unavailable"))
        pipelines.update_stage.assert_awaited_once()
        repo.transfer.assert_not_awaited()
        repo.finish.assert_not_awaited()
        repo.retry.assert_awaited_once()
        self.assertEqual(repo.retry.call_args.kwargs["max_attempts"], 5)
