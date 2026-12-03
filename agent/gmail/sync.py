"""Per-user Gmail sync (read-only).

First run:  list INBOX threads from the last N days, fetch each, index metadata.
Later runs: Gmail history API from the stored historyId, re-fetch only changed threads.
            If the historyId is too old (HTTP 404), fall back to a full sync.
"""

import json
import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from agent.db import session_scope, utcnow
from agent.gmail.client import GmailAuthError, build_service, execute, make_fetcher
from agent.gmail.normalize import ThreadState, build_thread_state
from agent.gmail.parse import message_meta, real_messages
from agent.models import GmailMessage, GmailThread, GmailToken, SyncState, User
from agent.services import gmail_oauth
from agent.tracing import traceable

SYNC_DAYS = int(os.getenv("GMAIL_SYNC_DAYS", "3"))
MAX_THREADS = int(os.getenv("GMAIL_SYNC_MAX_THREADS", "200"))
LEASE = timedelta(minutes=10)

ServiceFactory = Callable[[GmailToken], Any]


# ---------- tracing helpers (LangSmith) ----------

def _trace_inputs(inputs: dict) -> dict:
    """Drop API clients / mutable accumulators; keep ids."""
    return {k: v for k, v in inputs.items() if k not in ("service", "service_factory", "result")}


def _trace_result(result: Any) -> dict:
    if isinstance(result, SyncResult):
        from dataclasses import asdict

        return asdict(result)
    if isinstance(result, ThreadState):
        return result.to_state()
    return {"output": result}


class SyncBusy(Exception):
    """Another sync for this user is already running."""


@dataclass
class SyncResult:
    user_id: int
    mode: str = ""  # full | incremental
    fetched: int = 0
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    not_inbox: int = 0
    changed_thread_ids: list[str] = field(default_factory=list)
    new_history_id: str | None = None

    def summary(self) -> str:
        return (
            f"{self.mode} sync: {self.fetched} fetched, {self.new} new, {self.updated} updated, "
            f"{self.removed} removed"
        )


# ---------- indexing ----------

def upsert_thread(s: Session, user_id: int, user_address: str, thread: dict) -> str:
    """Index one thread. Returns new | updated | unchanged | not_inbox | removed."""
    thread_id = thread["id"]
    row = s.scalar(select(GmailThread).where(GmailThread.user_id == user_id, GmailThread.thread_id == thread_id))
    messages = real_messages(thread)
    if not messages:
        if row:
            s.delete(row)
            return "removed"
        return "not_inbox"

    metas = [message_meta(m, user_address) for m in messages]
    labels = sorted({label for m in metas for label in m.label_ids})
    in_inbox = "INBOX" in {label for m in metas for label in m.label_ids}
    latest = metas[-1]

    if row is None:
        if not in_inbox:
            return "not_inbox"  # never indexed, not in inbox: ignore (e.g. user's own sent mail)
        row = GmailThread(user_id=user_id, thread_id=thread_id, first_seen_at=utcnow())
        s.add(row)
        outcome = "new"
    elif (row.last_message_id, row.label_ids, row.in_inbox) == (latest.message_id, " ".join(labels), in_inbox):
        return "unchanged"
    else:
        outcome = "updated"

    row.subject = metas[0].subject or latest.subject
    row.snippet = latest.snippet
    row.last_message_id = latest.message_id
    row.last_message_at = latest.sent_at
    row.last_sender_email = latest.from_email
    row.last_sender_name = latest.from_name
    row.message_count = len(metas)
    row.has_attachments = any(a for m in metas for a in m.attachments if not a.inline)
    row.label_ids = " ".join(labels)
    row.in_inbox = in_inbox
    row.latest_from_user = latest.is_from_user
    row.history_id = thread.get("historyId")
    row.updated_at = utcnow()
    s.flush()

    # Replace the message index for this thread.
    s.execute(delete(GmailMessage).where(GmailMessage.thread_pk == row.id))
    for m in metas:
        s.add(
            GmailMessage(
                user_id=user_id,
                thread_pk=row.id,
                message_id=m.message_id,
                from_email=m.from_email,
                from_name=m.from_name,
                to_addrs=" ".join(m.to),
                cc_addrs=" ".join(m.cc),
                subject=m.subject,
                snippet=m.snippet,
                sent_at=m.sent_at,
                label_ids=" ".join(m.label_ids),
                is_from_user=m.is_from_user,
                attachments_json=json.dumps([a.to_dict() for a in m.attachments]),
            )
        )
    s.expire(row, ["messages"])
    return outcome


def _remove_thread(user_id: int, thread_id: str) -> bool:
    with session_scope() as s:
        row = s.scalar(select(GmailThread).where(GmailThread.user_id == user_id, GmailThread.thread_id == thread_id))
        if row:
            s.delete(row)
            return True
    return False


# ---------- lease (one sync per user at a time) ----------

def _acquire_lease(user_id: int) -> bool:
    now = utcnow()
    with session_scope() as s:
        if s.get(SyncState, user_id) is None:
            s.add(SyncState(user_id=user_id))
            s.flush()
        res = s.execute(
            update(SyncState)
            .where(SyncState.user_id == user_id)
            .where(or_(SyncState.lease_until.is_(None), SyncState.lease_until < now))
            .values(lease_until=now + LEASE)
        )
        return res.rowcount == 1


def _release_lease(user_id: int) -> None:
    with session_scope() as s:
        s.execute(update(SyncState).where(SyncState.user_id == user_id).values(lease_until=None))


# ---------- sync ----------

def _load_user(user_id: int, service_factory: ServiceFactory) -> tuple[str, str, Any]:
    with session_scope() as s:
        user = s.get(User, user_id)
        if user is None or not user.is_active:
            raise GmailAuthError("User is not active.")
        token = gmail_oauth.get_connection(s, user_id)
        if token is None:
            raise GmailAuthError("Gmail is not connected. Connect it in My Settings.")
        if token.status != "ok":
            raise GmailAuthError(gmail_oauth.EXPIRED_MESSAGE)
        return user.name, token.gmail_address, service_factory(token)


def _handle_refresh_error(user_id: int, exc: Exception) -> GmailAuthError:
    with session_scope() as s:
        token = gmail_oauth.get_connection(s, user_id)
        if token:
            gmail_oauth.mark_expired(s, token, str(exc))
    return GmailAuthError(gmail_oauth.EXPIRED_MESSAGE)


@traceable(name="gmail.sync_thread", run_type="tool", tags=["gmail"],
           process_inputs=_trace_inputs, process_outputs=_trace_result)
def _sync_thread(service, user_id: int, address: str, thread_id: str, result: SyncResult) -> str:
    from googleapiclient.errors import HttpError

    try:
        thread = execute(service.users().threads().get(userId="me", id=thread_id, format="full"))
    except HttpError as exc:
        if exc.resp.status == 404:  # deleted
            if _remove_thread(user_id, thread_id):
                result.removed += 1
                result.changed_thread_ids.append(thread_id)
                return "removed"
            return "gone"
        raise
    result.fetched += 1
    with session_scope() as s:
        outcome = upsert_thread(s, user_id, address, thread)
    setattr(result, outcome, getattr(result, outcome) + 1)
    if outcome in ("new", "updated", "removed"):
        result.changed_thread_ids.append(thread_id)
    return outcome


@traceable(name="gmail.full_sync", tags=["gmail"], process_inputs=_trace_inputs, process_outputs=_trace_result)
def _full_sync(service, user_id: int, address: str) -> SyncResult:
    result = SyncResult(user_id=user_id, mode="full")
    profile = execute(service.users().getProfile(userId="me"))
    start_history = str(profile["historyId"])  # taken first, so nothing is missed during the sync

    ids: list[str] = []
    page = None
    while len(ids) < MAX_THREADS:
        resp = execute(
            service.users().threads()
            .list(userId="me", q=f"in:inbox newer_than:{SYNC_DAYS}d", maxResults=100, pageToken=page)
        )
        ids += [t["id"] for t in resp.get("threads", [])]
        page = resp.get("nextPageToken")
        if not page:
            break
    for thread_id in ids[:MAX_THREADS]:
        _sync_thread(service, user_id, address, thread_id, result)
    result.new_history_id = start_history
    return result


@traceable(name="gmail.incremental_sync", tags=["gmail"], process_inputs=_trace_inputs, process_outputs=_trace_result)
def _incremental_sync(service, user_id: int, address: str, history_id: str) -> SyncResult:
    result = SyncResult(user_id=user_id, mode="incremental")
    changed: list[str] = []
    latest = history_id
    page = None
    while True:
        resp = execute(
            service.users().history()
            .list(userId="me", startHistoryId=history_id, pageToken=page, maxResults=500)
        )
        for record in resp.get("history", []):
            for key in ("messagesAdded", "labelsAdded", "labelsRemoved", "messagesDeleted"):
                for item in record.get(key, []):
                    tid = item["message"]["threadId"]
                    if tid not in changed:
                        changed.append(tid)
        latest = str(resp.get("historyId", latest))
        page = resp.get("nextPageToken")
        if not page:
            break
    for thread_id in changed:
        _sync_thread(service, user_id, address, thread_id, result)
    result.new_history_id = latest
    return result


@traceable(name="gmail.sync_user", tags=["gmail", "sync"], process_inputs=_trace_inputs, process_outputs=_trace_result)
def sync_user(user_id: int, service_factory: ServiceFactory = build_service) -> SyncResult:
    from google.auth.exceptions import RefreshError
    from googleapiclient.errors import HttpError

    _, address, service = _load_user(user_id, service_factory)
    if not _acquire_lease(user_id):
        raise SyncBusy("A sync is already running for this user.")
    try:
        with session_scope() as s:
            history_id = s.get(SyncState, user_id).last_history_id
        try:
            if history_id:
                try:
                    result = _incremental_sync(service, user_id, address, history_id)
                except HttpError as exc:
                    if exc.resp.status != 404:
                        raise
                    result = _full_sync(service, user_id, address)  # history too old
            else:
                result = _full_sync(service, user_id, address)
        except RefreshError as exc:
            raise _handle_refresh_error(user_id, exc) from exc

        with session_scope() as s:
            state = s.get(SyncState, user_id)
            state.last_history_id = result.new_history_id
            state.last_sync_at = utcnow()
            if result.mode == "full":
                state.last_full_sync_at = state.last_sync_at
            state.last_result = result.summary()
            state.last_error = None
        return result
    except Exception as exc:
        with session_scope() as s:
            state = s.get(SyncState, user_id)
            state.last_error = str(exc)[:500] if isinstance(exc, GmailAuthError) else f"{type(exc).__name__}: {str(exc)[:400]}"
        raise
    finally:
        _release_lease(user_id)


def sync_all(service_factory: ServiceFactory = build_service) -> list[tuple[int, SyncResult | Exception]]:
    """Sync every active user with a working Gmail connection. One failure never stops others."""
    with session_scope() as s:
        user_ids = list(
            s.scalars(
                select(GmailToken.user_id)
                .join(User, User.id == GmailToken.user_id)
                .where(User.is_active.is_(True), GmailToken.status == "ok")
            )
        )
    results = []
    for uid in user_ids:
        try:
            results.append((uid, sync_user(uid, service_factory)))
        except Exception as exc:
            results.append((uid, exc))
    return results


# ---------- Thread State on demand ----------

@traceable(name="gmail.thread_state", tags=["gmail", "normalize"], process_inputs=_trace_inputs, process_outputs=_trace_result)
def thread_state_for(
    user_id: int, thread_id: str, service_factory: ServiceFactory = build_service, with_attachments: bool = True
) -> ThreadState:
    """Fetch one thread live from Gmail and normalize it (what JEV will see)."""
    from google.auth.exceptions import RefreshError

    name, address, service = _load_user(user_id, service_factory)
    try:
        thread = execute(service.users().threads().get(userId="me", id=thread_id, format="full"))
        return build_thread_state(thread, name, address, make_fetcher(service) if with_attachments else None)
    except RefreshError as exc:
        raise _handle_refresh_error(user_id, exc) from exc
