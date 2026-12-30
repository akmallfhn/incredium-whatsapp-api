from typing import Any

from pydantic import BaseModel, Field


class IgWebhookChange(BaseModel):
    field: str = ""
    value: dict[str, Any] = Field(default_factory=dict)


class IgWebhookEntry(BaseModel):
    id: str = ""
    time: int | None = None
    messaging: list[dict[str, Any]] = Field(default_factory=list)
    standby: list[dict[str, Any]] = Field(default_factory=list)
    changes: list[IgWebhookChange] = Field(default_factory=list)


class IgWebhookBody(BaseModel):
    object: str
    entry: list[IgWebhookEntry] = Field(default_factory=list)
