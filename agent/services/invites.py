"""Invite-only onboarding: create, deliver (email / copy link), accept, regenerate, revoke."""

import html
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.config import get_settings
from agent.db import utcnow
from agent.models import Invite, User
from agent.security import ValidationError, hash_token, new_token, normalize_email
from agent.services import audit, auth, mailer


class InviteError(Exception):
    """Invite can't be used; the message is safe to show in the UI."""


def invite_link(raw_token: str) -> str:
    return f"{get_settings().base_url.rstrip('/')}/?invite={raw_token}"


def _new_expiry():
    return utcnow() + timedelta(days=get_settings().invite_ttl_days)


def create_invite(s: Session, email: str, invited_by: User) -> tuple[Invite, str]:
    """Returns the invite and the raw token. The raw token is never stored."""
    email = normalize_email(email)
    if auth.get_user_by_email(s, email):
        raise ValidationError("A user with this email already exists.")

    # Only one live invite per email: revoke older pending ones.
    now = utcnow()
    for old in s.scalars(select(Invite).where(Invite.email == email)):
        if old.status == "pending":
            old.revoked_at = now

    token = new_token()
    invite = Invite(
        email=email,
        token_hash=hash_token(token),
        invited_by_id=invited_by.id,
        expires_at=_new_expiry(),
    )
    s.add(invite)
    s.flush()
    audit.log(s, "invite_created", actor_id=invited_by.id, target=email)
    return invite, token


def regenerate(s: Session, invite: Invite, actor: User) -> str:
    """New link + fresh expiry. The previous link stops working."""
    if invite.status in ("used", "revoked"):
        raise InviteError(f"This invite is {invite.status}; create a new invite instead.")
    token = new_token()
    invite.token_hash = hash_token(token)
    invite.expires_at = _new_expiry()
    invite.email_status = "not_sent"
    invite.email_error = None
    audit.log(s, "invite_regenerated", actor_id=actor.id, target=invite.email)
    return token


def revoke(s: Session, invite: Invite, actor: User) -> None:
    if invite.status == "used":
        raise InviteError("This invite was already used.")
    invite.revoked_at = invite.revoked_at or utcnow()
    audit.log(s, "invite_revoked", actor_id=actor.id, target=invite.email)


def get_valid_invite(s: Session, raw_token: str) -> Invite:
    invite = s.scalar(select(Invite).where(Invite.token_hash == hash_token(raw_token or "")))
    if invite is None:
        raise InviteError("This invite link is not valid.")
    messages = {
        "used": "This invite has already been used. Please sign in.",
        "revoked": "This invite was cancelled. Ask your admin for a new one.",
        "expired": "This invite has expired. Ask your admin for a new link.",
    }
    if invite.status in messages:
        raise InviteError(messages[invite.status])
    return invite


def accept_invite(s: Session, raw_token: str, name: str, password: str) -> User:
    invite = get_valid_invite(s, raw_token)
    user = auth.create_user(s, invite.email, name, password)
    invite.used_at = utcnow()
    invite.used_by_id = user.id
    audit.log(s, "invite_accepted", actor_id=user.id, target=invite.email)
    return user


def list_invites(s: Session) -> list[Invite]:
    return list(s.scalars(select(Invite).order_by(Invite.created_at.desc())))


# ---------- delivery by email ----------

def _email_content(link: str, inviter: str, expires: str) -> tuple[str, str, str]:
    app = get_settings().app_name
    subject = f"You're invited to {app}"
    text = (
        f"Hi,\n\n{inviter} has invited you to {app}, an assistant that sorts your Gmail "
        f"and prepares reply drafts.\n\n"
        f"Accept the invite here:\n{link}\n\n"
        f"This link works once and expires on {expires} (UTC).\n\n"
        f"Next steps: set your password, then connect your Gmail from My Settings.\n"
    )
    h = html.escape
    body = (
        f"<p>Hi,</p><p>{h(inviter)} has invited you to <b>{h(app)}</b>, an assistant that "
        f"sorts your Gmail and prepares reply drafts.</p>"
        f'<p><a href="{h(link)}">Accept the invite</a></p>'
        f"<p>This link works once and expires on {h(expires)} (UTC).</p>"
        f"<p>Next steps: set your password, then connect your Gmail from <i>My Settings</i>.</p>"
    )
    return subject, text, body


def send_invite_email(s: Session, invite: Invite, raw_token: str, inviter: User) -> bool:
    """Send the invite email and record the outcome. Never raises for delivery errors."""
    subject, text, body = _email_content(
        invite_link(raw_token), inviter.name, invite.expires_at.strftime("%d %b %Y %H:%M")
    )
    try:
        mailer.send_email(invite.email, subject, text, body)
    except mailer.MailerError as exc:
        invite.email_status = "failed"
        invite.email_error = str(exc)[:500]
        audit.log(s, "invite_email_failed", actor_id=inviter.id, target=invite.email)
        return False
    invite.email_status = "sent"
    invite.email_sent_at = utcnow()
    invite.email_error = None
    audit.log(s, "invite_email_sent", actor_id=inviter.id, target=invite.email)
    return True
