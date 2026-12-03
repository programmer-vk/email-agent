from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from agent.db import session_scope, utcnow
from agent.models import GmailToken, OAuthState, User
from agent.security import decrypt
from agent.services import auth, gmail_oauth, users
from agent.services.gmail_oauth import GMAIL_COMPOSE, GMAIL_MODIFY, GMAIL_READONLY, GmailConnectError

ALL_SCOPES = f"{GMAIL_READONLY} {GMAIL_COMPOSE} {GMAIL_MODIFY}"
REAL_FLOW = gmail_oauth._flow


class FakeFlow:
    """Real Flow for building the consent URL; fake token exchange on the callback side."""

    seen_verifiers: list = []
    token = {"scope": ALL_SCOPES}
    refresh_token = "1//fake-refresh"

    def __init__(self, code_verifier):
        self.code_verifier = code_verifier
        self.credentials = SimpleNamespace(refresh_token=FakeFlow.refresh_token)

    def authorization_url(self, **kwargs):
        return REAL_FLOW(self.code_verifier).authorization_url(**kwargs)

    def fetch_token(self, code):
        FakeFlow.seen_verifiers.append(self.code_verifier)
        assert code == "auth-code"
        return dict(FakeFlow.token)

@pytest.fixture
def fake_google(monkeypatch):
    FakeFlow.seen_verifiers = []
    FakeFlow.token = {"scope": ALL_SCOPES}
    FakeFlow.refresh_token = "1//fake-refresh"
    profile = {"email": "me@gmail.com"}
    monkeypatch.setattr(gmail_oauth, "_fetch_profile_email", lambda creds: profile["email"])
    return profile


def _start(user_id):
    with session_scope() as s:
        url = gmail_oauth.start_connect(s, s.get(User, user_id))
    q = parse_qs(urlparse(url).query)
    return url, q


def _finish(state, code="auth-code", error=None, monkeypatch=None):
    if monkeypatch:
        monkeypatch.setattr(gmail_oauth, "_flow", lambda verifier: FakeFlow(verifier))
    with session_scope() as s:  # commit even on failure, like the UI
        try:
            return gmail_oauth.finish_connect(s, state, code, error), None
        except GmailConnectError as exc:
            return None, str(exc)


def test_start_connect_builds_google_url(admin):
    url, q = _start(admin.id)
    assert url.startswith("https://accounts.google.com/o/oauth2/auth")
    assert q["redirect_uri"] == ["http://localhost:8501/"]
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["code_challenge_method"] == ["S256"]
    assert set(q["scope"][0].split()) == set(ALL_SCOPES.split())
    assert "gmail.send" not in url
    with session_scope() as s:
        row = s.query(OAuthState).one()
        assert row.user_id == admin.id and row.state_hash != q["state"][0]


def test_finish_connect_stores_encrypted_token(admin, fake_google, monkeypatch):
    _, q = _start(admin.id)
    result, err = _finish(q["state"][0], monkeypatch=monkeypatch)
    assert err is None and result.gmail_address == "me@gmail.com" and result.user_id == admin.id

    with session_scope() as s:
        verifier = decrypt(s.query(OAuthState).one().encrypted_code_verifier)
        tok = s.query(GmailToken).one()
        assert tok.encrypted_refresh_token != "1//fake-refresh"
        assert decrypt(tok.encrypted_refresh_token) == "1//fake-refresh"
        assert tok.status == "ok"
        assert 6.9 < gmail_oauth.days_left(tok) <= 7
    assert FakeFlow.seen_verifiers == [verifier]  # same PKCE verifier as the start step


def test_state_is_single_use(admin, fake_google, monkeypatch):
    _, q = _start(admin.id)
    _finish(q["state"][0], monkeypatch=monkeypatch)
    _, err = _finish(q["state"][0], monkeypatch=monkeypatch)
    assert "already used" in err


def test_unknown_and_expired_state(admin, fake_google, monkeypatch):
    assert "invalid" in _finish("bogus", monkeypatch=monkeypatch)[1]
    _, q = _start(admin.id)
    with session_scope() as s:
        s.query(OAuthState).one().expires_at = utcnow() - timedelta(seconds=1)
    assert "expired" in _finish(q["state"][0], monkeypatch=monkeypatch)[1]


def test_user_cancelled(admin, fake_google, monkeypatch):
    _, q = _start(admin.id)
    _, err = _finish(q["state"][0], code=None, error="access_denied", monkeypatch=monkeypatch)
    assert "cancelled" in err
    with session_scope() as s:
        assert s.query(GmailToken).count() == 0


def test_missing_permissions_rejected(admin, fake_google, monkeypatch):
    FakeFlow.token = {"scope": GMAIL_READONLY}  # user unticked "compose"
    _, q = _start(admin.id)
    _, err = _finish(q["state"][0], monkeypatch=monkeypatch)
    assert "Create reply drafts" in err


def test_same_gmail_cannot_belong_to_two_users(admin, fake_google, monkeypatch):
    _, q = _start(admin.id)
    _finish(q["state"][0], monkeypatch=monkeypatch)
    with session_scope() as s:
        other = auth.create_user(s, "other@test.dev", "Other", "other-pass-1")
    _, q2 = _start(other.id)
    _, err = _finish(q2["state"][0], monkeypatch=monkeypatch)
    assert "already connected to another account" in err


def test_two_users_two_gmails(admin, fake_google, monkeypatch):
    _, q = _start(admin.id)
    _finish(q["state"][0], monkeypatch=monkeypatch)
    with session_scope() as s:
        other = auth.create_user(s, "other@test.dev", "Other", "other-pass-1")
    fake_google["email"] = "other@gmail.com"
    _, q2 = _start(other.id)
    _finish(q2["state"][0], monkeypatch=monkeypatch)
    with session_scope() as s:
        assert gmail_oauth.get_connection(s, admin.id).gmail_address == "me@gmail.com"
        assert gmail_oauth.get_connection(s, other.id).gmail_address == "other@gmail.com"


def test_reconnect_replaces_token(admin, fake_google, monkeypatch):
    _, q = _start(admin.id)
    _finish(q["state"][0], monkeypatch=monkeypatch)
    FakeFlow.refresh_token = "1//second"
    _, q2 = _start(admin.id)
    _finish(q2["state"][0], monkeypatch=monkeypatch)
    with session_scope() as s:
        assert s.query(GmailToken).count() == 1
        assert decrypt(s.query(GmailToken).one().encrypted_refresh_token) == "1//second"


def test_check_connection_marks_expired(admin, fake_google, monkeypatch):
    from google.auth.exceptions import RefreshError

    _, q = _start(admin.id)
    _finish(q["state"][0], monkeypatch=monkeypatch)

    def boom(creds):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(gmail_oauth, "_fetch_profile_email", boom)
    with session_scope() as s:
        assert gmail_oauth.check_connection(s, gmail_oauth.get_connection(s, admin.id)) is False
    with session_scope() as s:
        assert gmail_oauth.get_connection(s, admin.id).status == "expired"


def test_disconnect_and_deactivate(admin, fake_google, monkeypatch):
    with session_scope() as s:
        bob = auth.create_user(s, "bob@test.dev", "Bob", "bob-pass-12")
        session_token = auth.create_session(s, bob.id)
    fake_google["email"] = "bob@gmail.com"
    _, q = _start(bob.id)
    _finish(q["state"][0], monkeypatch=monkeypatch)

    with session_scope() as s:
        users.set_active(s, s.get(User, bob.id), False, s.get(User, admin.id))
    with session_scope() as s:
        assert gmail_oauth.get_connection(s, bob.id) is None  # Gmail disconnected
        assert auth.resolve_session(s, session_token) is None  # signed out everywhere
        with pytest.raises(users.UserAdminError):
            users.set_active(s, s.get(User, admin.id), False, s.get(User, admin.id))
