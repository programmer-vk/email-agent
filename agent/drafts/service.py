"""Create / regenerate a reply draft in the user's Gmail. Never sends. Never stores draft text."""

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import select

from agent.db import session_scope, utcnow
from agent.drafts import compose
from agent.drafts.writer import DraftText, WriterError, write_draft
from agent.gmail.client import build_service, execute, make_fetcher
from agent.gmail.normalize import ThreadState, build_thread_state
from agent.gmail.parse import extract_bodies, message_meta, real_messages
from agent.gmail.sync import ServiceFactory, _handle_refresh_error, _load_user
from agent.models import BUCKETS, GmailDraft, ThreadDecision, UsageDaily
from agent.tracing import traceable

DAILY_DRAFT_CAP = int(os.getenv("DAILY_DRAFT_CAP", "100"))

Writer = Callable[[ThreadState, str | None, list[str]], DraftText]


class DraftError(Exception):
    """Message is safe to show in the UI."""


@dataclass
class DraftOutcome:
    action: str  # created | updated
    what: str
    body: str  # shown once in the UI; not stored
    gmail_draft_id: str
    model: str


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def active_draft(user_id: int, thread_id: str) -> GmailDraft | None:
    with session_scope() as s:
        return s.scalar(
            select(GmailDraft)
            .where(GmailDraft.user_id == user_id, GmailDraft.thread_id == thread_id, GmailDraft.status == "active")
            .order_by(GmailDraft.id.desc())
        )


def active_drafts(user_id: int) -> dict[str, GmailDraft]:
    """thread_id -> latest active draft."""
    with session_scope() as s:
        rows = s.scalars(
            select(GmailDraft).where(GmailDraft.user_id == user_id, GmailDraft.status == "active").order_by(GmailDraft.id)
        ).all()
    return {r.thread_id: r for r in rows}


def _drafts_today(user_id: int) -> int:
    with session_scope() as s:
        row = s.get(UsageDaily, (user_id, _today()))
        return (row.drafts or 0) if row else 0


def _decision(user_id: int, thread_id: str) -> tuple[str | None, list[str]]:
    with session_scope() as s:
        d = s.scalar(
            select(ThreadDecision).where(ThreadDecision.user_id == user_id, ThreadDecision.thread_id == thread_id)
            .order_by(ThreadDecision.id.desc())
        )
        if d is None or d.bucket not in BUCKETS:
            return None, []
        return d.intent, d.flags.split() if d.flags else []


def _check_existing(service, existing: GmailDraft | None) -> GmailDraft | None:
    """Returns the draft to replace, or None if it's gone. Raises if the user edited it."""
    from googleapiclient.errors import HttpError

    if existing is None:
        return None
    try:
        current = execute(service.users().drafts().get(userId="me", id=existing.gmail_draft_id, format="minimal"))
    except HttpError as exc:
        if exc.resp.status == 404:  # deleted or sent by the user
            with session_scope() as s:
                s.get(GmailDraft, existing.id).status = "gone"
            return None
        raise
    if current.get("message", {}).get("id") != existing.gmail_message_id:
        raise DraftError(
            "This draft was edited in Gmail, so it was not overwritten. "
            "Delete it in Gmail if you want a fresh one."
        )
    return existing


def _auto_guard(user_id: int, thread_id: str, thread: dict) -> None:
    """Automatic drafting never touches a thread that already has a draft (ours or the user's)."""
    if active_draft(user_id, thread_id) is not None:
        raise DraftError("A draft already exists for this thread.")
    if any("DRAFT" in (m.get("labelIds") or []) for m in thread.get("messages", [])):
        raise DraftError("You already have a draft in this thread in Gmail.")


def _trace_out(o) -> dict:
    return {"action": o.action, "what": o.what, "body": o.body, "model": o.model} if isinstance(o, DraftOutcome) else {"output": str(o)}


@traceable(name="draft.create", tags=["draft"],
           process_inputs=lambda i: {k: i.get(k) for k in ("user_id", "thread_id", "created_by")},
           process_outputs=_trace_out)
def create_or_regenerate(user_id: int, thread_id: str, created_by: str = "user",
                         service_factory: ServiceFactory = build_service, writer: Writer = write_draft) -> DraftOutcome:
    from google.auth.exceptions import RefreshError

    from agent import demo

    if writer is write_draft and demo.is_demo_user(user_id):
        writer = demo.writer  # canned text: the demo never calls OpenAI
    if _drafts_today(user_id) >= DAILY_DRAFT_CAP:
        raise DraftError(f"Daily draft limit reached ({DAILY_DRAFT_CAP}). Try again tomorrow.")
    name, address, service = _load_user(user_id, service_factory)
    try:
        thread = execute(service.users().threads().get(userId="me", id=thread_id, format="full"))
        messages = real_messages(thread)
        metas = [message_meta(m, address) for m in messages]
        if not metas or metas[-1].is_from_user:
            raise DraftError("You sent the latest message in this thread; there is nothing to reply to.")
        target = compose.reply_target(metas)
        if created_by == "auto":
            _auto_guard(user_id, thread_id, thread)
        state = build_thread_state(thread, name, address, make_fetcher(service))
        existing = _check_existing(service, active_draft(user_id, thread_id))

        intent, flags = _decision(user_id, thread_id)
        try:
            text = writer(state, intent, flags)
        except WriterError as exc:
            raise DraftError(str(exc)) from exc
        except Exception as exc:
            raise DraftError(f"Couldn't write the draft ({type(exc).__name__}). Try again.") from exc
        body = compose.clean_body(text.body, name)
        raw = compose.build_reply_raw(target, metas[0].subject or target.subject, address, body)
        message = {"raw": raw, "threadId": thread_id}

        drafts_api = service.users().drafts()
        if existing:
            resp = execute(drafts_api.update(userId="me", id=existing.gmail_draft_id,
                                             body={"id": existing.gmail_draft_id, "message": message}))
            action = "updated"
        else:
            resp = execute(drafts_api.create(userId="me", body={"message": message}))
            action = "created"
    except RefreshError as exc:
        raise _handle_refresh_error(user_id, exc) from exc

    with session_scope() as s:
        if existing:
            s.get(GmailDraft, existing.id).status = "replaced"
        s.add(GmailDraft(
            user_id=user_id, thread_id=thread_id, reply_to_message_id=target.message_id,
            gmail_draft_id=resp["id"], gmail_message_id=resp["message"]["id"], what=text.what,
            created_by=created_by, model=text.model, updated_at=utcnow(),
        ))
        usage = s.get(UsageDaily, (user_id, _today())) or UsageDaily(user_id=user_id, day=_today())
        usage.drafts = (usage.drafts or 0) + 1
        usage.openai_input_tokens = (usage.openai_input_tokens or 0) + text.input_tokens
        usage.openai_output_tokens = (usage.openai_output_tokens or 0) + text.output_tokens
        s.add(usage)
    return DraftOutcome(action=action, what=text.what, body=body, gmail_draft_id=resp["id"], model=text.model)


def read_draft_text(user_id: int, thread_id: str, service_factory: ServiceFactory = build_service) -> tuple[str | None, str]:
    """Fetch the active draft's current text live from Gmail.

    Returns (text, state): state is "ok", "edited" (changed in Gmail), "gone" (deleted/sent) or "none".
    """
    from googleapiclient.errors import HttpError

    existing = active_draft(user_id, thread_id)
    if existing is None:
        return None, "none"
    _, _, service = _load_user(user_id, service_factory)
    try:
        d = execute(service.users().drafts().get(userId="me", id=existing.gmail_draft_id, format="full"))
    except HttpError as exc:
        if exc.resp.status == 404:
            with session_scope() as s:
                s.get(GmailDraft, existing.id).status = "gone"
            return None, "gone"
        raise
    plain, _ = extract_bodies(d.get("message", {}).get("payload") or {})
    state = "ok" if d.get("message", {}).get("id") == existing.gmail_message_id else "edited"
    return plain.strip(), state
