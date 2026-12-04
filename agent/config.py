"""Application settings, loaded from environment / .env."""

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    value = os.getenv(name)
    value = value.strip() if value else ""
    return value or default


@dataclass(frozen=True)
class Settings:
    app_name: str
    base_url: str
    database_url: str
    encryption_key: str

    google_client_id: str
    google_client_secret: str

    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str

    invite_ttl_days: int
    session_ttl_days: int
    gmail_token_ttl_days: int

    @property
    def oauth_redirect_uri(self) -> str:
        return self.base_url.rstrip("/") + "/"


@lru_cache
def get_settings() -> Settings:
    default_db = f"sqlite:///{(ROOT / 'data' / 'email_agent.db').as_posix()}"
    smtp_user = _get("SMTP_USER")
    return Settings(
        app_name=_get("APP_NAME", "InboxPilot AI"),
        base_url=_get("APP_BASE_URL", "http://localhost:8501"),
        database_url=_get("DATABASE_URL", default_db),
        encryption_key=_get("APP_ENCRYPTION_KEY"),
        google_client_id=_get("GOOGLE_CLIENT_ID"),
        google_client_secret=_get("GOOGLE_CLIENT_SECRET"),
        smtp_host=_get("SMTP_HOST"),
        smtp_port=int(_get("SMTP_PORT", "587")),
        smtp_user=smtp_user,
        smtp_password=_get("SMTP_PASSWORD"),
        smtp_from=_get("SMTP_FROM", smtp_user),
        invite_ttl_days=int(_get("INVITE_TTL_DAYS", "7")),
        session_ttl_days=int(_get("SESSION_TTL_DAYS", "7")),
        # Google "Testing" apps: Gmail refresh tokens expire after 7 days
        gmail_token_ttl_days=int(_get("GMAIL_TOKEN_TTL_DAYS", "7")),
    )
