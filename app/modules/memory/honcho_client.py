"""Klien REST Honcho v3 untuk menyimpan chat dan membaca ingatan pelanggan."""

from typing import Any

import httpx

MAX_MESSAGES = 100
WRITE_TIMEOUT = 20.0


class HonchoClient:
    def __init__(self, client: httpx.AsyncClient, *, base_url: str, api_key: str) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key

    @property
    def enabled(self) -> bool:
        return bool(self._base_url and self._api_key)

    async def ensure_workspace(
        self, workspace_id: str, *, metadata: dict[str, Any], configuration: dict[str, Any]
    ) -> None:
        await self._post(
            "/v3/workspaces",
            {"id": workspace_id, "metadata": metadata, "configuration": configuration},
        )

    async def ensure_session(
        self,
        workspace_id: str,
        session_id: str,
        *,
        metadata: dict[str, Any],
        peers: dict[str, dict[str, Any]],
    ) -> None:
        await self._post(
            f"/v3/workspaces/{workspace_id}/sessions",
            {"id": session_id, "metadata": metadata, "peers": peers},
        )

    async def add_messages(
        self, workspace_id: str, session_id: str, messages: list[dict[str, Any]]
    ) -> None:
        await self._post(
            f"/v3/workspaces/{workspace_id}/sessions/{session_id}/messages",
            {"messages": messages},
        )

    async def stored_chat_ids(
        self, workspace_id: str, session_id: str, chat_ids: list[str]
    ) -> set[str]:
        """Chat yang ternyata sudah tersimpan; Honcho tidak menolak pesan ganda."""
        page = await self._post(
            f"/v3/workspaces/{workspace_id}/sessions/{session_id}/messages/list",
            {"filters": {"metadata": {"chat_id": {"in": chat_ids}}}},
            params={"size": MAX_MESSAGES},
        )
        return {item["metadata"]["chat_id"] for item in page["items"]}

    async def context(
        self,
        workspace_id: str,
        session_id: str,
        *,
        customer: str,
        query: str,
        tokens: int,
        timeout: float,
    ) -> dict[str, Any] | None:
        """Ringkasan, profil, dan fakta pelanggan; None bila percakapan belum dikenal Honcho."""
        response = await self._client.get(
            f"{self._base_url}/v3/workspaces/{workspace_id}/sessions/{session_id}/context",
            headers=self._headers(),
            params={"peer_target": customer, "search_query": query, "tokens": tokens},
            timeout=timeout,
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    async def _post(
        self, path: str, data: dict[str, Any], *, params: dict[str, Any] | None = None
    ) -> Any:
        response = await self._client.post(
            f"{self._base_url}{path}",
            headers=self._headers(),
            json=data,
            params=params,
            timeout=WRITE_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}
