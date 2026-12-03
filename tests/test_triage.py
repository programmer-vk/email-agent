import pytest

from agent.classify import pipeline
from agent.db import session_scope
from agent.gmail.sync import sync_user
from agent.models import Label
from agent.services import triage
from tests.gmail_fakes import message
from tests.test_classify_pipeline import fake_jev, inbox  # noqa: F401  (fixture)


@pytest.fixture
def classified(inbox):  # noqa: F811
    uid, g = inbox
    pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev([]))
    return uid, g


def _items(uid):
    with session_scope() as s:
        return {i.thread_id: i for i in triage.list_items(s, uid)}


def test_items_reflect_decisions_and_hide_own_replies(classified):
    uid, _ = classified
    items = _items(uid)
    assert set(items) == {"urgent", "today", "news"}  # "mine" (user replied last) hidden
    assert items["urgent"].bucket == "now" and items["today"].bucket == "today" and items["news"].bucket == "dnr"
    assert all(i.status == "open" and not i.moved for i in items.values())


def test_move_overrides_and_saves_label(classified):
    uid, _ = classified
    with session_scope() as s:
        triage.move(s, uid, "news", "today")
    item = _items(uid)["news"]
    assert item.bucket == "today" and item.agent_bucket == "dnr" and item.moved
    with session_scope() as s:
        assert s.query(Label).filter_by(user_id=uid, message_id="n1").one().bucket == "today"


def test_status_done_dismiss_reviewed_and_reopen(classified):
    uid, _ = classified
    with session_scope() as s:
        triage.set_status(s, uid, "urgent", "done")
        triage.set_status(s, uid, "today", "dismissed")
        triage.set_status(s, uid, "news", "reviewed")
    items = _items(uid)
    assert (items["urgent"].status, items["today"].status, items["news"].status) == ("done", "dismissed", "reviewed")
    with session_scope() as s:
        assert s.query(Label).filter_by(user_id=uid, message_id="n1").one().bucket == "dnr"  # reviewed = agreed
        triage.set_status(s, uid, "urgent", "open")
    assert _items(uid)["urgent"].status == "open"


def test_new_message_reopens_and_clears_override(classified):
    uid, g = classified
    with session_scope() as s:
        triage.move(s, uid, "today", "dnr")
        triage.set_status(s, uid, "today", "done")
    g.threads["today"]["messages"].append(message("q2", "today", "Ann <ann@x.com>", plain="Following up!"))
    g.record("today", "q2")
    sync_user(uid, lambda t: g)

    item = _items(uid)["today"]
    assert item.status == "open" and not item.moved and item.stale  # back, waiting for re-classification
    pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev([]))
    item = _items(uid)["today"]
    assert not item.stale and item.bucket == "today"


def test_bad_inputs(classified):
    uid, _ = classified
    with session_scope() as s:
        with pytest.raises(triage.TriageError):
            triage.move(s, uid, "today", "later")
        with pytest.raises(triage.TriageError):
            triage.set_status(s, uid, "nope", "done")


def test_users_see_only_their_threads(classified):
    from agent.services import auth

    with session_scope() as s:
        other = auth.create_user(s, "other@test.dev", "Other", "other-pass-1")
        assert triage.list_items(s, other.id) == []
