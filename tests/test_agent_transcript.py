import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.modules.agents.whatsapp_reply.graph import ReplyDecision, build_reply_graph
from app.modules.agents.whatsapp_reply.repository import ClaimedReply
from app.modules.agents.whatsapp_reply.service import (
    AgentReplyWorker,
    _format_transcript,
    _reply_bodies,
    _transfer_bodies,
)


class TranscriptAndLoggingTest(unittest.IsolatedAsyncioTestCase):
    def test_format_transcript_includes_wib_timestamps(self) -> None:
        chats = [
            SimpleNamespace(
                direction="inbound",
                message="hlo",
                type="text",
                created_at=datetime(2026, 12, 18, 9, 1, 25, tzinfo=timezone.utc),
            ),
            SimpleNamespace(
                direction="outbound",
                message="Halo juga",
                type="text",
                created_at=datetime(2026, 12, 16, 4, 36, 4, tzinfo=timezone.utc),
            ),
            SimpleNamespace(direction="inbound", message="", type="audio"),
        ]

        transcript = _format_transcript(chats)

        self.assertEqual(
            transcript,
            "Pelanggan: [audio]\n"
            "[2026-12-16 11:36 WIB] Tim: Halo juga\n"
            "[2026-12-18 16:01 WIB] Pelanggan: hlo",
        )

    def test_reply_bodies_prefers_two_bubbles_and_falls_back_to_message(self) -> None:
        split = ReplyDecision(
            action="reply",
            message="Halo, Pak/Bu.\n\nKapan waktu yang nyaman?",
            messages=["Halo, Pak/Bu.", "Kapan waktu yang nyaman?", "Abaikan ini"],
        )
        self.assertEqual(_reply_bodies(split), ["Halo, Pak/Bu.", "Kapan waktu yang nyaman?"])
        fallback = ReplyDecision(action="reply", message="Halo!")
        self.assertEqual(_reply_bodies(fallback), ["Halo!"])
        silent = ReplyDecision(action="transfer", reason="Jadwal lengkap.")
        self.assertEqual(
            _transfer_bodies(silent, SimpleNamespace(full_name="Akmal Luthfiansyah")),
            ["Baik, Akmal. Saya alihkan ke staf lain untuk membantu lebih lanjut."],
        )
        self.assertEqual(
            _transfer_bodies(silent, SimpleNamespace(full_name="")),
            ["Baik. Saya alihkan ke staf lain untuk membantu lebih lanjut."],
        )

    async def test_graph_includes_current_time_and_recency_instruction(self) -> None:
        decision = ReplyDecision(action="reply", message="Halo!", reason="Sapaan baru.")
        llm = SimpleNamespace(ainvoke=AsyncMock(return_value=decision))

        with patch("app.modules.agents.whatsapp_reply.graph.build_agent_llm", return_value=llm):
            state = await build_reply_graph().ainvoke(
                {
                    "provider": "test",
                    "api_model": "test",
                    "name": "Ailene",
                    "system_prompt": "Bantu pelanggan.",
                    "transfer_conditions": "Keluhan.",
                    "knowledge": "Info Ailene.",
                    "transcript": "[2026-12-18 16:01 WIB] Pelanggan: hlo",
                    "customer_name": "Budi Santoso",
                    "company_name": "PT Contoh",
                    "pipeline": None,
                }
            )

        self.assertEqual(state["decision"], decision)
        messages = llm.ainvoke.call_args.args[0]
        self.assertIn(
            "Evaluasi kondisi alihkan ke staf berdasarkan pesan terbaru", messages[0].content
        )
        self.assertIn("Waktu sekarang:", messages[1].content)
        self.assertIn("Nama profil WhatsApp: Budi Santoso", messages[1].content)
        self.assertIn("Nama perusahaan: PT Contoh", messages[1].content)

    async def test_worker_logs_decision_action_and_reason(self) -> None:
        pipelines = SimpleNamespace(enabled=False)
        cache = SimpleNamespace(delete_agent=AsyncMock(), delete_mode=AsyncMock())
        worker = AgentReplyWorker(
            messages=SimpleNamespace(),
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
                "[2026-12-18 16:01 WIB] Pelanggan: minta manusia",
                "Knowledge",
                SimpleNamespace(
                    access_token="token",
                    tenant_slug="ailene",
                    phone_number_id="phone-a",
                ),
                "PT Contoh",
            )
        )
        worker._graph = SimpleNamespace(
            ainvoke=AsyncMock(
                return_value={
                    "decision": ReplyDecision(
                        action="transfer",
                        reason="Pelanggan meminta berbicara dengan staf.",
                    )
                }
            )
        )
        repo = SimpleNamespace(
            guard_processing_locked=AsyncMock(return_value=True),
            transfer=AsyncMock(return_value=True),
            finish=AsyncMock(),
            requeue=AsyncMock(),
        )
        worker._messages = SimpleNamespace(send_text=AsyncMock(return_value="wamid-handoff"))
        chats = SimpleNamespace(
            last_inbound_at=AsyncMock(return_value=datetime.now(timezone.utc)),
            upsert_message=AsyncMock(),
        )

        @asynccontextmanager
        async def session_scope():
            yield SimpleNamespace(commit=AsyncMock())

        with (
            patch("app.modules.agents.whatsapp_reply.service.session_scope", session_scope),
            patch(
                "app.modules.agents.whatsapp_reply.service.AgentReplyRepository", return_value=repo
            ),
            patch("app.modules.agents.whatsapp_reply.service.WaChatRepository", return_value=chats),
            self.assertLogs("app.modules.agents.whatsapp_reply.service", level="INFO") as logs,
        ):
            await worker._process(ClaimedReply("conv-a", 1, "chat-a"))

        self.assertTrue(
            any(
                "conv_id=conv-a" in line
                and "action=transfer" in line
                and "Pelanggan meminta berbicara dengan staf." in line
                for line in logs.output
            )
        )

    async def test_worker_sends_two_reply_bubbles(self) -> None:
        sender = SimpleNamespace(send_text=AsyncMock(side_effect=["wamid-1", "wamid-2"]))
        worker = AgentReplyWorker(
            messages=sender,
            cache=SimpleNamespace(delete_agent=AsyncMock(), delete_mode=AsyncMock()),
            pipelines=SimpleNamespace(enabled=False),
            memory=SimpleNamespace(recall=AsyncMock(return_value="")),
        )
        worker._load = AsyncMock(
            return_value=(
                SimpleNamespace(tenant_id="tenant-a", phone_number="62811", full_name="Budi"),
                {
                    "agent_id": "agent-a",
                    "version": 1,
                    "provider": "test",
                    "api_model": "test",
                    "name": "AI",
                    "system_prompt": "Prompt",
                    "transfer_conditions": "Transfer",
                },
                "Pelanggan: Ada training marketing?",
                "Knowledge",
                SimpleNamespace(
                    access_token="token",
                    tenant_slug="ailene",
                    phone_number_id="phone-a",
                ),
                "",
            )
        )
        worker._graph = SimpleNamespace(
            ainvoke=AsyncMock(
                return_value={
                    "decision": ReplyDecision(
                        action="reply",
                        message="Ada.\n\nKapan waktu yang nyaman?",
                        messages=["Ada.", "Kapan waktu yang nyaman?"],
                    )
                }
            )
        )
        repo = SimpleNamespace(
            start_sending=AsyncMock(return_value=True),
            guard_send_locked=AsyncMock(return_value=True),
            finish=AsyncMock(),
            requeue=AsyncMock(),
            retry=AsyncMock(),
        )
        chats = SimpleNamespace(
            last_inbound_at=AsyncMock(return_value=datetime.now(timezone.utc)),
            upsert_message=AsyncMock(),
        )

        @asynccontextmanager
        async def session_scope():
            yield SimpleNamespace(commit=AsyncMock())

        with (
            patch("app.modules.agents.whatsapp_reply.service.session_scope", session_scope),
            patch(
                "app.modules.agents.whatsapp_reply.service.AgentReplyRepository", return_value=repo
            ),
            patch("app.modules.agents.whatsapp_reply.service.WaChatRepository", return_value=chats),
        ):
            await worker._process(ClaimedReply("conv-a", 1, "chat-a"))

        self.assertEqual(
            [call.kwargs["body"] for call in sender.send_text.await_args_list],
            ["Ada.", "Kapan waktu yang nyaman?"],
        )
        self.assertEqual(chats.upsert_message.await_count, 2)
        repo.finish.assert_awaited()

    async def test_worker_sends_schedule_summary_before_transfer(self) -> None:
        sender = SimpleNamespace(send_text=AsyncMock(side_effect=["wamid-1", "wamid-2"]))
        cache = SimpleNamespace(delete_agent=AsyncMock(), delete_mode=AsyncMock())
        worker = AgentReplyWorker(
            messages=sender,
            cache=cache,
            pipelines=SimpleNamespace(enabled=False),
            memory=SimpleNamespace(recall=AsyncMock(return_value="")),
        )
        worker._load = AsyncMock(
            return_value=(
                SimpleNamespace(tenant_id="tenant-a", phone_number="62811", full_name="Budi"),
                {
                    "agent_id": "agent-a",
                    "version": 1,
                    "provider": "test",
                    "api_model": "test",
                    "name": "AI",
                    "system_prompt": "Prompt",
                    "transfer_conditions": "Transfer",
                },
                "Pelanggan: Senin 5 Januari jam 10 ya",
                "Knowledge",
                SimpleNamespace(
                    access_token="token",
                    tenant_slug="ailene",
                    phone_number_id="phone-a",
                ),
                "PT Contoh",
            )
        )
        summary = (
            "Pertemuan Meeting [Ailene x Pak Budi]\n"
            "Hari, Tanggal: Senin, 5 Januari 2026\n"
            "Waktu: 10.00 WIB\n"
            "Platform: Google Meet\n"
            "Pembahasan: training marketing"
        )
        worker._graph = SimpleNamespace(
            ainvoke=AsyncMock(
                return_value={
                    "decision": ReplyDecision(
                        action="transfer",
                        message=summary,
                        messages=[summary, "Baik, Pak Budi. Sampai ketemu di jadwal itu."],
                        reason="Jadwal perlu konfirmasi staf.",
                    )
                }
            )
        )
        repo = SimpleNamespace(
            guard_processing_locked=AsyncMock(return_value=True),
            transfer=AsyncMock(return_value=True),
            finish=AsyncMock(),
            requeue=AsyncMock(),
            retry=AsyncMock(),
        )
        chats = SimpleNamespace(
            last_inbound_at=AsyncMock(return_value=datetime.now(timezone.utc)),
            upsert_message=AsyncMock(),
        )

        @asynccontextmanager
        async def session_scope():
            yield SimpleNamespace(commit=AsyncMock())

        with (
            patch("app.modules.agents.whatsapp_reply.service.session_scope", session_scope),
            patch(
                "app.modules.agents.whatsapp_reply.service.AgentReplyRepository", return_value=repo
            ),
            patch("app.modules.agents.whatsapp_reply.service.WaChatRepository", return_value=chats),
        ):
            await worker._process(ClaimedReply("conv-a", 1, "chat-a"))

        self.assertEqual(sender.send_text.await_count, 2)
        repo.transfer.assert_awaited_once()
        cache.delete_mode.assert_awaited_once_with("conv-a")
