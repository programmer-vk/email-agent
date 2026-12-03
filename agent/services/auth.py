"""Users, password sign-in and browser sessions."""

from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agent.config import get_settings
from agent.db import utcnow
from agent.models import ROLE_ADMIN, ROLE_USER, AuthSession, User
from agent.security import (
    ValidationError,
    hash_password,
    hash_token,
    new_token,
    normalize_email,
    verify_password,
)
from agent.services import audit

MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)


class AuthError(Exception):
    """Sign-in failed; the message is safe to show in the UI."""


def get_user_by_email(s: Session, email: str) -> User | None:
    return s.scalar(select(User).where(User.email == email.strip().lower()))


def create_user(s: Session, email: str, name: str, password: str, role: str = ROLE_USER) -> User:
    email = normalize_email(email)
    name = (name or "").strip()
    if not name:
        raise ValidationError("Enter your name.")
    if role not in (ROLE_ADMIN, ROLE_USER):
        raise ValueError(f"bad role {role}")
    if get_user_by_email(s, email):
        raise ValidationError("An account with this email already exists.")
    user = User(email=email, name=name, password_hash=hash_password(password), role=role)
    s.add(user)
    s.flush()
    return user


def authenticate(s: Session, email: str, password: str) -> User:
    generic = AuthError("Invalid email or password.")
    user = get_user_by_email(s, email or "")
    if user is None:
        raise generic
    now = utcnow()
    if user.locked_until and user.locked_until > now:
        minutes = int((user.locked_until - now).total_seconds() // 60) + 1
        raise AuthError(f"Too many failed attempts. Try again in {minutes} minute(s).")
    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED_LOGINS:
            user.locked_until = now + LOCKOUT
            user.failed_logins = 0
            audit.log(s, "login_locked", target=user.email)
        raise generic
    if not user.is_active:
        raise AuthError("This account has been deactivated. Contact your admin.")
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    return user


def change_password(s: Session, user: User, current: str, new: str) -> None:
    if not verify_password(current, user.password_hash):
        raise ValidationError("Current password is incorrect.")
    user.password_hash = hash_password(new)
    audit.log(s, "password_changed", actor_id=user.id)


# ---------- sessions ----------

def create_session(s: Session, user_id: int) -> str:
    token = new_token()
    ttl = timedelta(days=get_settings().session_ttl_days)
    s.add(AuthSession(user_id=user_id, token_hash=hash_token(token), expires_at=utcnow() + ttl))
    return token


def resolve_session(s: Session, token: str | None) -> User | None:
    if not token:
        return None
    row = s.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    if row is None or row.expires_at <= utcnow():
        return None
    user = s.get(User, row.user_id)
    return user if user and user.is_active else None


def delete_session(s: Session, token: str | None) -> None:
    if token:
        s.execute(delete(AuthSession).where(AuthSession.token_hash == hash_token(token)))


def delete_user_sessions(s: Session, user_id: int) -> None:
    s.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
