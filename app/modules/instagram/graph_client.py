"""Client Graph Instagram: profil pelanggan dan unduh media dari URL webhook."""

from typing import Any

import httpx

from app.shared.http import MEDIA_TIMEOUT


class IgGraphClient:
    def __init__(self, client: httpx.AsyncClient, api_version: str) -> None:
        self._client = client
        self._api_version = api_version

    async def fetch_profile(self, *, access_token: str, igsid: str) -> dict[str, str]:
        """Nama dan username pelanggan; gagal cukup berarti webhook tetap menyimpan IGSID."""
        if not access_token or not igsid:
            return {}

        params = {"fields": "name,username", "access_token": access_token}
        for host in ("graph.facebook.com", "graph.instagram.com"):
            try:
                response = await self._client.get(
                    f"https://{host}/{self._api_version}/{igsid}",
                    params=params,
                    timeout=MEDIA_TIMEOUT,
                )
                if response.status_code >= 400:
                    continue
                payload = response.json()
            except Exception:
                continue
            if not isinstance(payload, dict) or payload.get("error"):
                continue
            name = str(payload.get("name") or "").strip()
            username = str(payload.get("username") or "").strip()
            if name or username:
                return {"name": name, "username": username}
        return {}

    async def fetch_media(self, *, url: str, access_token: str) -> tuple[bytes, str]:
        """Unduh URL CDN Instagram; sebagian URL menolak tanpa Bearer token."""
        headers = {"Authorization": f"Bearer {access_token}"} if access_token else {}
        response = await self._client.get(url, headers=headers, timeout=MEDIA_TIMEOUT)
        if response.status_code in {401, 403} and access_token:
            response = await self._client.get(url, timeout=MEDIA_TIMEOUT)
        response.raise_for_status()
        content = response.content
        if not content:
            raise RuntimeError(f"empty media download for {url}")
        mime_type = response.headers.get("content-type") or "application/octet-stream"
        return content, mime_type.split(";")[0].strip()


def attachment_url(attachment: dict[str, Any] | None) -> str:
    if not attachment:
        return ""
    payload = attachment.get("payload")
    if isinstance(payload, dict):
        return str(payload.get("url") or "").strip()
    return str(attachment.get("url") or "").strip()
