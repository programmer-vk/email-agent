"""Connect / check / disconnect a user's Gmail with the admin's shared Google OAuth client."""

import os
import secrets
from dataclasses import dataclass
from datetime import timedelta

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.config import get_settings
from agent.db import utcnow
from agent.models import GmailToken, OAuthState, User
from agent.security import decrypt, encrypt, hash_token, new_token
from agent.services import audit

# Google may report granted scopes differently from the request; don't fail on that.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
GMAIL_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SCOPES = [GMAIL_READONLY, GMAIL_COMPOSE, GMAIL_MODIFY]
SCOPE_LABELS = {
    GMAIL_READONLY: "Read your emails",
    GMAIL_COMPOSE: "Create reply drafts",
    GMAIL_MODIFY: "Add labels",
}
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"
STATE_TTL = timedelta(minutes=15)


class GmailConnectError(Exception):
    """Message is safe to show in the UI."""


@dataclass
class ConnectResult:
    user_id: int
    gmail_address: str


def _client_config() -> dict:
    cfg = get_settings()
    if not (cfg.google_client_id and cfg.google_client_secret):
        raise GmailConnectError("Google OAuth is not configured on the server. Contact your admin.")
    return {
        "web": {
            "client_id": cfg.google_client_id,
            "client_secret": cfg.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URI,
            "redirect_uris": [cfg.oauth_redirect_uri],
        }
    }


def _flow(code_verifier: str):
    from google_auth_oauthlib.flow import Flow

    return Flow.from_client_config(
        _client_config(),
        scopes=SCOPES,
        redirect_uri=get_settings().oauth_redirect_uri,
        code_verifier=code_verifier,
        autogenerate_code_verifier=False,
    )


# ---------- connect ----------

def start_connect(s: Session, user: User) -> str:
    """Create a one-time state and return the Google consent URL."""
    state = new_token()
    code_verifier = secrets.token_urlsafe(64)  # PKCE, 86 chars
    url, _ = _flow(code_verifier).authorization_url(
        access_type="offline",
        prompt="consent",  # always return a refresh token
        include_granted_scopes="true",
        state=state,
    )
    s.add(
        OAuthState(
            state_hash=hash_token(state),
            user_id=user.id,
            encrypted_code_verifier=encrypt(code_verifier),
            expires_at=utcnow() + STATE_TTL,
        )
    )
    return url


def _consume_state(s: Session, state: str) -> OAuthState:
    row = s.scalar(select(OAuthState).where(OAuthState.state_hash == hash_token(state or "")))
    if row is None or row.used_at is not None:
        raise GmailConnectError("This Google sign-in link is invalid or was already used. Start again from My Settings.")
    row.used_at = utcnow()
    if row.expires_at <= utcnow():
        raise GmailConnectError("The Google sign-in took too long and expired. Start again from My Settings.")
    return row


def _fetch_profile_email(credentials) -> str:
    from googleapiclient.discovery import build

    gmail = build("gmail", "v1", credentials=credentials, cache_discovery=False)
    return gmail.users().getProfile(userId="me").execute()["emailAddress"].lower()


def _granted_scopes(token: dict) -> set[str]:
    scope = token.get("scope") or []
    return set(scope.split() if isinstance(scope, str) else scope)


def finish_connect(s: Session, state: str, code: str | None, error: str | None = None) -> ConnectResult:
    """Handle Google's redirect back to the app (?state=...&code=... or ?error=...)."""
    row = _consume_state(s, state)
    if error:
        if error == "access_denied":
            raise GmailConnectError("Google sign-in was cancelled, or this Gmail isn't an approved test user. Ask your admin.")
        raise GmailConnectError(f"Google returned an error: {error}")
    if not code:
        raise GmailConnectError("Google did not return an authorization code. Please try again.")

    flow = _flow(decrypt(row.encrypted_code_verifier))
    try:
        token = flow.fetch_token(code=code)
    except Exception as exc:
        raise GmailConnectError(f"Could not complete Google sign-in ({type(exc).__name__}). Please try again.") from exc

    missing = [SCOPE_LABELS[sc] for sc in (GMAIL_READONLY, GMAIL_COMPOSE) if sc not in _granted_scopes(token)]
    if missing:
        raise GmailConnectError(
            "Some permissions were not granted: " + ", ".join(missing)
            + ". Reconnect and tick all the boxes on Google's screen."
        )

    creds = flow.credentials
    if not creds.refresh_token:
        raise GmailConnectError("Google did not return a long-lived token. Please reconnect.")

    address = _fetch_profile_email(creds)
    other = s.scalar(
        select(GmailToken).where(GmailToken.gmail_address == address, GmailToken.user_id != row.user_id)
    )
    if other:
        _revoke_quietly(creds.refresh_token)
        raise GmailConnectError(f"{address} is already connected to another account.")

    existing = s.scalar(select(GmailToken).where(GmailToken.user_id == row.user_id))
    if existing is None:
        existing = GmailToken(user_id=row.user_id)
        s.add(existing)
    existing.gmail_address = address
    existing.encrypted_refresh_token = encrypt(creds.refresh_token)
    existing.scopes = " ".join(sorted(_granted_scopes(token)))
    existing.connected_at = utcnow()
    existing.status = "ok"
    existing.last_checked_at = utcnow()
    existing.last_error = None
    from agent.models import SyncState

    sync_state = s.get(SyncState, row.user_id)
    if sync_state is not None:  # new connection → the worker starts a fresh Gmail push watch
        sync_state.watch_expires_at, sync_state.watch_error = None, None
    audit.log(s, "gmail_connected", actor_id=row.user_id, target=address)
    return ConnectResult(user_id=row.user_id, gmail_address=address)


# ---------- status / check / disconnect ----------

def get_connection(s: Session, user_id: int) -> GmailToken | None:
    return s.scalar(select(GmailToken).where(GmailToken.user_id == user_id))


def days_left(token: GmailToken) -> float:
    expires = token.connected_at + timedelta(days=get_settings().gmail_token_ttl_days)
    return (expires - utcnow()).total_seconds() / 86400


def credentials_for(token: GmailToken):
    from google.oauth2.credentials import Credentials

    cfg = get_settings()
    return Credentials(
        token=None,
        refresh_token=decrypt(token.encrypted_refresh_token),
        token_uri=TOKEN_URI,
        client_id=cfg.google_client_id,
        client_secret=cfg.google_client_secret,
        scopes=token.scopes.split(),
    )


def check_connection(s: Session, token: GmailToken) -> bool:
    """Refresh the token and read the profile. Marks the connection expired on invalid_grant."""
    from google.auth.exceptions import RefreshError

    token.last_checked_at = utcnow()
    try:
        _fetch_profile_email(credentials_for(token))
    except RefreshError as exc:
        mark_expired(s, token, str(exc))
        return False
    except Exception as exc:
        token.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        return False
    token.status = "ok"
    token.last_error = None
    return True


EXPIRED_MESSAGE = "Google access expired or was revoked. Reconnect Gmail."


def mark_expired(s: Session, token: GmailToken, details: str = "") -> None:
    """Called whenever Google rejects the refresh token (invalid_grant)."""
    token.status = "expired"
    token.last_error = EXPIRED_MESSAGE
    token.last_checked_at = utcnow()
    audit.log(s, "gmail_expired", actor_id=token.user_id, target=token.gmail_address, details=details[:300])


def _revoke_quietly(refresh_token: str) -> None:
    try:
        requests.post(REVOKE_URI, params={"token": refresh_token}, timeout=15)
    except requests.RequestException:
        pass


def disconnect(s: Session, user_id: int, actor_id: int | None = None) -> None:
    token = get_connection(s, user_id)
    if token is None:
        return
    try:
        _revoke_quietly(decrypt(token.encrypted_refresh_token))
    except RuntimeError:
        pass  # can't decrypt; still delete our copy
    audit.log(s, "gmail_disconnected", actor_id=actor_id or user_id, target=token.gmail_address)
    s.delete(token)
