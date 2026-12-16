import json
import unittest
from functools import partial
from unittest.mock import patch

import httpx
from langchain_deepseek import ChatDeepSeek
from langchain_openai import ChatOpenAI

from app.core.config import settings
from app.modules.agents.llm import Tier, build_agent_llm, build_llm
from app.modules.agents.whatsapp_reply.graph import ReplyDecision, build_reply_graph


def completion(model: str, *, truncated: bool = False) -> dict:
    return {
        "id": "completion-test",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [
            {
                "index": 0,
                "finish_reason": "length" if truncated else "stop",
                "message": {
                    "role": "assistant",
                    "reasoning_content": "Penalaran internal sintetis.",
                    "content": '{"action":'
                    if truncated
                    else json.dumps({"action": "reply", "message": "Halo, ada yang bisa dibantu?"}),
                },
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 40, "total_tokens": 50},
    }


class ReasoningTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_models_send_thinking_and_parse_only_final_json(self) -> None:
        for model in ("deepseek-flash", "deepseek-v4-pro"):
            with self.subTest(model=model):
                requests = []

                def handle(request: httpx.Request) -> httpx.Response:
                    requests.append(json.loads(request.content))
                    return httpx.Response(200, json=completion(model))

                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
                    with (
                        patch.object(settings, "deepseek_api_key", "test-key"),
                        patch(
                            "langchain_deepseek.ChatDeepSeek",
                            new=partial(ChatDeepSeek, http_async_client=http),
                        ),
                    ):
                        llm = build_agent_llm(
                            provider_name="deepseek",
                            model_name=model,
                            max_tokens=1024,
                            structured_output=ReplyDecision,
                        )
                        result = await llm.ainvoke("Kembalikan JSON balasan sapaan.")

                payload = requests[0]
                self.assertEqual(payload["model"], model)
                self.assertEqual(payload["thinking"], {"type": "enabled"})
                self.assertEqual(payload["reasoning_effort"], "high")
                self.assertGreaterEqual(payload["max_tokens"], 8192)
                self.assertEqual(payload["response_format"], {"type": "json_object"})
                self.assertNotIn("tools", payload)
                self.assertEqual(
                    result, ReplyDecision(action="reply", message="Halo, ada yang bisa dibantu?")
                )

    async def test_tier_factory_also_uses_reasoning(self) -> None:
        requests = []

        def handle(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            requests.append(payload)
            return httpx.Response(200, json=completion(payload["model"]))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            with (
                patch("app.modules.agents.llm.constants.LLM_PROVIDER", "deepseek"),
                patch.object(settings, "deepseek_api_key", "test-key"),
                patch(
                    "langchain_deepseek.ChatDeepSeek",
                    new=partial(ChatDeepSeek, http_async_client=http),
                ),
            ):
                for tier in (Tier.FAST, Tier.FULL):
                    await build_llm(tier=tier, max_tokens=1024).ainvoke("Halo")

        self.assertEqual([r["model"] for r in requests], ["deepseek-flash", "deepseek-v4-pro"])
        for payload in requests:
            self.assertEqual(payload["thinking"], {"type": "enabled"})
            self.assertEqual(payload["reasoning_effort"], "high")
            self.assertGreaterEqual(payload["max_tokens"], 8192)

    async def test_truncated_reasoning_response_cannot_become_reply(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=completion("deepseek-v4-pro", truncated=True))
            )
        ) as http:
            with (
                patch.object(settings, "deepseek_api_key", "test-key"),
                patch(
                    "langchain_deepseek.ChatDeepSeek",
                    new=partial(ChatDeepSeek, http_async_client=http),
                ),
                self.assertLogs("app.modules.agents.whatsapp_reply.graph", level="ERROR"),
            ):
                state = await build_reply_graph().ainvoke(
                    {
                        "provider": "deepseek",
                        "api_model": "deepseek-v4-pro",
                        "name": "Asisten",
                        "system_prompt": "Bantu pelanggan.",
                        "transfer_conditions": "Permintaan staf.",
                        "knowledge": "Konsultasi awal.",
                        "transcript": "Pelanggan: halo",
                    }
                )
        self.assertTrue(state.get("error"))
        self.assertNotIn("decision", state)

    async def test_openai_keeps_its_original_token_budget(self) -> None:
        requests = []

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            return httpx.Response(200, json=completion("gpt-4.1-mini"))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            with (
                patch.object(settings, "openai_api_key", "test-key"),
                patch(
                    "langchain_openai.ChatOpenAI",
                    new=partial(ChatOpenAI, http_async_client=http),
                ),
            ):
                llm = build_agent_llm(
                    provider_name="openai", model_name="gpt-4.1-mini", max_tokens=1024
                )
                await llm.ainvoke("Halo")

        self.assertEqual(requests[0]["max_completion_tokens"], 1024)
        self.assertNotIn("thinking", requests[0])
        self.assertNotIn("reasoning_effort", requests[0])
