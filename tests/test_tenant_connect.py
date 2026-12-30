import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from sqlalchemy.dialects import postgresql

from app.modules.meta.graph_client import MetaGraphError
from app.modules.meta.repository import MetaConnectionRepository
from app.modules.tenant.schema import TenantConnectionConnectRequest
from app.modules.tenant.service import TenantService
from app.shared.response import ApiError

REQUEST = TenantConnectionConnectRequest(
    tenant_id="tenant-a", code="code", waba_id="waba", phone_number_id="phone"
)


class ConnectConnectionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = SimpleNamespace(commit=AsyncMock())
        self.connections = SimpleNamespace(
            tenant_id_by_phone_number_id=AsyncMock(return_value=None),
            upsert=AsyncMock(return_value=SimpleNamespace(display_number="+62 812")),
        )
        self.graph = SimpleNamespace(
            exchange_code=AsyncMock(return_value=("meta-token", None)),
            token_app_id=AsyncMock(return_value="app"),
            phone_number=AsyncMock(
                return_value={"display_phone_number": "+62 812", "status": "CONNECTED"}
            ),
            subscribe_app_to_waba=AsyncMock(),
            subscribed_app_ids=AsyncMock(return_value={"app"}),
        )
        user = {"role": "Super Admin", "tenants": [{"id": "tenant-a"}]}
        meta_app = SimpleNamespace(id="app-row", app_id="app")
        self.service = TenantService(
            self.session,
            auth=SimpleNamespace(authenticate=AsyncMock(return_value=user)),
            tenants=SimpleNamespace(find_by_id=AsyncMock(return_value=SimpleNamespace())),
            apps=SimpleNamespace(find_by_app_id=AsyncMock(return_value=meta_app)),
            connections=self.connections,
            graph=self.graph,
        )
        creds = patch.object(
            self.service, "_resolve_signup_credentials", AsyncMock(return_value=("app", "secret"))
        )
        creds.start()
        self.addCleanup(creds.stop)

    async def _assert_rejected(self, code: int, message: str) -> None:
        with self.assertRaises(ApiError) as caught:
            await self.service.connect_connection(REQUEST, "token")
        self.assertEqual(caught.exception.code, code)
        self.assertIn(message, caught.exception.message)

    async def test_saves_connection_before_subscribing(self) -> None:
        self.graph.subscribe_app_to_waba.side_effect = lambda **_: (
            self.session.commit.assert_awaited_once()
        )

        data = await self.service.connect_connection(REQUEST, "token")

        self.assertTrue(data["persisted"])
        self.assertTrue(data["webhook_subscribed"])
        self.assertNotIn("meta-token", str(data))
        self.graph.subscribe_app_to_waba.assert_awaited_once()
        self.connections.upsert.assert_awaited_once_with(
            tenant_id="tenant-a",
            meta_app_id="app-row",
            waba_id="waba",
            phone_number_id="phone",
            display_number="+62 812",
            access_token="meta-token",
            token_expires_at=None,
        )

    async def test_stores_token_expiry(self) -> None:
        self.graph.exchange_code.return_value = ("meta-token", 3600)

        await self.service.connect_connection(REQUEST, "token")

        expires_at = self.connections.upsert.await_args.kwargs["token_expires_at"]
        remaining = expires_at - datetime.now(timezone.utc)
        self.assertLess(abs(remaining - timedelta(hours=1)), timedelta(minutes=1))

    async def test_number_of_another_tenant_is_rejected_before_using_code(self) -> None:
        self.connections.tenant_id_by_phone_number_id.return_value = "tenant-b"

        await self._assert_rejected(409, "another tenant")

        self.graph.exchange_code.assert_not_awaited()
        self.connections.upsert.assert_not_awaited()

    async def test_number_claimed_during_connect_is_rejected(self) -> None:
        self.connections.upsert.return_value = None

        await self._assert_rejected(409, "another tenant")

        self.session.commit.assert_not_awaited()
        self.graph.subscribe_app_to_waba.assert_not_awaited()

    async def test_unreadable_number_is_not_saved(self) -> None:
        self.graph.phone_number.side_effect = MetaGraphError("(100) unsupported")

        await self._assert_rejected(502, "verification failed")

        self.connections.upsert.assert_not_awaited()

    async def test_failed_subscription_keeps_saved_connection(self) -> None:
        self.graph.subscribe_app_to_waba.side_effect = MetaGraphError("(200) denied")

        await self._assert_rejected(502, "subscription failed")

        self.session.commit.assert_awaited_once()


class ConnectionUpsertTest(unittest.IsolatedAsyncioTestCase):
    async def test_conflict_only_updates_same_tenant(self) -> None:
        result = SimpleNamespace(scalar_one_or_none=Mock(return_value=None))
        session = SimpleNamespace(execute=AsyncMock(return_value=result))

        await MetaConnectionRepository(session).upsert(
            tenant_id="tenant-a",
            meta_app_id="app-row",
            waba_id="waba",
            phone_number_id="phone",
            display_number=None,
            access_token="meta-token",
            token_expires_at=None,
        )

        sql = str(session.execute.await_args.args[0].compile(dialect=postgresql.dialect()))
        conflict = sql.split("ON CONFLICT (wa_phone_number_id) DO UPDATE SET ")[1]
        assignments, guard = conflict.split(" WHERE ")
        self.assertNotIn("tenant_id =", assignments)
        self.assertIn("meta_connections.tenant_id =", guard)
