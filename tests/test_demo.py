"""Public demo: private fictional inbox, no paid APIs, skipped by the worker, cleaned up."""

from datetime import timedelta

from sqlalchemy import select

from agent import demo, worker
from agent.db import session_scope, utcnow
from agent.drafts import service as drafts
from agent.gmail.client import build_service
from agent.gmail.sync import sync_user
from agent.classify.pipeline import classify_user
from agent.models import ROLE_DEMO, GmailToken, User
from agent.services import triage, users
from tests.test_ui import _app, _texts


def _buckets(uid):
    with session_scope() as s:
        return {i.thread_id: i.bucket for i in triage.list_items(s, uid)}


def test_disabled_by_default(monkeypatch):
    assert demo.enabled() is False
    monkeypatch.setenv("DEMO_ENABLED", "true")
    assert demo.enabled() is True


def test_demo_inbox_sorted_and_drafted_without_paid_apis(admin):
    uid = demo.create_demo_user()  # JEV/OpenAI keys are blank in tests: a real call would fail
    assert demo.is_demo_user(uid) and not demo.is_demo_user(admin.id)
    b = _buckets(uid)
    assert b["outage"] == b["contract"] == "now"
    assert {b[t] for t in ("q3", "meeting", "invoice", "thanks")} == {"today"}
    assert {b[t] for t in ("digest", "ci", "seo")} == {"dnr"}
    assert set(drafts.active_drafts(uid)) == {"q3", "meeting"}
    text, state = drafts.read_draft_text(uid, "q3")
    assert state == "ok" and "Q3 report" in text


def test_simulated_email_flows_through_the_pipeline(admin):
    uid = demo.create_demo_user()
    assert demo.simulate_new_email(uid).startswith("Suspicious login")
    sync_user(uid)
    classify_user(uid)
    assert _buckets(uid)["security"] == "now"
    assert demo.simulate_new_email(uid).startswith("Lunch")
    demo.simulate_new_email(uid)
    assert demo.simulate_new_email(uid) is None  # script exhausted


def test_worker_admin_list_and_gmail_never_touch_demo_users(admin):
    uid = demo.create_demo_user()
    assert uid not in worker._active_user_ids()
    with session_scope() as s:
        assert all(u.role != ROLE_DEMO for u in users.list_users(s))
        token = s.scalar(select(GmailToken).where(GmailToken.user_id == uid))
        assert build_service(token) is demo.mailbox(token)  # fake mailbox, never Google


def test_cleanup_removes_expired_and_over_cap(admin, monkeypatch):
    old = demo.create_demo_user()
    with session_scope() as s:
        user = s.get(User, old)
        user.created_at = utcnow() - demo.TTL - timedelta(minutes=1)
        old_email, old_gmail = user.email, user.gmail.gmail_address
    demo.create_demo_user()  # create also cleans up (SQLite may reuse the freed id)
    with session_scope() as s:
        assert s.scalar(select(User).where(User.email == old_email)) is None
        assert s.scalar(select(GmailToken).where(GmailToken.gmail_address == old_gmail)) is None  # cascaded
        assert s.get(User, admin.id) is not None
    assert old_gmail not in demo._mailboxes
    monkeypatch.setattr(demo, "MAX_USERS", 2)
    emails = []
    for _ in range(3):
        uid = demo.create_demo_user()
        with session_scope() as s:
            emails.append(s.get(User, uid).email)
    with session_scope() as s:
        left = set(s.scalars(select(User.email).where(User.role == ROLE_DEMO)))
    assert left == set(emails[-2:])


def test_login_page_offers_demo_and_opens_inbox(admin, monkeypatch):
    monkeypatch.setenv("DEMO_ENABLED", "true")
    at = _app().run()
    assert "Just looking?" in _texts(at)
    next(b for b in at.button if b.label == "Try the live demo").click()
    at = at.run()
    assert not at.exception
    assert "Demo inbox" in _texts(at) and "Respond Now (2)" in " ".join(t.label for t in at.tabs)
