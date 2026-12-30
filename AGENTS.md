# AGENTS.md

Instructions for coding agents (Claude Code, Codex, or others) working in this repo. Read this before making changes.

## What this is

Incredium WhatsApp API is the single Python backend for Incredium, a multitenant WhatsApp brand-deal platform. It does two things: (1) receives Meta WhatsApp Cloud API webhooks — inbound customer messages, echoes of outbound messages sent from the WhatsApp Business App (coexistence), and delivery status updates — records each event raw in `wa_webhook_events` before answering Meta, then persists it per tenant and uploads media attachments to Supabase Storage; and (2) serves read-only aggregate endpoints under `/api/v1/stats` for the 360° brand-deal evaluation dashboard. Tenant routing is by `meta_connections.wa_phone_number_id`: the WhatsApp number an event arrives on decides which connection — and therefore which tenant — owns it.

Postgres via Supabase. Deployed on Railway.

## Stack

Python 3.12+, FastAPI, SQLAlchemy 2 async (`asyncpg`), Pydantic v2 + pydantic-settings, httpx. LangGraph + LangChain run the WhatsApp reply agent; its provider and model come from `llm_provider` and `llm_models`, while API keys stay in environment. `uv` for dependencies, `ruff` for lint and format.

## Running locally

1. Copy `.env.example` to `.env` and fill in `DATABASE_URL`, the `SUPABASE_*` values, `CLIENT_SECRET`, the primary provider key (`OPENAI_API_KEY` or `DEEPSEEK_API_KEY`), and `ANTHROPIC_API_KEY` (the fallback used when the primary runs out of credit).
2. `uv run dev` — reload server on `:$PORT` (or `$APP_PORT` locally). `uv run start` for the non-reload variant; Railway uses the `Procfile`.
3. No automated test suite exists yet. Verify changes with `uv run ruff check .`, `uv run ruff format --check .`, booting the app (`create_app()` must construct), and manual requests against a running server.

## Project structure

`app/modules/<module>/{entity,repository,service,schema,routes}.py` — each module owns its own layers. Cross-cutting helpers live in `app/shared`. `app/server.py` is the single DI/wiring point — every repository, service, and router is constructed there via a `build_*` factory and nowhere else.

| Module | Owns |
|---|---|
| `auth` | Email/password login issuing a 1-year HS256 JWT, session check, logout that deletes the session row in `tokens`, user roles and per-tenant access — see `docs/api/auth.md` |
| `whatsapp` | Meta webhook at `/callback/{app_id}`: signature check against that App's secret, durable event intake in `wa_webhook_events`, then inbound messages, outbound echoes, delivery statuses, media upload to Supabase Storage. Also the JWT-guarded inbox: conversation and chat lists, mark-as-read, and sending text replies through the Graph API |
| `instagram` | Meta webhook at `/webhook/instagram/callback/{app_id}`: signature check, durable intake in `ig_webhook_events`, then inbound messages, echoes, seen, reactions, and media upload. Inbox Instagram belum ada — see `docs/api/instagram.md` |
| `stat` | Read-only aggregate endpoints for the dashboard — volume, response time, heatmap, lead funnel, unanswered, brand deals |
| `tenant` | Tenant creation and updates with per-user access, lookup by id, live connection health, and an authorized endpoint to subscribe a connection's app to its WABA — see `docs/api/tenant.md` |
| `meta` | Meta App credentials (`meta_apps`) and per-tenant WABA connections (`meta_connections`); resolves a webhook's `phone_number_id` to its tenant and access token; `graph_client.py` reads phone number status and manages WABA webhook subscriptions |
| `health` | Liveness and database reachability |
| `agents` | Agent and knowledge CRUD, active-agent selection, and durable LangGraph reply worker |
| `memory` | Customer memory in Honcho: `memory_sync_chats` ledger, the worker that sends chats of tenants with `is_honcho_enabled`, and the recall used by the reply agent — see `docs/agents/memory.md` |
| `llm` | Provider and model catalog, including the `/api/v1/llm` endpoints |
| `shared` | Response envelope, `ApiError`, Bearer auth, pagination, shared httpx client, Meta signature verification, bcrypt/JWT primitives, Supabase Storage client |
| `core`, `db` | Settings and the lazy async engine/session factory |

## Conventions — follow these exactly, they're load-bearing

- **Wiring lives only in `app/server.py`.** Modules expose `register_<module>_routes(router, build_service)`; the factory that constructs the service is passed in. Never instantiate a repository or service inside a route handler.
- **All non-webhook endpoints use `POST`**, including auth and health. The Meta webhook is the only exception: its verification callback must accept `GET`, and its event callback accepts `POST`.
- **Response envelope:** always `success(code, message, data)` / `error(code, message)` from `app.shared.response`. Never return a bare dict or `JSONResponse` from a client-facing endpoint. The webhook routes are the one exception — Meta dictates their response shape (empty `200`, plain-text challenge on verification).
- **Errors:** raise `ApiError(code, message)` from the service layer; `api_error_handler` renders it in the same envelope. Request validation failures are normalized to `400` with `invalid request: <field>` by `validation_error_handler` — don't let the default 422 through.
- **Stats endpoints are `POST` with a JSON body**, authenticated with a static `Bearer $CLIENT_SECRET`. No path params, no query params.
- **Every list endpoint paginates through `app.shared.pagination`** (`normalize`, `offset`, `meta`) — never reimplement the clamping math. Response body is `{"list": [...], "metapaging": {"total_data", "total_page", "current_page", "page_size"}}`. Default page `1`, size `20`, capped at `100`.
- **Stat queries are raw SQL via `text()`, read-only, and always scoped by `tenant_id`.** Aggregation belongs in Postgres, not in Python — the repository returns rows, the service only assembles derived numbers and formats dates.
- **Date ranges are inclusive and timezone-aware.** `end_date` maps to the start of the following day in the requested IANA zone. Endpoints returning a per-day or per-stage series must zero-fill empty buckets so charts don't break.
- **The webhook records before it answers.** Verify the signature, write the raw payload to `wa_webhook_events`, commit, *then* return `200` — Meta's at-least-once guarantee is spent the moment you answer, so nothing may be held only in memory past that point. Processing runs after the response and reads from the row, never from the request. Persistence commits per message so one bad message can't drop the rest of the batch.
- **Processing must be safe to repeat.** A killed process leaves its row `processing`; the sweeper reclaims it once `claimed_at` goes stale and runs it again, and Meta can redeliver the same payload as a second row. Both are harmless only because `wa_chats.wam_id` is `UNIQUE` and both write paths upsert. Never add a write to the webhook path that would double up when replayed.
- **Status chat memakai Supabase Realtime Broadcast.** Trigger `incredium_private.broadcast_wa_chat_change()` pada `wa_chats` mengirim event `chat_changed` ke kanal privat per tenant setelah INSERT/UPDATE. Payload hanya ID, operasi, status, dan waktu; isi chat tidak disiarkan. Trigger tetap membiarkan penyimpanan berhasil bila Realtime gagal. Pertahankan definisi trigger di `docs/db/incredium-ddl.sql` dan jangan membuka `wa_chats` langsung ke browser.
- **Answer Meta `200` for anything you cannot act on.** An unparseable body or an unknown `object` is logged and accepted; prolonged non-2xx gets the subscription disabled on Meta's side, which is a far worse failure than one dropped junk payload. Signature and unknown-App rejections stay as `401`/`403`.
- **Enums are created by the DDL in `docs/db/`, not by SQLAlchemy.** Every `ENUM(...)` in an entity is declared `create_type=False`. `updated_at` is kept current by the `update_updated_at()` trigger on every table that has the column, so edits made outside the app (Supabase dashboard, raw SQL) bump it too; a new table with `updated_at` needs its own trigger in both the live DB and the DDL.
- **Comments:** one line, no multi-line comment blocks. If it needs more than one line, it needs a shorter explanation instead. Comments and docs are Indonesian; identifiers, enum values, column names, and API fields are English.
- **Formatting:** `ruff` with line length 100, double quotes, and `E`/`F`/`I` lint rules. Run `uv run ruff format .` before committing.
- **Module API docs:** every module with client-facing endpoints has a `docs/api/<module>.md` — one intro paragraph, then per endpoint: one-sentence description, `**Method:**`/`**Authorization:**` lines, request and response as JSON code blocks (request also gets a Field/Type/Required table; response doesn't), and an errors table. Pretty-print every JSON example with two-space indentation and one field per line; never compress an example into one line. Keep examples complete and consistent with the actual schema, response envelope, and error messages. No base_url explanation, no curl examples.

## Database

**The schema is never generated from this code.** SQLAlchemy emits no DDL, so a schema change has to land in **two** places or things drift:

1. The live Supabase project, via the `apply_migration` MCP tool.
2. `docs/db/incredium-ddl.sql` — the only SQL file in `docs/db/`, a hand-maintained reference DDL in the same format as `ordina-ddl.sql`. It is documentation, not a migration runner; apply changes to the live project through the migration tool without keeping separate SQL migration files in this repo.

The SQLAlchemy entities are a read-write mirror of that DDL, which is why their enums use `create_type=False`. Note that `id` defaults depend on a `nanoid()` function existing in the database.

Instagram DM memakai tabel terpisah dari WhatsApp: `ig_connections`, `ig_conversations`, `ig_chats`, `ig_webhook_events`, `ig_leads`, dan `ig_agent_reply_jobs`. Routing koneksi memakai `ig_connections.ig_user_id`; percakapan unik per `(ig_connection_id, igsid)`; pesan unik per `ig_chats.mid`. Stage pipeline tetap `wa_lead_stages`. Perubahan `ig_chats` disiarkan ke kanal privat `ig:tenant:<tenant_id>:chats`. Webhook-nya `GET`/`POST /api/v1/webhook/instagram/callback/{app_id}`; inbox dan connect Instagram belum ada.

Two Postgres details that have already cost time: enums cannot drop labels, so changing one means renaming the old type, creating the new one, migrating the column with a `USING` clause, and dropping the old type. And in SQLAlchemy `text()`, cast with `CAST(:param AS enum_type)`, never `:param::enum_type` — the `::` form is parsed as a bind parameter and fails at runtime.

## Agents

The WhatsApp reply agent lives in `app/modules/agents/whatsapp_reply/` and is documented in `docs/agents/README.md`. `app/modules/agents/llm.py` is the shared provider factory; the catalog lives in `app/modules/llm/`, and credentials stay in environment. Read the agent rules before adding another one. LLM latency belongs in its own sweeper, never in the request that answers Meta.

## Known gaps

- **RLS is disabled on the older application tables.** The new agent tables have RLS enabled and client grants revoked, but the older tables still need a deliberate policy pass. Don't enable RLS on them without checking this app's database role and required access.
- **App INFO logs arrive tagged `error` on Railway.** Python logging writes to stderr by default and the platform classifies stderr as error severity, so successful agent runs look like failures in the log stream. Cosmetic, but it buries real errors.
- No automated tests. No CI config in this repo.
