"""Smoke tests for the Streamlit UI using Streamlit's AppTest."""

from pathlib import Path

from streamlit.testing.v1 import AppTest

from agent.db import session_scope
from agent.models import User
from agent.services import invites

APP = str(Path(__file__).resolve().parents[1] / "ui" / "app.py")


def _app() -> AppTest:
    return AppTest.from_file(APP, default_timeout=30)


def _texts(at) -> str:
    parts = [m.value for m in at.markdown] + [t.value for t in at.title]
    parts += [e.value for e in at.error] + [s.value for s in at.success] + [c.value for c in at.caption]
    parts += [w.value for w in at.warning] + [i.value for i in at.info]
    return "\n".join(str(p) for p in parts)


def _sign_in(at, email, password):
    at.text_input[0].input(email)
    at.text_input[1].input(password)
    at.button[0].click()
    return at.run()


def test_login_page_shown_when_signed_out(admin):
    at = _app().run()
    assert not at.exception
    assert "InboxPilot AI" in _texts(at)
    assert "Invite-only" in _texts(at)


def test_bad_password_shows_error(admin):
    at = _sign_in(_app().run(), "admin@test.dev", "wrong-pass")
    assert "Invalid email or password." in _texts(at)


def test_admin_signs_in_and_sees_dashboard(admin):
    at = _sign_in(_app().run(), "admin@test.dev", "admin-pass-1")
    assert not at.exception
    text = _texts(at)
    assert "Inbox" in text
    assert "Gmail not connected" in text


def test_inbox_lists_and_actions(admin, monkeypatch):
    """Classified threads appear in the right tab; Done moves one to Handled."""
    from agent.classify import pipeline
    from agent.gmail.sync import sync_user
    from agent.models import GmailToken
    from agent.security import encrypt
    from tests.gmail_fakes import FakeGmail, message, thread
    from tests.test_classify_pipeline import fake_jev

    with session_scope() as s:
        s.add(GmailToken(user_id=admin.id, gmail_address="me@gmail.com", encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.readonly", status="ok"))
    g = FakeGmail("me@gmail.com", page_size=50)
    g.put(thread("urgent", message("u1", "urgent", "Boss <boss@co.com>", subject="Server down")))
    g.put(thread("today", message("q1", "today", "Ann <ann@x.com>", subject="Quick question")))
    sync_user(admin.id, lambda t: g)
    pipeline.classify_user(admin.id, service_factory=lambda t: g, ask=fake_jev([]))

    at = _sign_in(_app().run(), "admin@test.dev", "admin-pass-1")
    assert not at.exception
    labels = [t.label for t in at.tabs]
    assert labels[0].endswith("(1)") and labels[1].endswith("(1)") and labels[3].endswith("(0)")
    text = _texts(at)
    assert "Server down" in text and "Quick question" in text

    done = next(b for b in at.button if b.label == "✔ Done")
    done.click()
    at.run()
    assert not at.exception
    assert [t.label for t in at.tabs][3].endswith("(1)")


def test_invite_link_flow_creates_account(admin):
    with session_scope() as s:
        _, token = invites.create_invite(s, "newbie@test.dev", s.get(User, admin.id))

    at = _app()
    at.query_params["invite"] = token
    at.run()
    assert "newbie@test.dev" in _texts(at)

    at.text_input[0].input("Newbie")
    at.text_input[1].input("newbie-pass-1")
    at.text_input[2].input("newbie-pass-1")
    at.button[0].click()
    at.run()
    assert not at.exception
    assert "My Settings" in _texts(at)  # sent straight to Connect Gmail
    with session_scope() as s:
        assert s.query(User).filter_by(email="newbie@test.dev").one().role == "user"


def test_bad_invite_link(admin):
    at = _app()
    at.query_params["invite"] = "bogus"
    at.run()
    assert "not valid" in _texts(at)
