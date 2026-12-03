"""Passwords, random tokens and encryption at rest."""

import hashlib
import re
import secrets

import bcrypt
from cryptography.fernet import Fernet, InvalidToken

from agent.config import get_settings

MIN_PASSWORD_LEN = 8
MAX_PASSWORD_BYTES = 72  # bcrypt limit
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ValidationError(ValueError):
    """User input is invalid; the message is safe to show in the UI."""


# ---------- email / password ----------

def normalize_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not _EMAIL_RE.match(email):
        raise ValidationError("Enter a valid email address.")
    return email


def validate_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LEN:
        raise ValidationError(f"Password must be at least {MIN_PASSWORD_LEN} characters.")
    if len(password.encode()) > MAX_PASSWORD_BYTES:
        raise ValidationError(f"Password must be at most {MAX_PASSWORD_BYTES} bytes.")


def hash_password(password: str) -> str:
    validate_password(password)
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw((password or "").encode()[:MAX_PASSWORD_BYTES], password_hash.encode())
    except ValueError:
        return False


# ---------- tokens ----------

def new_token() -> str:
    """URL-safe random token (invites, sessions, OAuth state)."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Only hashes are stored, so a DB leak doesn't expose usable links or sessions."""
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- encryption at rest ----------

def _fernet() -> Fernet:
    key = get_settings().encryption_key
    if not key:
        raise RuntimeError("APP_ENCRYPTION_KEY is not set in .env")
    return Fernet(key.encode())


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError("Could not decrypt stored secret (was APP_ENCRYPTION_KEY changed?)") from exc
