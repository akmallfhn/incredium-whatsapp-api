from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "Incredium WhatsApp API"
    debug: bool = False

    # Railway (dan PaaS lain) inject PORT saat runtime; APP_PORT fallback lokal.
    port: int = Field(default=8000, validation_alias=AliasChoices("PORT", "APP_PORT"))

    # Postgres multitenant Incredium di Supabase.
    database_url: str = ""
    db_pool_size: int = 10
    db_max_overflow: int = 0

    # Meta WhatsApp Cloud API: app secret & verify token per App ada di tabel meta_apps.
    graph_api_version: str = "v25.0"
    meta_app_id: str = ""
    meta_app_secret: str = ""
    meta_config_id: str = ""

    # Bearer token yang wajib dikirim dashboard ke stats dan login.
    client_secret: str = ""

    # Kunci tanda tangan JWT sesi login. Ganti nilainya = semua sesi berjalan mati.
    jwt_secret: str = ""

    # Agent automation (LangGraph). Provider & modelnya konstanta di app/core/constants.py.
    openai_api_key: str = ""
    deepseek_api_key: str = ""

    # API Go Ailene untuk perubahan stage pipeline yang terhubung ke conversation.
    ailene_api_base_url: str = ""
    ailene_api_client_secret: str = ""

    # Mode uji Ailene hanya menentukan mode awal conversation baru menjadi human.
    ailene_ai_test_mode: bool = True

    # Ingatan pelanggan di Honcho; dinyalakan per tenant lewat tenants.is_honcho_enabled.
    honcho_base_url: str = "https://api.honcho.dev"
    honcho_api_key: str = ""

    # Cache konfigurasi agent; tanpa kredensial, pembacaan langsung ke Postgres.
    upstash_redis_rest_url: str = ""
    upstash_redis_rest_token: str = ""

    # Supabase Storage untuk attachment WhatsApp; bucket sama dengan yang dibaca UI dashboard.
    supabase_url: str = ""
    supabase_service_role_key: str = ""

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


settings = Settings()
