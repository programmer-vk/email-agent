"""Gmail push (Pub/Sub pull): watch renewal, pull → immediate sync, safety poll."""

import base64
import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from agent import automation, worker
from agent.automation import AutomationSettings
from agent.db import session_scope, utcnow
from agent.gmail import push
from agent.models import GmailThread, GmailToken, SyncState
from agent.security import encrypt
from tests.gmail_fakes import FakeGmail, message, thread
from tests.test_classify_pipeline import fake_jev
from tests.test_drafts import fake_writer

ME = "Me@Gmail.com"
TOPIC = "projects/p/topics/gmail-push"
SUB = "projects/p/subscriptions/gmail-push-sub"


class FakeResp:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class FakePubSub:
    """Stands in for the AuthorizedSession used by push.pull()."""

    def __init__(self):
        self.queue: list[dict] = []
        self.acked: list[str] = []
        self.calls: list[str] = []

    def publish(self, address: str, history_id: int = 1):
        data = base64.b64encode(json.dumps({"emailAddress": address, "historyId": history_id}).encode()).decode()
        self.queue.append({"ackId": f"a{len(self.queue) + len(self.acked)}", "message": {"data": data}})

    def post(self, url, json=None, timeout=None):
        self.calls.append(url)
        if url.endswith(":pull"):
            out, self.queue = self.queue, []
            return FakeResp({"receivedMessages": out} if out else {})
        self.acked += json["ackIds"]
        return FakeResp({})


@pytest.fixture
def pushenv(monkeypatch, admin):
    monkeypatch.setenv("GMAIL_PUBSUB_TOPIC", TOPIC)
    monkeypatch.setenv("GMAIL_PUBSUB_SUBSCRIPTION", SUB)
    with session_scope() as s:
        s.add(GmailToken(user_id=admin.id, gmail_address=ME.lower(), encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.compose", status="ok"))
        automation.save_settings(s, AutomationSettings(mode="live", max_age_hours=24 * 365 * 10))
    g = FakeGmail(ME.lower(), page_size=50)
    g.watch_expiration_ms = int((utcnow() + timedelta(days=7)).timestamp() * 1000)
    return admin.id, g, FakePubSub()


def _deps(g, ps):
    return {"service_factory": lambda t: g, "ask": fake_jev([]), "writer": fake_writer(), "pubsub": ps}


def _state(uid) -> SyncState:
    with session_scope() as s:
        st = s.get(SyncState, uid)
        s.expunge(st)
        return st


def test_disabled_without_config(admin):
    assert push.enabled() is False
    assert push.pull(FakePubSub()) == set()
    assert push.ensure_watch(admin.id) is False


def test_watch_started_once_then_renewed_near_expiry(pushenv):
    uid, g, _ = pushenv
    assert push.ensure_watch(uid, lambda t: g) is True
    assert g.watches == [{"topicName": TOPIC, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"}]
    assert push.watch_active(uid)
    assert push.ensure_watch(uid, lambda t: g) is False  # still valid for ~7 days
    assert push.ensure_watch(uid, lambda t: g, now=utcnow() + timedelta(days=6, hours=1)) is True  # < 1 day left
    assert len(g.watches) == 2


def test_watch_failure_is_recorded_and_retried_later(pushenv):
    uid, g, _ = pushenv
    g.watch_error = True
    push.ensure_watch(uid, lambda t: g)
    st = _state(uid)
    assert st.watch_error and not push.watch_active(uid)
    assert push.ensure_watch(uid, lambda t: g) is False  # waits before retrying
    g.watch_error = False
    assert push.ensure_watch(uid, lambda t: g, now=utcnow() + timedelta(minutes=31)) is True
    assert push.watch_active(uid) and _state(uid).watch_error is None


def test_pull_flags_user_and_acks_everything(pushenv):
    uid, _, ps = pushenv
    ps.publish(ME)  # address case differs from the stored one
    ps.publish("stranger@gmail.com")  # not ours: acked and ignored
    assert push.pull(ps) == {uid}
    assert ps.acked == ["a0", "a1"]
    assert push.take_pending(uid) is True
    assert push.take_pending(uid) is False  # flag cleared
    assert push.pull(ps) == set()  # empty queue: no ack call
    assert sum(c.endswith(":acknowledge") for c in ps.calls) == 1


def test_worker_syncs_immediately_on_push_otherwise_waits_for_safety_poll(pushenv):
    uid, g, ps = pushenv
    deps = _deps(g, ps)
    g.put(thread("t1", message("m1", "t1", "Ann <ann@x.com>", subject="First")))
    stats = worker.tick(**deps)  # first tick: starts the watch + initial sync
    assert g.watches and stats["synced"] == 1

    g.put(thread("t2", message("m2", "t2", "Bob <bob@x.com>", subject="Second")))
    g.record("t2", "m2")
    assert worker.tick(**deps)["synced"] == 0  # live poll is 60 s, but with push we wait for the push/safety poll

    ps.publish(ME)
    stats = worker.tick(**deps)
    assert stats["pushed"] == 1 and stats["synced"] == 1
    with session_scope() as s:
        assert {t.thread_id for t in s.scalars(select(GmailThread))} == {"t1", "t2"}

    with session_scope() as s:  # safety poll: no push for 10+ minutes → sync anyway
        s.get(SyncState, uid).last_sync_at = utcnow() - timedelta(minutes=11)
    assert worker.tick(**deps)["synced"] == 1


def test_reconnect_resets_watch(pushenv):
    uid, g, _ = pushenv
    push.ensure_watch(uid, lambda t: g)
    with session_scope() as s:  # what finish_connect does for a new connection
        st = s.get(SyncState, uid)
        st.watch_expires_at = None
    assert push.ensure_watch(uid, lambda t: g) is True
