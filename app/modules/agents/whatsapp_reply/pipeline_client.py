"""Klien API pipeline Ailene; identitas percakapan selalu berasal dari job."""

from datetime import datetime

import httpx
from pydantic import BaseModel, ConfigDict


class PipelineStage(BaseModel):
    code: str
    name: str
    funnel_step: str | None = None


class PipelineContext(BaseModel):
    model_config = ConfigDict(extra="ignore")

    pipeline_id: int
    stage_code: str
    updated_at: datetime
    linked_at: datetime
    allowed_stages: list[PipelineStage]


class AilenePipelineClient:
    def __init__(self, client: httpx.AsyncClient, *, base_url: str, client_secret: str) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._secret = client_secret

    @property
    def enabled(self) -> bool:
        return bool(self._base_url and self._secret)

    async def context(self, conv_id: str) -> PipelineContext | None:
        response = await self._post("pipeline", {"conv_id": conv_id})
        response.raise_for_status()
        data = response.json()["data"]
        return PipelineContext.model_validate(data) if data is not None else None

    async def update_stage(
        self,
        *,
        conv_id: str,
        chat_id: str,
        context: PipelineContext,
        stage: str,
        reason: str,
    ) -> bool:
        if stage not in {item.code for item in context.allowed_stages} or not reason.strip():
            return False
        response = await self._post(
            "update-stage",
            {
                "conv_id": conv_id,
                "chat_id": chat_id,
                "pipeline_id": context.pipeline_id,
                "expected_stage": context.stage_code,
                "expected_updated_at": context.updated_at.isoformat(),
                "expected_linked_at": context.linked_at.isoformat(),
                "stage": stage,
                "reason": reason.strip()[:1000],
            },
        )
        if response.status_code == 409:
            return False
        response.raise_for_status()
        return True

    async def _post(self, path: str, data: dict) -> httpx.Response:
        return await self._client.post(
            f"{self._base_url}/api/v2/whatsapp/automation/{path}",
            headers={"Authorization": f"Bearer {self._secret}"},
            json=data,
            timeout=10,
            follow_redirects=False,
        )
