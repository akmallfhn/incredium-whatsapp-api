import json
import logging
from collections.abc import Callable

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse

from app.db.session import session_scope
from app.modules.instagram.drain import IgWebhookEventDrainer
from app.modules.instagram.repository import IgWebhookEventRepository
from app.modules.whatsapp.routes import resolve_app_credentials
from app.shared.security import verify_meta_signature, verify_meta_token

logger = logging.getLogger(__name__)

EventsFactory = Callable[..., IgWebhookEventRepository]

IG_OBJECT = "instagram"


def register_instagram_routes(
    rg: APIRouter,
    build_events: EventsFactory,
    drainer: IgWebhookEventDrainer,
) -> None:
    router = APIRouter(prefix="/webhook/instagram", tags=["webhook:instagram-meta"])

    @router.get("/callback/{app_id}")
    async def verify_webhook(
        app_id: str,
        hub_mode: str = Query(default="", alias="hub.mode"),
        hub_verify_token: str = Query(default="", alias="hub.verify_token"),
        hub_challenge: str = Query(default="", alias="hub.challenge"),
    ) -> PlainTextResponse:
        creds = await resolve_app_credentials(app_id)
        if (
            hub_mode == "subscribe"
            and creds is not None
            and creds.verify_token
            and verify_meta_token(hub_verify_token, creds.verify_token)
        ):
            return PlainTextResponse(hub_challenge)

        logger.warning(f"ig-meta webhook: verifikasi ditolak untuk app_id={app_id}")
        raise HTTPException(status_code=403, detail="Forbidden")

    @router.post("/callback/{app_id}")
    async def receive_callback(
        app_id: str, request: Request, background_tasks: BackgroundTasks
    ) -> Response:
        raw_body = await request.body()

        creds = await resolve_app_credentials(app_id)
        if creds is None:
            logger.warning(f"ig-meta webhook: app_id={app_id} tidak ada di meta_apps aktif")
            raise HTTPException(status_code=403, detail="Forbidden")

        if creds.app_secret:
            signature = request.headers.get("x-hub-signature-256", "")
            if not verify_meta_signature(raw_body, signature, creds.app_secret):
                logger.warning(f"ig-meta webhook: signature tidak cocok untuk app_id={app_id}")
                raise HTTPException(status_code=401, detail="Invalid signature")

        try:
            payload = json.loads(raw_body)
        except ValueError:
            logger.warning(f"ig-meta webhook: body bukan JSON dari app_id={app_id}")
            return Response(status_code=200)

        if not isinstance(payload, dict) or payload.get("object") != IG_OBJECT:
            return Response(status_code=200)

        # Catat dulu, balas 200 sesudahnya: sejak baris ini commit, event tidak bisa hilang lagi.
        async with session_scope() as session:
            event_id = await build_events(session).record(app_id=app_id, payload=payload)
            await session.commit()

        background_tasks.add_task(drainer.drain_one, event_id)
        return Response(status_code=200)

    rg.include_router(router)
