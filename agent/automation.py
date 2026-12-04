"""Automation rules: auto-draft timers, urgent alerts, Gmail expiry alerts.

Dev mode:  draft 60 min after a thread lands in Now/Today, unless the user acts first.
Live mode: draft immediately.
Only messages newer than `max_age_hours` are automated (no drafting/alerting old mail on first start).
"""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import select

from agent.db import session_scope, utcnow
from agent.drafts import service as drafts
from agent.gmail.client import GmailAuthError
from agent.models import ROLE_DEMO, DraftTimer, GmailToken, User
from agent.notify import service as notify
from agent.services import app_settings, gmail_oauth, triage

SETTINGS_KEY = "automation"
TIMER_MAX_ATTEMPTS = 3
TIMER_RETRY = timedelta(minutes=5)


@dataclass(frozen=True)
class AutomationSettings:
    mode: str = "dev"  # dev | live
    dev_delay_minutes: int = 60
    dev_poll_seconds: int = 180
    live_poll_seconds: int = 60
    max_age_hours: int = 48
    safety_poll_minutes: int = 10  # with Gmail push: full check even if no push arrived

    @property
    def delay(self) -> timedelta:
        return timedelta(minutes=self.dev_delay_minutes) if self.mode == "dev" else timedelta(0)

    @property
    def poll(self) -> timedelta:
        return timedelta(seconds=self.dev_poll_seconds if self.mode == "dev" else self.live_poll_seconds)

    @property
    def safety_poll(self) -> timedelta:
        return timedelta(minutes=self.safety_poll_minutes)


def load_settings(s) -> AutomationSettings:
    data = app_settings.get(s, SETTINGS_KEY) or {}
    known = AutomationSettings.__dataclass_fields__
    return AutomationSettings(**{k: v for k, v in data.items() if k in known})


def save_settings(s, settings: AutomationSettings, actor_id: int | None = None) -> None:
    if settings.mode not in ("dev", "live"):
        raise ValueError("mode must be dev or live")
    app_settings.put(s, SETTINGS_KEY, asdict(settings), actor_id=actor_id)


def _app_url(path: str = "") -> str:
    from agent.config import get_settings

    return get_settings().base_url.rstrip("/") + path


def _local(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).astimezone().strftime("%H:%M")


def urgent_text(item, draft_at: datetime | None) -> str:
    when = "now" if draft_at is None or draft_at <= utcnow() else f"at {_local(draft_at)} unless you act first"
    return (
        "🔴 Urgent email\n"
        f"From: {item.sender}\n"
        f"Subject: {item.subject}\n"
        f"Why: {item.why}\n"
        f"Reply draft in Gmail: {when}\n"
        f"Open: {_app_url()}"
    )


# ---------- scheduling ----------

def schedule_for_user(user_id: int, now: datetime | None = None) -> dict:
    """Create timers for open Now/Today threads and queue urgent alerts. Idempotent."""
    now = now or utcnow()
    stats = {"timers": 0, "alerts": 0}
    with session_scope() as s:
        cfg = load_settings(s)
        items = triage.list_items(s, user_id)
        timers = {t.message_id: t for t in s.scalars(select(DraftTimer).where(DraftTimer.user_id == user_id))}
        active = drafts.active_drafts(user_id)
        for item in items:
            if item.status != "open" or item.stale or item.bucket not in ("now", "today"):
                continue
            if now - item.last_message_at > timedelta(hours=cfg.max_age_hours):
                continue
            draft = active.get(item.thread_id)
            has_draft = draft is not None and draft.reply_to_message_id == item.message_id
            timer = timers.get(item.message_id)
            if timer is None and not has_draft:
                timer = DraftTimer(user_id=user_id, thread_id=item.thread_id, message_id=item.message_id,
                                   action_at=now + cfg.delay)
                s.add(timer)
                timers[item.message_id] = timer
                stats["timers"] += 1
            if item.agent_bucket == "now":  # the agent judged it urgent (not a manual move)
                stats["alerts"] += notify.enqueue(
                    s, user_id, "urgent", item.message_id,
                    urgent_text(item, None if has_draft or timer is None else timer.action_at),
                    thread_id=item.thread_id,
                )
    return stats


def _still_wanted(user_id: int, timer: DraftTimer) -> str | None:
    """None if the draft should still be made, else the reason to skip."""
    with session_scope() as s:
        item = next((i for i in triage.list_items(s, user_id) if i.thread_id == timer.thread_id), None)
    if item is None:
        return "thread gone, archived, or you replied"
    if item.message_id != timer.message_id:
        return "a newer message arrived"
    if item.status != "open":
        return f"you marked it {item.status}"
    if item.bucket not in ("now", "today"):
        return "moved to Do Not Respond"
    return None


Drafter = Callable[..., object]


def fire_due_timers(user_id: int, now: datetime | None = None,
                    drafter: Drafter = drafts.create_or_regenerate, **drafter_kwargs) -> dict:
    now = now or utcnow()
    stats = {"drafted": 0, "skipped": 0, "failed": 0, "retry": 0}
    with session_scope() as s:
        due = [t.id for t in s.scalars(select(DraftTimer).where(
            DraftTimer.user_id == user_id, DraftTimer.status == "pending", DraftTimer.action_at <= now))]
    for tid in due:
        with session_scope() as s:
            timer = s.get(DraftTimer, tid)
            reason = _still_wanted(user_id, timer)
            timer.updated_at = utcnow()
            if reason:
                timer.status, timer.result = "skipped", reason
                stats["skipped"] += 1
                continue
            try:
                drafter(user_id, timer.thread_id, created_by="auto", **drafter_kwargs)
            except drafts.DraftError as exc:
                timer.status, timer.result = "skipped", str(exc)[:300]
                stats["skipped"] += 1
                continue
            except GmailAuthError as exc:
                timer.status, timer.result = "failed", str(exc)[:300]
                stats["failed"] += 1
                continue
            except Exception as exc:
                timer.attempts += 1
                timer.result = f"{type(exc).__name__}: {exc}"[:300]
                if timer.attempts >= TIMER_MAX_ATTEMPTS:
                    timer.status = "failed"
                    stats["failed"] += 1
                else:
                    timer.action_at = now + TIMER_RETRY
                    stats["retry"] += 1
                continue
            timer.status, timer.result = "fired", "draft created"
            stats["drafted"] += 1
    return stats


def pending_timers(user_id: int) -> dict[str, DraftTimer]:
    """thread_id -> pending timer (for the UI countdown)."""
    with session_scope() as s:
        rows = s.scalars(select(DraftTimer).where(DraftTimer.user_id == user_id, DraftTimer.status == "pending"))
        return {t.thread_id: t for t in rows}


# ---------- Gmail expiry ----------

def gmail_expiry_alerts(now: datetime | None = None) -> int:
    """Day-6 reminder and 'expired' alert, once per connection."""
    now = now or utcnow()
    queued = 0
    with session_scope() as s:
        for token in s.scalars(select(GmailToken).join(User, User.id == GmailToken.user_id).where(User.is_active.is_(True), User.role != ROLE_DEMO)):
            key = token.connected_at.strftime("%Y%m%d%H%M%S")
            days = gmail_oauth.days_left(token)
            if token.status != "ok" or days <= 0:
                queued += notify.enqueue(s, token.user_id, "gmail_expired", key,
                                         "❌ InboxPilot AI: your Gmail access has expired, so the agent is paused for you. "
                                         f"Reconnect in My Settings: {_app_url()}")
            elif days <= 1:
                queued += notify.enqueue(s, token.user_id, "gmail_expiring", key,
                                         "⚠️ InboxPilot AI: your Gmail access expires in less than a day. "
                                         f"Reconnect in My Settings to keep the agent running: {_app_url()}")
    return queued
