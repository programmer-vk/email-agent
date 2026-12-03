from datetime import timedelta

import pytest

from agent.db import session_scope, utcnow
from agent.models import AuthSession, User
from agent.security import ValidationError
from agent.services import auth


def _authenticate(email, password):
    """Like the UI: commit even when sign-in fails (keeps the failure counter)."""
    with session_scope() as s:
        try:
            return auth.authenticate(s, email, password).id, None
        except auth.AuthError as exc:
            return None, str(exc)


def test_sign_in_ok_and_case_insensitive(admin):
    uid, err = _authenticate("ADMIN@test.dev", "admin-pass-1")
    assert err is None and uid == admin.id


def test_wrong_password_and_unknown_user_same_message(admin):
    _, e1 = _authenticate("admin@test.dev", "nope-nope")
    _, e2 = _authenticate("ghost@test.dev", "nope-nope")
    assert e1 == e2 == "Invalid email or password."


def test_lockout_after_five_failures(admin):
    for _ in range(5):
        _authenticate("admin@test.dev", "wrong-pass")
    uid, err = _authenticate("admin@test.dev", "admin-pass-1")  # even the right password
    assert uid is None and "Too many failed attempts" in err


def test_deactivated_user_cannot_sign_in(admin):
    with session_scope() as s:
        u = auth.create_user(s, "bob@test.dev", "Bob", "bob-pass-12")
        u.is_active = False
    _, err = _authenticate("bob@test.dev", "bob-pass-12")
    assert "deactivated" in err


def test_duplicate_email_rejected(admin):
    with pytest.raises(ValidationError):
        with session_scope() as s:
            auth.create_user(s, "Admin@test.dev", "Again", "another-pass")


def test_session_lifecycle(admin):
    with session_scope() as s:
        token = auth.create_session(s, admin.id)
    with session_scope() as s:
        assert auth.resolve_session(s, token).id == admin.id
        assert auth.resolve_session(s, "bogus") is None
        assert s.query(AuthSession).one().token_hash != token  # only the hash is stored
        auth.delete_session(s, token)
    with session_scope() as s:
        assert auth.resolve_session(s, token) is None


def test_expired_session_and_inactive_user(admin):
    with session_scope() as s:
        token = auth.create_session(s, admin.id)
        s.query(AuthSession).one().expires_at = utcnow() - timedelta(seconds=1)
    with session_scope() as s:
        assert auth.resolve_session(s, token) is None

    with session_scope() as s:
        token2 = auth.create_session(s, admin.id)
        s.get(User, admin.id).is_active = False
    with session_scope() as s:
        assert auth.resolve_session(s, token2) is None


def test_change_password(admin):
    with session_scope() as s:
        u = s.get(User, admin.id)
        with pytest.raises(ValidationError):
            auth.change_password(s, u, "wrong-current", "new-pass-123")
        auth.change_password(s, u, "admin-pass-1", "new-pass-123")
    assert _authenticate("admin@test.dev", "new-pass-123")[0] == admin.id
