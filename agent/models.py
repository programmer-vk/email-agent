"""Database tables for Phase 1: users, invites, sessions, Gmail connections, audit log."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from agent.db import Base, utcnow

ROLE_ADMIN = "admin"
ROLE_USER = "user"
ROLE_DEMO = "demo"  # public demo visitor: fake inbox, skipped by the worker


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), default=ROLE_USER)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime)

    gmail: Mapped["GmailToken | None"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN


class Invite(Base):
    __tablename__ = "invites"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    invited_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)
    used_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    email_status: Mapped[str] = mapped_column(String(20), default="not_sent")  # not_sent|sent|failed
    email_sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    email_error: Mapped[str | None] = mapped_column(Text)

    invited_by: Mapped[User] = relationship(foreign_keys=[invited_by_id])

    @property
    def status(self) -> str:
        if self.used_at:
            return "used"
        if self.revoked_at:
            return "revoked"
        if self.expires_at <= utcnow():
            return "expired"
        return "pending"


class AuthSession(Base):
    """Browser sign-in session. The raw token lives only in the user's cookie."""

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class GmailToken(Base):
    """A user's Gmail connection. Refresh token is encrypted; no email content here."""

    __tablename__ = "gmail_tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True
    )
    gmail_address: Mapped[str] = mapped_column(String(320), unique=True)
    encrypted_refresh_token: Mapped[str] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(Text)  # space-separated
    connected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(20), default="ok")  # ok|expired|revoked
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)

    user: Mapped[User] = relationship(back_populates="gmail")


class OAuthState(Base):
    """Short-lived record linking a Google sign-in redirect back to the user who started it."""

    __tablename__ = "oauth_states"

    id: Mapped[int] = mapped_column(primary_key=True)
    state_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    encrypted_code_verifier: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class SyncState(Base):
    """Per-user Gmail sync cursor. One row per user."""

    __tablename__ = "sync_state"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_history_id: Mapped[str | None] = mapped_column(String(32))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_full_sync_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_result: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)  # prevents two syncs at once
    # Gmail push (Pub/Sub): watch expiry, last push received, "sync me now" flag
    watch_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    watch_error: Mapped[str | None] = mapped_column(Text)
    push_at: Mapped[datetime | None] = mapped_column(DateTime)
    push_pending: Mapped[bool] = mapped_column(default=False)


class GmailThread(Base):
    """Index of an inbox thread. Metadata only; full content stays in Gmail."""

    __tablename__ = "gmail_threads"
    __table_args__ = (UniqueConstraint("user_id", "thread_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    last_message_id: Mapped[str] = mapped_column(String(32))
    last_message_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    last_sender_email: Mapped[str] = mapped_column(String(320), default="")
    last_sender_name: Mapped[str] = mapped_column(String(320), default="")
    message_count: Mapped[int] = mapped_column(Integer, default=1)
    has_attachments: Mapped[bool] = mapped_column(Boolean, default=False)
    label_ids: Mapped[str] = mapped_column(Text, default="")  # space-separated, all messages
    in_inbox: Mapped[bool] = mapped_column(Boolean, default=True)
    latest_from_user: Mapped[bool] = mapped_column(Boolean, default=False)  # user replied last: skip
    history_id: Mapped[str | None] = mapped_column(String(32))
    processed_message_id: Mapped[str | None] = mapped_column(String(32))  # set by Phase 3 classifier
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    messages: Mapped[list["GmailMessage"]] = relationship(
        back_populates="thread", cascade="all, delete-orphan", order_by="GmailMessage.sent_at"
    )


class GmailMessage(Base):
    __tablename__ = "gmail_messages"
    __table_args__ = (UniqueConstraint("user_id", "message_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_pk: Mapped[int] = mapped_column(ForeignKey("gmail_threads.id", ondelete="CASCADE"), index=True)
    message_id: Mapped[str] = mapped_column(String(32))
    from_email: Mapped[str] = mapped_column(String(320), default="")
    from_name: Mapped[str] = mapped_column(String(320), default="")
    to_addrs: Mapped[str] = mapped_column(Text, default="")
    cc_addrs: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    label_ids: Mapped[str] = mapped_column(Text, default="")
    is_from_user: Mapped[bool] = mapped_column(Boolean, default=False)
    attachments_json: Mapped[str] = mapped_column(Text, default="[]")  # metadata only, no file data

    thread: Mapped[GmailThread] = relationship(back_populates="messages")


BUCKET_NOW = "now"
BUCKET_TODAY = "today"
BUCKET_DNR = "dnr"  # do not respond
BUCKET_SKIP = "skip"  # user sent the latest message: nothing to do
BUCKETS = (BUCKET_NOW, BUCKET_TODAY, BUCKET_DNR)


class JevResult(Base):
    """Raw JEV answers for one classified message: kept for audit and offline threshold tuning."""

    __tablename__ = "jev_results"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32))
    message_id: Mapped[str] = mapped_column(String(32), index=True)
    model: Mapped[str] = mapped_column(String(64), default="")
    raw_json: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ThreadDecision(Base):
    """Which list a thread belongs to, and why. One row per classified message (latest = current)."""

    __tablename__ = "thread_decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32), index=True)
    message_id: Mapped[str] = mapped_column(String(32))
    bucket: Mapped[str] = mapped_column(String(8))  # now | today | dnr | skip
    reason_code: Mapped[str] = mapped_column(String(32))
    why: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(12))  # jev | rule | fallback | skip
    intent: Mapped[str | None] = mapped_column(String(32))
    intent_prob: Mapped[float | None]
    urgency_score: Mapped[float | None]
    p_urgent: Mapped[float | None]  # probability of the top urgency level
    needs_reply: Mapped[float | None]
    is_automated: Mapped[float | None]
    sensitive: Mapped[float | None]
    flags: Mapped[str] = mapped_column(Text, default="")  # space-separated
    auto_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    signals_json: Mapped[str] = mapped_column(Text, default="{}")  # header signals used by rules
    jev_result_id: Mapped[int | None] = mapped_column(ForeignKey("jev_results.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ThreadTriage(Base):
    """The user's own handling of a thread's latest message: moved / done / dismissed / reviewed.

    Tied to message_id: when a new message arrives, the thread is open again and re-classified.
    """

    __tablename__ = "thread_triage"
    __table_args__ = (UniqueConstraint("user_id", "thread_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32))
    message_id: Mapped[str] = mapped_column(String(32))
    override_bucket: Mapped[str | None] = mapped_column(String(8))  # user moved it
    status: Mapped[str] = mapped_column(String(12), default="open")  # open | done | dismissed | reviewed
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BaselineResult(Base):
    """Evaluation only: what a plain LLM classifier (no JEV, no policy) said for a labelled message."""

    __tablename__ = "baseline_results"
    __table_args__ = (UniqueConstraint("user_id", "message_id", "model"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32))
    message_id: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    bucket: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str] = mapped_column(Text, default="")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Label(Base):
    """The user's own answer for which list a message belongs in (used to measure and tune)."""

    __tablename__ = "labels"
    __table_args__ = (UniqueConstraint("user_id", "message_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32))
    message_id: Mapped[str] = mapped_column(String(32))
    bucket: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UsageDaily(Base):
    """Per-user daily usage of the admin's paid APIs (caps + cost tracking)."""

    __tablename__ = "usage_daily"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD (UTC)
    jev_calls: Mapped[int] = mapped_column(Integer, default=0)
    jev_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    jev_output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    drafts: Mapped[int] = mapped_column(Integer, default=0)
    openai_input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    openai_output_tokens: Mapped[int] = mapped_column(Integer, default=0)


class GmailDraft(Base):
    """A reply draft the agent saved in the user's Gmail. The draft TEXT is never stored here.

    gmail_message_id is the draft message we wrote; Gmail gives an edited draft a new message id,
    which is how we detect user edits without keeping the text.
    """

    __tablename__ = "gmail_drafts"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32), index=True)
    reply_to_message_id: Mapped[str] = mapped_column(String(32))  # Gmail id of the message we answer
    gmail_draft_id: Mapped[str] = mapped_column(String(64))
    gmail_message_id: Mapped[str] = mapped_column(String(64))
    what: Mapped[str] = mapped_column(Text, default="")  # one-line summary for the list view
    created_by: Mapped[str] = mapped_column(String(8), default="user")  # user (clicked) | auto (timer)
    status: Mapped[str] = mapped_column(String(12), default="active")  # active | replaced | gone
    model: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DraftTimer(Base):
    """Auto-draft timer for one message in Respond Now / Today (dev: +delay, live: immediate)."""

    __tablename__ = "draft_timers"
    __table_args__ = (UniqueConstraint("user_id", "message_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    thread_id: Mapped[str] = mapped_column(String(32))
    message_id: Mapped[str] = mapped_column(String(32))
    action_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|fired|skipped|failed
    result: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NotifyTarget(Base):
    """Where a user receives alerts. One row per channel."""

    __tablename__ = "notify_targets"
    __table_args__ = (UniqueConstraint("user_id", "channel"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(12))  # whatsapp | telegram
    address: Mapped[str] = mapped_column(String(64))  # phone (E.164) or telegram chat id
    encrypted_key: Mapped[str | None] = mapped_column(Text)  # CallMeBot personal api key
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Notification(Base):
    """Outgoing alert. (user, kind, dedupe_key, channel) is unique, so the same alert is never sent twice."""

    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("user_id", "kind", "dedupe_key", "channel"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # urgent | gmail_expiring | gmail_expired | test
    dedupe_key: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(12))
    thread_id: Mapped[str | None] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)  # sender + subject + reason only, never email body
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|sent|failed|skipped
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)


class LinkCode(Base):
    """One-time code to link a Telegram chat: t.me/<bot>?start=<code>."""

    __tablename__ = "link_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime)


class AppSetting(Base):
    """Global settings editable by the admin (e.g. tuned policy thresholds)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str | None] = mapped_column(String(320))
    details: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
