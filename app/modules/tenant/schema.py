from typing import Literal

from pydantic import BaseModel, HttpUrl


class TenantDetailRequest(BaseModel):
    id: str


class TenantCreateRequest(BaseModel):
    name: str
    image_url: HttpUrl | None = None
    legal_name: str | None = None


class TenantUpdateRequest(BaseModel):
    id: str
    name: str | None = None
    image_url: HttpUrl | None = None
    legal_name: str | None = None
    is_honcho_enabled: bool | None = None
    new_chat_mode: Literal["ai", "human"] | None = None


class TenantConnectionSubscribeRequest(BaseModel):
    tenant_id: str
    connection_id: str


class TenantConnectionSignupConfigRequest(BaseModel):
    tenant_id: str


class TenantConnectionConnectRequest(BaseModel):
    tenant_id: str
    code: str
    waba_id: str
    phone_number_id: str
