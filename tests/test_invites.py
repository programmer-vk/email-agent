from datetime import timedelta
from smtplib import SMTPAuthenticationError

import pytest

from agent.db import session_scope, utcnow
from agent.models import Invite, User
from agent.security import ValidationError
from agent.services import invites


def _create(admin_id, email="new@test.dev", send=False):
    with session_scope() as s:
        admin = s.get(User, admin_id)
        invite, token = invites.create_invite(s, email, admin)
        emailed = invites.send_invite_email(s, invite, token, admin) if send else None
        return invite.id, token, emailed


def test_create_invite_link_and_hash_only(admin):
    invite_id, token, _ = _create(admin.id)
    assert invites.invite_link(token) == f"http://localhost:8501/?invite={token}"
    with session_scope() as s:
        inv = s.get(Invite, invite_id)
        assert inv.status == "pending" and inv.email_status == "not_sent"
        assert token not in inv.token_hash  # raw token never stored


def test_invite_email_sent(admin, smtp):
    invite_id, token, emailed = _create(admin.id, send=True)
    assert emailed is True
    msg = smtp.sent[-1]
    assert msg["To"] == "new@test.dev"
    assert token in msg.get_body(("plain",)).get_content()
    with session_scope() as s:
        assert s.get(Invite, invite_id).email_status == "sent"


def test_invite_email_failure_is_recorded_and_link_still_works(admin, smtp):
    smtp.fail_with = SMTPAuthenticationError(535, b"bad credentials")
    invite_id, token, emailed = _create(admin.id, send=True)
    assert emailed is False
    with session_scope() as s:
        inv = s.get(Invite, invite_id)
        assert inv.email_status == "failed" and "535" in inv.email_error
        assert invites.get_valid_invite(s, token).id == invite_id


def test_accept_invite_creates_user_and_is_single_use(admin):
    _, token, _ = _create(admin.id)
    with session_scope() as s:
        user = invites.accept_invite(s, token, "New Person", "new-pass-123")
        assert user.email == "new@test.dev" and user.role == "user"
    with pytest.raises(invites.InviteError, match="already been used"):
        with session_scope() as s:
            invites.accept_invite(s, token, "Again", "new-pass-123")


def test_expired_and_revoked_and_bogus(admin):
    invite_id, token, _ = _create(admin.id)
    with session_scope() as s:
        s.get(Invite, invite_id).expires_at = utcnow() - timedelta(minutes=1)
    with pytest.raises(invites.InviteError, match="expired"):
        with session_scope() as s:
            invites.get_valid_invite(s, token)

    invite_id2, token2, _ = _create(admin.id, email="other@test.dev")
    with session_scope() as s:
        invites.revoke(s, s.get(Invite, invite_id2), s.get(User, admin.id))
    with pytest.raises(invites.InviteError, match="cancelled"):
        with session_scope() as s:
            invites.get_valid_invite(s, token2)

    with pytest.raises(invites.InviteError, match="not valid"):
        with session_scope() as s:
            invites.get_valid_invite(s, "bogus")


def test_regenerate_invalidates_old_link_and_renews_expiry(admin):
    invite_id, old, _ = _create(admin.id)
    with session_scope() as s:
        inv = s.get(Invite, invite_id)
        inv.expires_at = utcnow() - timedelta(minutes=1)  # expired invites can be renewed
        new = invites.regenerate(s, inv, s.get(User, admin.id))
    with session_scope() as s:
        assert invites.get_valid_invite(s, new).id == invite_id
        with pytest.raises(invites.InviteError):
            invites.get_valid_invite(s, old)


def test_new_invite_revokes_previous_pending_for_same_email(admin):
    first_id, first, _ = _create(admin.id)
    _, second, _ = _create(admin.id)
    with session_scope() as s:
        assert s.get(Invite, first_id).status == "revoked"
        invites.get_valid_invite(s, second)


def test_cannot_invite_existing_user(admin):
    with pytest.raises(ValidationError):
        _create(admin.id, email="admin@test.dev")
