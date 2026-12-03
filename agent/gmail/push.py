"""Gmail push notifications through Google Cloud Pub/Sub (pull subscription).

Gmail `users.watch()` publishes {"emailAddress", "historyId"} to a Pub/Sub topic whenever a
mailbox changes. The worker pulls the subscription every tick, marks those users as
"push_pending", and syncs them right away. No public endpoint is needed.

Config (.env):
    GMAIL_PUBSUB_TOPIC=projects/<project>/topics/gmail-push
    GMAIL_PUBSUB_SUBSCRIPTION=projects/<project>/subscriptions/gmail-push-sub
Credentials for Pub/Sub: Application Default Credentials. On a GCE VM this is the VM's
service account automatically; locally set GOOGLE_APPLICATION_CREDENTIALS=<key.json>.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import func, select

from agent.db import session_scope, utcnow
from agent.gmail.client import GmailAuthError, build_service, execute
from agent.models import GmailToken, SyncState, User

log = logging.getLogger("gmail.push")

PUBSUB_URL = "https://pubsub.googleapis.com/v1"
PUBSUB_SCOPE = "https://www.googleapis.com/auth/pubsub"
RENEW_BEFORE = timedelta(days=1)  # watches last 7 days; renew daily
WATCH_RETRY = timedelta(minutes=30)  # after a failed watch() call
MAX_MESSAGES = 100

_session = None


def topic() -> str:
    return os.getenv("GMAIL_PUBSUB_TOPIC", "").strip()


def subscription() -> str:
    return os.getenv("GMAIL_PUBSUB_SUBSCRIPTION", "").strip()


def enabled() -> bool:
    return bool(topic() and subscription())


def _pubsub_session():
    """AuthorizedSession for the Pub/Sub REST API (cached)."""
    global _session
    if _session is None:
        import google.auth
        from google.auth.transport.requests import AuthorizedSession

        creds, _ = google.auth.default(scopes=[PUBSUB_SCOPE])
        _session = AuthorizedSession(creds)
    return _session


# ---------- watch ----------

def _state(s, user_id: int) -> SyncState:
    state = s.get(SyncState, user_id)
    if state is None:
        state = SyncState(user_id=user_id)
        s.add(state)
    return state


def watch_due(user_id: int, now: datetime | None = None) -> bool:
    now = now or utcnow()
    with session_scope() as s:
        state = s.get(SyncState, user_id)
        if state is None or state.watch_expires_at is None:
            return True
        if state.watch_error:
            return now >= state.watch_expires_at  # failed earlier; watch_expires_at holds the retry time
        return state.watch_expires_at - now <= RENEW_BEFORE


def ensure_watch(user_id: int, service_factory: Callable = build_service, now: datetime | None = None) -> bool:
    """Start or renew the Gmail watch for this user if needed. Returns True if watch() was called."""
    if not enabled() or not watch_due(user_id, now):
        return False
    now = now or utcnow()
    with session_scope() as s:
        token = s.scalar(select(GmailToken).where(GmailToken.user_id == user_id))
        if token is None or token.status != "ok":
            return False
        service = service_factory(token)
    try:
        resp = execute(service.users().watch(userId="me", body={
            "topicName": topic(), "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}))
        expires = datetime.fromtimestamp(int(resp["expiration"]) / 1000, tz=timezone.utc).replace(tzinfo=None)
        with session_scope() as s:
            state = _state(s, user_id)
            state.watch_expires_at, state.watch_error = expires, None
        log.info("user %s: Gmail watch active until %s", user_id, expires)
    except Exception as exc:
        if isinstance(exc, GmailAuthError):
            raise
        with session_scope() as s:
            state = _state(s, user_id)
            state.watch_expires_at = now + WATCH_RETRY
            state.watch_error = str(exc)[:500]
        log.warning("user %s: Gmail watch failed: %s", user_id, exc)
    return True


def stop_watch(user_id: int, service) -> None:
    """Best effort, e.g. on disconnect."""
    try:
        service.users().stop(userId="me").execute()
    except Exception:
        pass
    with session_scope() as s:
        state = s.get(SyncState, user_id)
        if state:
            state.watch_expires_at = None


def watch_active(user_id: int, now: datetime | None = None) -> bool:
    now = now or utcnow()
    with session_scope() as s:
        state = s.get(SyncState, user_id)
        return bool(enabled() and state and state.watch_expires_at and not state.watch_error
                    and state.watch_expires_at > now)


# ---------- pull ----------

def decode(message: dict) -> dict | None:
    try:
        return json.loads(base64.b64decode(message["message"]["data"]))
    except Exception:
        return None


def mark_pending(addresses: list[str], now: datetime | None = None) -> set[int]:
    """Gmail addresses from push messages → user ids flagged for an immediate sync."""
    now = now or utcnow()
    wanted = {a.strip().lower() for a in addresses if a}
    if not wanted:
        return set()
    with session_scope() as s:
        tokens = s.scalars(select(GmailToken).join(User, User.id == GmailToken.user_id).where(
            func.lower(GmailToken.gmail_address).in_(wanted), User.is_active.is_(True)))
        users = set()
        for t in tokens:
            state = _state(s, t.user_id)
            state.push_pending, state.push_at = True, now
            users.add(t.user_id)
    return users


def pull(session=None) -> set[int]:
    """Pull pending Gmail notifications, ack them, and flag their users. Returns user ids."""
    if not enabled():
        return set()
    session = session or _pubsub_session()
    resp = session.post(f"{PUBSUB_URL}/{subscription()}:pull",
                        json={"maxMessages": MAX_MESSAGES, "returnImmediately": True}, timeout=20)
    resp.raise_for_status()
    received = resp.json().get("receivedMessages") or []
    if not received:
        return set()
    addresses = [(decode(m) or {}).get("emailAddress", "") for m in received]
    users = mark_pending(addresses)
    ack = session.post(f"{PUBSUB_URL}/{subscription()}:acknowledge",
                       json={"ackIds": [m["ackId"] for m in received]}, timeout=20)
    ack.raise_for_status()
    log.info("push: %d message(s) → users %s", len(received), sorted(users))
    return users


def take_pending(user_id: int) -> bool:
    """True (and clears the flag) if a push arrived for this user since the last sync."""
    with session_scope() as s:
        state = s.get(SyncState, user_id)
        if state is None or not state.push_pending:
            return False
        state.push_pending = False
        return True


def status_rows() -> list[dict]:
    """For the admin page."""
    with session_scope() as s:
        rows = s.execute(select(GmailToken.gmail_address, SyncState).join(
            SyncState, SyncState.user_id == GmailToken.user_id, isouter=True)).all()
        return [{"gmail": addr,
                 "watch_until": f"{st.watch_expires_at:%d %b %H:%M}" if st and st.watch_expires_at else "",
                 "last_push": f"{st.push_at:%d %b %H:%M:%S}" if st and st.push_at else "",
                 "last_sync": f"{st.last_sync_at:%d %b %H:%M:%S}" if st and st.last_sync_at else "",
                 "error": (st.watch_error or "") if st else ""} for addr, st in rows]
