import pytest
from sqlalchemy import select

from agent.db import session_scope
from agent.gmail import sync as sync_mod
from agent.gmail.client import GmailAuthError
from agent.gmail.sync import SyncBusy, sync_all, sync_user, thread_state_for
from agent.models import GmailMessage, GmailThread, GmailToken, SyncState
from agent.security import encrypt
from agent.services import auth
from tests.gmail_fakes import FakeGmail, attachment_part, make_pdf, message, thread


def _connect(user_id: int, address: str) -> None:
    with session_scope() as s:
        s.add(GmailToken(user_id=user_id, gmail_address=address, encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.readonly", status="ok"))


@pytest.fixture
def setup(admin):
    _connect(admin.id, "me@gmail.com")
    g = FakeGmail("me@gmail.com")
    g.put(thread("t1", message("a1", "t1", "Ann <ann@x.com>", subject="Lunch?")))
    g.put(thread("t2", message("b1", "t2", "Bob <bob@y.com>", subject="Report",
                               parts_extra=[attachment_part("r.pdf", "application/pdf", "att", 50)])))
    g.put(thread("t3", message("c1", "t3", "Cy <cy@z.com>", subject="Old", labels=("CATEGORY_UPDATES",))))  # archived
    g.put(thread("t4",
                 message("d1", "t4", "Dee <dee@w.com>", subject="Question"),
                 message("d2", "t4", "Me <me@gmail.com>", labels=("SENT",), plain="Answered")))
    return admin.id, g


def _threads(user_id):
    with session_scope() as s:
        return {t.thread_id: t for t in s.scalars(select(GmailThread).where(GmailThread.user_id == user_id))}


def test_full_sync_indexes_inbox_only(setup):
    uid, g = setup
    result = sync_user(uid, lambda token: g)
    assert result.mode == "full" and result.new == 3  # t1, t2, t4 (t3 not in inbox)
    rows = _threads(uid)
    assert set(rows) == {"t1", "t2", "t4"}
    assert rows["t1"].subject == "Lunch?" and rows["t1"].last_sender_email == "ann@x.com"
    assert rows["t2"].has_attachments
    assert rows["t4"].latest_from_user and rows["t4"].message_count == 2
    with session_scope() as s:
        assert s.get(SyncState, uid).last_history_id == "100"
        assert s.query(GmailMessage).filter_by(user_id=uid).count() == 4
        assert s.get(SyncState, uid).lease_until is None


def test_incremental_fetches_only_changed_threads(setup):
    uid, g = setup
    sync_user(uid, lambda token: g)
    g.fetched.clear()

    t1 = g.threads["t1"]
    t1["messages"].append(message("a2", "t1", "Ann <ann@x.com>", subject="Re: Lunch?", plain="Friday?"))
    g.record("t1", "a2")
    g.put(thread("t5", message("e1", "t5", "Eve <eve@v.com>", subject="New one")))
    g.record("t5", "e1")

    result = sync_user(uid, lambda token: g)
    assert result.mode == "incremental"
    assert (result.new, result.updated) == (1, 1)
    assert sorted(g.fetched) == ["t1", "t5"]  # untouched threads not re-fetched
    rows = _threads(uid)
    assert rows["t1"].last_message_id == "a2" and rows["t1"].message_count == 2
    with session_scope() as s:
        assert s.get(SyncState, uid).last_history_id == "102"


def test_archived_and_deleted_threads(setup):
    uid, g = setup
    sync_user(uid, lambda token: g)
    g.threads["t1"]["messages"][0]["labelIds"] = ["CATEGORY_PERSONAL"]  # archived
    g.record("t1", "a1", key="labelsRemoved")
    del g.threads["t2"]  # deleted
    g.record("t2", "b1", key="messagesDeleted")

    result = sync_user(uid, lambda token: g)
    assert result.updated == 1 and result.removed == 1
    rows = _threads(uid)
    assert rows["t1"].in_inbox is False
    assert "t2" not in rows


def test_expired_history_falls_back_to_full(setup):
    uid, g = setup
    sync_user(uid, lambda token: g)
    g.history_expired = True
    assert sync_user(uid, lambda token: g).mode == "full"


def test_refresh_error_marks_gmail_expired(setup):
    uid, g = setup
    g.refresh_error = True
    with pytest.raises(GmailAuthError, match="Reconnect Gmail"):
        sync_user(uid, lambda token: g)
    with session_scope() as s:
        assert s.query(GmailToken).filter_by(user_id=uid).one().status == "expired"
        state = s.get(SyncState, uid)
        assert "Reconnect" in state.last_error and state.lease_until is None
    with pytest.raises(GmailAuthError):  # further syncs refuse until reconnect
        sync_user(uid, lambda token: g)


def test_not_connected(admin):
    with pytest.raises(GmailAuthError, match="not connected"):
        sync_user(admin.id, lambda token: None)


def test_lease_blocks_concurrent_sync(setup):
    uid, g = setup
    assert sync_mod._acquire_lease(uid)
    with pytest.raises(SyncBusy):
        sync_user(uid, lambda token: g)


def test_two_users_are_isolated(setup):
    uid, g = setup
    with session_scope() as s:
        other = auth.create_user(s, "other@test.dev", "Other", "other-pass-1")
    _connect(other.id, "other@gmail.com")
    g2 = FakeGmail("other@gmail.com", history_id=500)
    g2.put(thread("t1", message("z1", "t1", "Zed <zed@q.com>", subject="Same thread id, other user")))

    fakes = {"me@gmail.com": g, "other@gmail.com": g2}
    results = dict(sync_all(lambda token: fakes[token.gmail_address]))
    assert results[uid].new == 3 and results[other.id].new == 1
    assert _threads(other.id)["t1"].subject == "Same thread id, other user"
    assert _threads(uid)["t1"].subject == "Lunch?"


def test_thread_state_for_reads_attachment(setup):
    uid, g = setup
    g.attachments[("b1", "att")] = make_pdf("Quarterly numbers")
    state = thread_state_for(uid, "t2", lambda token: g)
    assert state.attachments[0]["text_excerpt"] == "Quarterly numbers"
    assert state.user["email"] == "me@gmail.com"


# ---------- retry helper ----------

def _http_error(status, reason):
    import json

    import httplib2
    from googleapiclient.errors import HttpError

    content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode()
    return HttpError(httplib2.Response({"status": status}), content)


class _Flaky:
    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    def execute(self, num_retries=0):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"ok": True}


def test_execute_retries_rate_limits(monkeypatch):
    from agent.gmail import client

    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    req = _Flaky([_http_error(403, "rateLimitExceeded"), _http_error(429, ""), _http_error(503, "")])
    assert client.execute(req) == {"ok": True} and req.calls == 4


def test_execute_does_not_retry_permission_errors(monkeypatch):
    from googleapiclient.errors import HttpError

    from agent.gmail import client

    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    req = _Flaky([_http_error(403, "insufficientPermissions")])
    with pytest.raises(HttpError) as info:
        client.execute(req)
    assert info.value.resp.status == 403
    assert req.calls == 1
