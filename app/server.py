"""Satu-satunya tempat wiring: semua repository/service/routes dirakit di sini."""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import APIRouter, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.requests import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import constants
from app.core.config import settings
from app.db.session import dispose_engine, init_engine
from app.modules.agents.repository import AgentRepository
from app.modules.agents.routes import register_agent_routes
from app.modules.agents.service import AgentService
from app.modules.agents.whatsapp_reply.pipeline_client import AilenePipelineClient
from app.modules.agents.whatsapp_reply.repository import AgentReplyRepository
from app.modules.agents.whatsapp_reply.service import AgentReplyWorker
from app.modules.auth.repository import AuthRepository
from app.modules.auth.routes import register_auth_routes
from app.modules.auth.service import AuthService
from app.modules.health.routes import register_health_routes
from app.modules.instagram.drain import IgWebhookEventDrainer
from app.modules.instagram.graph_client import IgGraphClient
from app.modules.instagram.repository import (
    IgChatRepository,
    IgConnectionRepository,
    IgConversationRepository,
    IgReplyJobRepository,
    IgWebhookEventRepository,
)
from app.modules.instagram.routes import register_instagram_routes
from app.modules.instagram.service import InstagramWebhookService
from app.modules.lead.repository import LeadRepository
from app.modules.lead.routes import register_lead_routes
from app.modules.lead.service import LeadService
from app.modules.llm.repository import LlmRepository
from app.modules.llm.routes import register_llm_routes
from app.modules.llm.service import LlmService
from app.modules.memory.honcho_client import HonchoClient
from app.modules.memory.service import CustomerMemory, MemorySyncWorker
from app.modules.meta.graph_client import MetaGraphClient
from app.modules.meta.repository import MetaAppRepository, MetaConnectionRepository
from app.modules.patient.repository import PatientRepository
from app.modules.patient.routes import register_patient_routes
from app.modules.patient.service import PatientService
from app.modules.stat.repository import StatRepository
from app.modules.stat.routes import register_stat_routes
from app.modules.stat.service import StatService
from app.modules.tenant.repository import TenantRepository
from app.modules.tenant.routes import register_tenant_routes
from app.modules.tenant.service import TenantService
from app.modules.whatsapp.drain import WebhookEventDrainer
from app.modules.whatsapp.meta_client import MetaMediaClient, MetaMessageClient
from app.modules.whatsapp.repository import (
    WaChatRepository,
    WaConversationRepository,
    WaWebhookEventRepository,
)
from app.modules.whatsapp.routes import register_whatsapp_routes
from app.modules.whatsapp.service import WhatsAppInboxService, WhatsAppWebhookService
from app.shared.agent_cache import AgentCache
from app.shared.http import close_http_client, http_client
from app.shared.response import ApiError, api_error_handler, error
from app.shared.storage import SupabaseStorage

logger = logging.getLogger(__name__)
pdf_semaphore = asyncio.Semaphore(1)


def build_auth_service(session: AsyncSession) -> AuthService:
    return AuthService(session, repo=AuthRepository(session))


def build_agent_service(session: AsyncSession) -> AgentService:
    return AgentService(
        session,
        auth=build_auth_service(session),
        repo=AgentRepository(session),
        models=LlmRepository(session),
        cache=AgentCache(http_client()),
    )


def build_llm_service(session: AsyncSession) -> LlmService:
    return LlmService(session, auth=build_auth_service(session), repo=LlmRepository(session))


def build_whatsapp_service(session: AsyncSession) -> WhatsAppWebhookService:
    client = http_client()
    return WhatsAppWebhookService(
        session,
        connections=MetaConnectionRepository(session),
        conversations=WaConversationRepository(session),
        chats=WaChatRepository(session),
        media=MetaMediaClient(client, settings.graph_api_version),
        storage=SupabaseStorage(
            client,
            base_url=settings.supabase_url,
            service_role_key=settings.supabase_service_role_key,
            bucket=constants.SUPABASE_BUCKET,
        ),
        replies=AgentReplyRepository(session),
        cache=AgentCache(client),
        pdf_semaphore=pdf_semaphore,
    )


def build_webhook_events(session: AsyncSession) -> WaWebhookEventRepository:
    return WaWebhookEventRepository(session)


def build_instagram_webhook_service(session: AsyncSession) -> InstagramWebhookService:
    client = http_client()
    return InstagramWebhookService(
        session,
        connections=IgConnectionRepository(session),
        conversations=IgConversationRepository(session),
        chats=IgChatRepository(session),
        replies=IgReplyJobRepository(session),
        graph=IgGraphClient(client, settings.graph_api_version),
        storage=SupabaseStorage(
            client,
            base_url=settings.supabase_url,
            service_role_key=settings.supabase_service_role_key,
            bucket=constants.SUPABASE_BUCKET,
        ),
        pdf_semaphore=pdf_semaphore,
    )


def build_instagram_webhook_events(session: AsyncSession) -> IgWebhookEventRepository:
    return IgWebhookEventRepository(session)


def build_whatsapp_inbox_service(session: AsyncSession) -> WhatsAppInboxService:
    return WhatsAppInboxService(
        session,
        auth=build_auth_service(session),
        tenants=TenantRepository(session),
        connections=MetaConnectionRepository(session),
        conversations=WaConversationRepository(session),
        chats=WaChatRepository(session),
        messages=MetaMessageClient(http_client(), settings.graph_api_version),
        cache=AgentCache(http_client()),
    )


# Hidup selama proses; pekerjaannya sendiri ada di Postgres, bukan di memori.
webhook_drainer = WebhookEventDrainer(
    build_service=build_whatsapp_service, build_events=build_webhook_events
)
ig_webhook_drainer = IgWebhookEventDrainer(
    build_service=build_instagram_webhook_service, build_events=build_instagram_webhook_events
)


def build_tenant_service(session: AsyncSession) -> TenantService:
    return TenantService(
        session,
        auth=build_auth_service(session),
        tenants=TenantRepository(session),
        apps=MetaAppRepository(session),
        connections=MetaConnectionRepository(session),
        graph=MetaGraphClient(http_client(), settings.graph_api_version),
    )


def build_stat_service(session: AsyncSession) -> StatService:
    return StatService(stats=StatRepository(session), tenants=TenantRepository(session))


def build_patient_service(session: AsyncSession) -> PatientService:
    return PatientService(
        session, auth=build_auth_service(session), patients=PatientRepository(session)
    )


def build_lead_service(session: AsyncSession) -> LeadService:
    return LeadService(
        session,
        auth=build_auth_service(session),
        leads=LeadRepository(session),
        cache=AgentCache(http_client()),
    )


async def validation_error_handler(request: Request, exc: RequestValidationError):
    """Samakan bentuk error validasi dengan envelope, bukan 422 bawaan FastAPI."""
    field = ".".join(str(p) for p in exc.errors()[0]["loc"][1:]) or "request body"
    return error(400, f"invalid request: {field}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Gagal cepat di startup daripada baru ketahuan waktu event pertama dari Meta masuk.
    init_engine()

    # Menyelesaikan event yang tertinggal karena proses sebelumnya mati sebelum selesai.
    sweeper = asyncio.create_task(webhook_drainer.run_forever())
    ig_sweeper = asyncio.create_task(ig_webhook_drainer.run_forever())
    honcho = HonchoClient(
        http_client(), base_url=settings.honcho_base_url, api_key=settings.honcho_api_key
    )
    agent_worker = AgentReplyWorker(
        messages=MetaMessageClient(http_client(), settings.graph_api_version),
        cache=AgentCache(http_client()),
        pipelines=AilenePipelineClient(
            http_client(),
            base_url=settings.ailene_api_base_url,
            client_secret=settings.ailene_api_client_secret,
        ),
        memory=CustomerMemory(honcho),
    )
    agent_sweeper = asyncio.create_task(agent_worker.run_forever())
    memory_sweeper = asyncio.create_task(MemorySyncWorker(honcho).run_forever())

    yield

    sweeper.cancel()
    ig_sweeper.cancel()
    agent_sweeper.cancel()
    memory_sweeper.cancel()
    with suppress(asyncio.CancelledError):
        await sweeper
    with suppress(asyncio.CancelledError):
        await ig_sweeper
    with suppress(asyncio.CancelledError):
        await agent_sweeper
    with suppress(asyncio.CancelledError):
        await memory_sweeper
    await close_http_client()
    await dispose_engine()


def create_app() -> FastAPI:
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)

    register_health_routes(app.router, build_webhook_events)

    api = APIRouter(prefix="/api/v1")
    register_auth_routes(api, build_auth_service)
    register_whatsapp_routes(
        api, build_webhook_events, webhook_drainer, build_whatsapp_inbox_service
    )
    register_instagram_routes(api, build_instagram_webhook_events, ig_webhook_drainer)
    register_stat_routes(api, build_stat_service)
    register_tenant_routes(api, build_tenant_service)
    register_patient_routes(api, build_patient_service)
    register_lead_routes(api, build_lead_service)
    register_agent_routes(api, build_agent_service)
    register_llm_routes(api, build_llm_service)
    app.include_router(api)

    return app
