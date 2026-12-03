"""Test setup: temp SQLite DB, throwaway keys, and no real email / Google / LangSmith calls."""

import os
import sys
from pathlib import Path

# Must be set before agent modules are imported (decorators are applied at import time).
os.environ["LANGSMITH_TRACING"] = "false"

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import db  # noqa: E402
from agent.config import get_settings  # noqa: E402
from agent.models import ROLE_ADMIN  # noqa: E402
from agent.services import auth  # noqa: E402


class FakeSMTP:
    sent: list = []
    fail_with: Exception | None = None

    def __init__(self, *args, **kwargs):
        pass

    def starttls(self):
        pass

    def login(self, user, password):
        if FakeSMTP.fail_with:
            raise FakeSMTP.fail_with

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:8501")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "admin@test.dev")
    monkeypatch.setenv("SMTP_PASSWORD", "pw")
    monkeypatch.setenv("SMTP_FROM", "admin@test.dev")
    # Real credentials from .env must never reach tests: no network calls to real services.
    for name in ("TELEGRAM_BOT_TOKEN", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "CALLMEBOT_API_KEY",
                 "OPENAI_API_KEY", "TYPESAFE_API_KEY", "LANGSMITH_API_KEY",
                 "GMAIL_PUBSUB_TOPIC", "GMAIL_PUBSUB_SUBSCRIPTION", "GOOGLE_APPLICATION_CREDENTIALS", "DEMO_ENABLED"):
        monkeypatch.setenv(name, "")

    # Never touch a real mail server.
    FakeSMTP.sent = []
    FakeSMTP.fail_with = None
    monkeypatch.setattr("agent.services.mailer.smtplib.SMTP", FakeSMTP)
    monkeypatch.setattr("agent.services.mailer.smtplib.SMTP_SSL", FakeSMTP)
    # Never call Google's revoke endpoint.
    monkeypatch.setattr("agent.services.gmail_oauth._revoke_quietly", lambda token: None)

    get_settings.cache_clear()
    db.configure()
    db.init_db()
    yield
    get_settings.cache_clear()


@pytest.fixture
def smtp():
    return FakeSMTP


@pytest.fixture
def admin():
    with db.session_scope() as s:
        return auth.create_user(s, "admin@test.dev", "Admin", "admin-pass-1", role=ROLE_ADMIN)
