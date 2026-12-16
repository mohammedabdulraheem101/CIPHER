from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    hindsight_api_url: str = os.getenv("HINDSIGHT_API_URL", "https://api.hindsight.vectorize.io")
    hindsight_api_key: str | None = os.getenv("HINDSIGHT_API_KEY")
    hindsight_bank_id: str = os.getenv("HINDSIGHT_BANK_ID", "cipher-incidents")
    freellmapi_api_key: str | None = os.getenv("FREELLMAPI_API_KEY")
    freellmapi_base_url: str = os.getenv("FREELLMAPI_BASE_URL", "http://127.0.0.1:31415/v1")
    freellmapi_model: str = os.getenv("FREELLMAPI_MODEL", "openai/gpt-oss-120b")
    groq_api_key: str | None = os.getenv("GROQ_API_KEY")
    groq_model: str = (
        os.getenv("GROQ_PRIMARY_MODEL")
        or os.getenv("GROQ_MODEL")
        or "openai/gpt-oss-120b"
    )
    groq_fallback_model: str | None = os.getenv("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b") or None
    app_env: str = os.getenv("APP_ENV", "development")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    data_file: str = os.getenv("CIPHER_DB_FILE") or os.getenv("CIPHER_DATA_FILE", "data/incidents.db")
    cors_origins: str = os.getenv(
        "CIPHER_CORS_ORIGINS",
        "http://localhost:8000,http://127.0.0.1:8000,http://localhost:8001,http://127.0.0.1:8001,http://localhost:3000,http://127.0.0.1:3000",
    )

    @property
    def cors_origins_list(self) -> list[str]:
        origins = [o.strip() for o in (self.cors_origins or "").split(",") if o.strip()]
        return origins or ["http://localhost:8000", "http://127.0.0.1:8000"]

    def hindsight_configured(self) -> bool:
        return bool(self.hindsight_api_url and self.hindsight_api_key)

    def freellmapi_configured(self) -> bool:
        return bool(self.freellmapi_api_key)

    def groq_configured(self) -> bool:
        return bool(self.groq_api_key)


settings = Settings()
