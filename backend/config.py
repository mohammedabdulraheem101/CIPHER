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
    groq_api_key: str | None = os.getenv("GROQ_API_KEY")
    groq_model: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    app_env: str = os.getenv("APP_ENV", "development")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")
    data_file: str = os.getenv("CIPHER_DATA_FILE", "data/incidents.json")

    def hindsight_configured(self) -> bool:
        return bool(self.hindsight_api_url and self.hindsight_api_key)

    def groq_configured(self) -> bool:
        return bool(self.groq_api_key)


settings = Settings()
