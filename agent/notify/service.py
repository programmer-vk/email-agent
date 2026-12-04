"""Notification targets, Telegram linking, and the outgoing queue (dedupe, retries, daily cap)."""

import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agent.db import session_scope, utcnow
from agent.models import LinkCode, Notification, NotifyTarget, User
from agent.notify import channels
from agent.notify.channels import ChannelError
from agent.security import encrypt, hash_token, new_token
from agent.services import app_settings, audit

MAX_ATTEMPTS = 5
BACKOFF_MINUTES = [1, 2, 5, 15, 30]
DAILY_WHATSAPP_CAP = int(os.getenv("DAILY_WHATSAPP_CAP", "30"))
LINK_TTL = timedelta(minutes=30)
TELEGRAM_OFFSET_KEY = "telegram_update_offset"


# ---------- targets ----------

def get_targets(s: Session, user_id: int) -> dict[str, NotifyTarget]:
    return {t.channel: t for t in s.scalars(select(NotifyTarget).where(NotifyTarget.user_id == user_id))}


def set_whatsapp(s: Session, user_id: int, phone: str, callmebot_key: str | None = None) -> NotifyTarget:
    phone = channels.normalize_phone(phone)
    row = get_targets(s, user_id).get("whatsapp") or NotifyTarget(user_id=user_id, channel="whatsapp")
    row.address = phone
    if callmebot_key:
        row.encrypted_key = encrypt(callmebot_key.strip())
    row.enabled = True
    row.verified_at = None
    s.add(row)
    audit.log(s, "notify_whatsapp_set", actor_id=user_id)
    return row


def remove_target(s: Session, user_id: int, channel: str) -> None:
    row = get_targets(s, user_id).get(channel)
    if row:
        s.delete(row)
        audit.log(s, f"notify_{channel}_removed", actor_id=user_id)


def set_enabled(s: Session, user_id: int, channel: str, enabled: bool) -> None:
    row = get_targets(s, user_id).get(channel)
    if row:
        row.enabled = enabled


def _deliver(target: NotifyTarget, text: str) -> None:
    if target.channel == "telegram":
        channels.send_telegram(target.address, text)
    elif target.channel == "whatsapp":
        channels.send_whatsapp(target.address, text, target.encrypted_key)
    else:
        raise ChannelError(f"Unknown channel {target.channel}")


def send_test(user_id: int, channel: str) -> None:
    """Send immediately (not queued). Marks the target verified on success."""
    with session_scope() as s:
        target = get_targets(s, user_id).get(channel)
        if target is None:
            raise ChannelError("Set this channel up first.")
        _deliver(target, "✅ InboxPilot AI test message: alerts will arrive here.")
        target.verified_at = utcnow()


# ---------- Telegram linking ----------

def new_telegram_link(s: Session, user_id: int) -> str:
    code = new_token()[:32]  # Telegram start parameter: [A-Za-z0-9_-], ≤ 64 chars
    s.add(LinkCode(code_hash=hash_token(code), user_id=user_id, expires_at=utcnow() + LINK_TTL))
    return f"https://t.me/{channels.telegram_bot_username()}?start={code}"


def process_telegram_updates() -> int:
    """Read new bot messages; '/start <code>' links that chat to the user. Returns chats linked."""
    if not channels.telegram_configured():
        return 0
    with session_scope() as s:
        offset = app_settings.get(s, TELEGRAM_OFFSET_KEY, 0)
    updates = channels.telegram_api("getUpdates", offset=offset, timeout=0, allowed_updates=["message"])
    linked = 0
    for upd in updates:
        offset = max(offset, upd["update_id"] + 1)
        msg = upd.get("message") or {}
        text, chat = (msg.get("text") or "").strip(), msg.get("chat") or {}
        if not text.startswith("/start") or not chat.get("id"):
            continue
        code = text.split(maxsplit=1)[1] if " " in text else ""
        reply = "To link alerts, open the link from InboxPilot AI → My Settings → Telegram."
        with session_scope() as s:
            row = s.scalar(select(LinkCode).where(LinkCode.code_hash == hash_token(code))) if code else None
            if row and row.used_at is None and row.expires_at > utcnow():
                row.used_at = utcnow()
                target = get_targets(s, row.user_id).get("telegram") or NotifyTarget(user_id=row.user_id, channel="telegram")
                target.address, target.enabled, target.verified_at = str(chat["id"]), True, utcnow()
                s.add(target)
                user = s.get(User, row.user_id)
                audit.log(s, "notify_telegram_linked", actor_id=row.user_id)
                reply = f"✅ Linked. {user.name}, urgent email alerts from InboxPilot AI will arrive here."
                linked += 1
            elif code:
                reply = "This link is invalid or expired. Create a new one in My Settings."
        try:
            channels.send_telegram(str(chat["id"]), reply)
        except ChannelError:
            pass
    with session_scope() as s:
        app_settings.put(s, TELEGRAM_OFFSET_KEY, offset)
    return linked


# ---------- queue ----------

def enqueue(s: Session, user_id: int, kind: str, dedupe_key: str, text: str, thread_id: str | None = None) -> int:
    """Queue one alert per enabled channel. Same (kind, key, channel) is never queued twice."""
    added = 0
    for channel, target in get_targets(s, user_id).items():
        if not target.enabled:
            continue
        exists = s.scalar(select(Notification.id).where(
            Notification.user_id == user_id, Notification.kind == kind,
            Notification.dedupe_key == dedupe_key, Notification.channel == channel))
        if exists:
            continue
        s.add(Notification(user_id=user_id, kind=kind, dedupe_key=dedupe_key[:64], channel=channel,
                           thread_id=thread_id, text=text))
        added += 1
    return added


def _whatsapp_sent_today(s: Session, user_id: int) -> int:
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    return s.scalar(select(func.count(Notification.id)).where(
        Notification.user_id == user_id, Notification.channel == "whatsapp",
        Notification.status == "sent", Notification.sent_at >= start)) or 0


def dispatch_due(now: datetime | None = None) -> dict:
    """Send queued alerts whose time has come. One failing channel never blocks another."""
    now = now or utcnow()
    stats = {"sent": 0, "retry": 0, "failed": 0, "skipped": 0}
    with session_scope() as s:
        ids = list(s.scalars(select(Notification.id).where(
            Notification.status == "pending", Notification.next_attempt_at <= now).order_by(Notification.id)))
    for nid in ids:
        with session_scope() as s:
            n = s.get(Notification, nid)
            target = get_targets(s, n.user_id).get(n.channel)
            user = s.get(User, n.user_id)
            if target is None or not target.enabled or user is None or not user.is_active:
                n.status, n.error = "skipped", "channel removed/disabled or user inactive"
                stats["skipped"] += 1
                continue
            if n.channel == "whatsapp" and _whatsapp_sent_today(s, n.user_id) >= DAILY_WHATSAPP_CAP:
                n.status, n.error = "skipped", f"daily WhatsApp cap ({DAILY_WHATSAPP_CAP})"
                stats["skipped"] += 1
                continue
            try:
                _deliver(target, n.text)
            except Exception as exc:
                n.attempts += 1
                n.error = str(exc)[:300]
                if n.attempts >= MAX_ATTEMPTS:
                    n.status = "failed"
                    stats["failed"] += 1
                else:
                    n.next_attempt_at = now + timedelta(minutes=BACKOFF_MINUTES[min(n.attempts - 1, len(BACKOFF_MINUTES) - 1)])
                    stats["retry"] += 1
                continue
            n.status, n.sent_at, n.error = "sent", utcnow(), None
            n.attempts += 1
            stats["sent"] += 1
    return stats
