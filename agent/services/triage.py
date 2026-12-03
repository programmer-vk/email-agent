"""Triage view of a user's inbox: which list each thread is in right now, and the user's actions on it."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.db import utcnow
from agent.models import BUCKETS, BUCKET_DNR, GmailThread, ThreadDecision, ThreadTriage
from agent.services import audit, labels

STATUSES = ("open", "done", "dismissed", "reviewed")
HANDLED = ("done", "dismissed", "reviewed")


class TriageError(Exception):
    pass


@dataclass
class TriageItem:
    thread_id: str
    message_id: str
    subject: str
    sender: str
    sender_email: str
    snippet: str
    last_message_at: datetime
    message_count: int
    has_attachments: bool
    unread: bool
    bucket: str | None  # effective list: now | today | dnr | None (not classified yet)
    agent_bucket: str | None
    moved: bool
    status: str  # open | done | dismissed | reviewed
    why: str
    intent: str | None
    flags: list[str]
    source: str | None
    decision_id: int | None
    jev_result_id: int | None
    stale: bool  # a newer message arrived after the decision


def _current_decisions(s: Session, user_id: int) -> dict[str, ThreadDecision]:
    latest: dict[str, ThreadDecision] = {}
    for d in s.scalars(select(ThreadDecision).where(ThreadDecision.user_id == user_id).order_by(ThreadDecision.id)):
        latest[d.thread_id] = d
    return latest


def list_items(s: Session, user_id: int) -> list[TriageItem]:
    """All inbox threads (except ones where the user replied last), newest first."""
    decisions = _current_decisions(s, user_id)
    triage = {t.thread_id: t for t in s.scalars(select(ThreadTriage).where(ThreadTriage.user_id == user_id))}
    threads = s.scalars(
        select(GmailThread)
        .where(GmailThread.user_id == user_id, GmailThread.in_inbox.is_(True), GmailThread.latest_from_user.is_(False))
        .order_by(GmailThread.last_message_at.desc())
    ).all()

    items = []
    for t in threads:
        d = decisions.get(t.thread_id)
        tr = triage.get(t.thread_id)
        tr_current = tr is not None and tr.message_id == t.last_message_id
        agent_bucket = d.bucket if d and d.bucket in BUCKETS else None
        if d is not None and d.bucket == "skip" and d.message_id == t.last_message_id:
            continue
        override = tr.override_bucket if tr_current else None
        items.append(TriageItem(
            thread_id=t.thread_id,
            message_id=t.last_message_id,
            subject=t.subject or "(no subject)",
            sender=t.last_sender_name or t.last_sender_email,
            sender_email=t.last_sender_email,
            snippet=t.snippet,
            last_message_at=t.last_message_at,
            message_count=t.message_count,
            has_attachments=t.has_attachments,
            unread="UNREAD" in t.label_ids.split(),
            bucket=override or agent_bucket,
            agent_bucket=agent_bucket,
            moved=override is not None and override != agent_bucket,
            status=tr.status if tr_current else "open",
            why=d.why if d else "",
            intent=d.intent if d else None,
            flags=d.flags.split() if d and d.flags else [],
            source=d.source if d else None,
            decision_id=d.id if d else None,
            jev_result_id=d.jev_result_id if d else None,
            stale=d is not None and d.message_id != t.last_message_id,
        ))
    return items


def _row(s: Session, user_id: int, thread_id: str) -> tuple[ThreadTriage, GmailThread]:
    thread = s.scalar(select(GmailThread).where(GmailThread.user_id == user_id, GmailThread.thread_id == thread_id))
    if thread is None:
        raise TriageError("Thread not found.")
    row = s.scalar(select(ThreadTriage).where(ThreadTriage.user_id == user_id, ThreadTriage.thread_id == thread_id))
    if row is None:
        row = ThreadTriage(user_id=user_id, thread_id=thread_id, message_id=thread.last_message_id)
        s.add(row)
    if row.message_id != thread.last_message_id:  # new message since last action: start fresh
        row.message_id, row.override_bucket, row.status = thread.last_message_id, None, "open"
    return row, thread


def move(s: Session, user_id: int, thread_id: str, bucket: str) -> None:
    """Move to another list. Also saved as a label, so corrections improve tuning."""
    if bucket not in BUCKETS:
        raise TriageError(f"Unknown list {bucket}")
    row, thread = _row(s, user_id, thread_id)
    row.override_bucket = bucket
    row.status = "open"
    row.updated_at = utcnow()
    labels.set_label(s, user_id, thread_id, thread.last_message_id, bucket)
    audit.log(s, "triage_move", actor_id=user_id, target=thread_id, details=bucket)


def set_status(s: Session, user_id: int, thread_id: str, status: str) -> None:
    if status not in STATUSES:
        raise TriageError(f"Unknown status {status}")
    row, thread = _row(s, user_id, thread_id)
    row.status = status
    row.updated_at = utcnow()
    if status == "reviewed":  # "yes, no reply needed" is a label too
        labels.set_label(s, user_id, thread_id, thread.last_message_id, row.override_bucket or BUCKET_DNR)
    audit.log(s, f"triage_{status}", actor_id=user_id, target=thread_id)
