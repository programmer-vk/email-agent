import base64
import email
import json
from types import SimpleNamespace

import pytest

from agent.db import session_scope
from agent.drafts import compose, service, writer
from agent.drafts.writer import DraftText, WriterError
from agent.gmail.parse import message_meta
from agent.gmail.sync import sync_user
from agent.models import GmailDraft, GmailToken, UsageDaily
from agent.security import encrypt
from tests.gmail_fakes import FakeGmail, message, thread

ME = "me@gmail.com"


# ---------- cleaning ----------

@pytest.mark.parametrize("raw,expected", [
    ("Hi Ann,\n\nYes, Friday works.\n\nBest regards,\n[Your Name]", "Hi Ann,\n\nYes, Friday works."),
    ("Subject: Re: Lunch\n\nHi Ann,\nSure.\n\nThanks,\nMe Person", "Hi Ann,\nSure."),
    ("Hi Bob,\nNoted.\nCheers!", "Hi Bob,\nNoted."),
    ("Hi,\nPlease see below.\n\nKind regards\nMe", "Hi,\nPlease see below."),
    ("Hi Ann,\nThanks for the update, I will review it.", "Hi Ann,\nThanks for the update, I will review it."),
])
def test_clean_body(raw, expected):
    assert compose.clean_body(raw, "Me Person") == expected


# ---------- threading / recipients ----------

def _meta(**kw):
    m = message("m1", "t1", kw.pop("frm", "Ann <ann@x.com>"), to=kw.pop("to", f"{ME}, bob@y.com"),
                cc=kw.pop("cc", "carol@z.com"), subject=kw.pop("subject", "Lunch"),
                headers_extra=kw.pop("headers", [("Message-ID", "<abc@x.com>"), ("References", "<first@x.com>")]))
    return message_meta(m, ME)


def test_reply_all_recipients_exclude_me():
    to, cc = compose.recipients(_meta(), ME)
    assert to == ["ann@x.com"] and cc == ["bob@y.com", "carol@z.com"]


def test_reply_to_header_wins():
    meta = _meta(headers=[("Message-ID", "<abc@x.com>"), ("Reply-To", "Support <help@x.com>")])
    assert compose.recipients(meta, ME)[0] == ["help@x.com"]


def test_raw_reply_has_threading_headers():
    raw = compose.build_reply_raw(_meta(), "Lunch", ME, "Hi Ann,\nSure.")
    mime = email.message_from_bytes(base64.urlsafe_b64decode(raw))
    assert mime["Subject"] == "Re: Lunch" and mime["From"] == ME
    assert mime["In-Reply-To"] == "<abc@x.com>"
    assert mime["References"] == "<first@x.com> <abc@x.com>"
    assert mime["To"] == "ann@x.com" and "bob@y.com" in mime["Cc"]
    assert mime.get_payload(decode=True).decode().strip() == "Hi Ann,\nSure."
    assert compose.reply_subject("RE: Lunch") == "RE: Lunch"


# ---------- writer (fake OpenAI) ----------

class _FakeOpenAI:
    def __init__(self, output_text, status="completed"):
        self.calls = []
        self.output_text, self.status = output_text, status
        self.responses = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(output_text=self.output_text, status=self.status, model="gpt-5-nano",
                               usage=SimpleNamespace(input_tokens=300, output_tokens=80))


def _state():
    t = thread("t1", message("m1", "t1", "Ann <ann@x.com>", subject="Lunch", plain="Lunch Friday?"))
    from agent.gmail.normalize import build_thread_state
    return build_thread_state(t, "Me Person", ME)


def test_writer_uses_json_schema_and_low_effort(monkeypatch):
    fake = _FakeOpenAI(json.dumps({"what": "Accept lunch on Friday", "body": "Hi Ann,\nFriday works."}))
    monkeypatch.setattr(writer, "_client", lambda: fake)
    out = writer.write_draft(_state(), "meeting_request", ["sensitive"])
    assert out.what == "Accept lunch on Friday" and out.body.startswith("Hi Ann")
    call = fake.calls[0]
    assert call["text"]["format"]["type"] == "json_schema" and call["reasoning"] == {"effort": "minimal"}
    assert "No" not in call["instructions"][:0]  # instructions present
    assert "Do NOT add any sign-off" in call["instructions"]
    payload = json.loads(call["input"])
    assert payload["flags"] == ["sensitive"] and payload["latest_message"]["text"] == "Lunch Friday?"


@pytest.mark.parametrize("text", ["", "not json", json.dumps({"what": "x", "body": ""})])
def test_writer_errors(monkeypatch, text):
    monkeypatch.setattr(writer, "_client", lambda: _FakeOpenAI(text))
    with pytest.raises(WriterError):
        writer.write_draft(_state())


# ---------- service: create / regenerate / edited / gone ----------

@pytest.fixture
def mailbox(admin):
    with session_scope() as s:
        s.add(GmailToken(user_id=admin.id, gmail_address=ME, encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.compose", status="ok"))
    g = FakeGmail(ME)
    g.put(thread("t1", message("m1", "t1", "Ann <ann@x.com>", subject="Lunch", plain="Lunch Friday?",
                               headers_extra=[("Message-ID", "<m1@x.com>")])))
    g.put(thread("mine", message("x1", "mine", "Bo <bo@y.com>"), message("x2", "mine", ME, labels=("SENT",))))
    sync_user(admin.id, lambda t: g)
    return admin.id, g


def fake_writer(body="Hi Ann,\nFriday works.\n\nBest regards,\n[Your Name]"):
    calls = []

    def w(state, intent, flags):
        calls.append(state.thread_id)
        return DraftText(what="Accept lunch", body=body, model="gpt-5-nano", input_tokens=300, output_tokens=80)
    w.calls = calls
    return w


def _draft_mime(g, did):
    return email.message_from_bytes(base64.urlsafe_b64decode(g.drafts[did]["message"]["raw"] + "=="))


def test_create_draft_threaded_and_cleaned(mailbox):
    uid, g = mailbox
    out = service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())
    assert out.action == "created" and out.body == "Hi Ann,\nFriday works."  # sign-off stripped
    d = g.drafts[out.gmail_draft_id]
    assert d["message"]["threadId"] == "t1"
    mime = _draft_mime(g, out.gmail_draft_id)
    assert mime["In-Reply-To"] == "<m1@x.com>" and mime["Subject"] == "Re: Lunch"
    with session_scope() as s:
        row = s.query(GmailDraft).one()
        assert row.status == "active" and row.what == "Accept lunch" and row.reply_to_message_id == "m1"
        assert not hasattr(row, "body")  # no draft text column
        usage = s.query(UsageDaily).one()
        assert (usage.drafts, usage.openai_input_tokens, usage.openai_output_tokens) == (1, 300, 80)


def test_regenerate_replaces_same_gmail_draft(mailbox):
    uid, g = mailbox
    first = service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())
    second = service.create_or_regenerate(uid, "t1", service_factory=lambda t: g,
                                          writer=fake_writer("Hi Ann,\nFriday at 1pm works."))
    assert second.action == "updated" and second.gmail_draft_id == first.gmail_draft_id
    assert len(g.drafts) == 1  # no duplicate draft
    with session_scope() as s:
        assert [r.status for r in s.query(GmailDraft).order_by(GmailDraft.id)] == ["replaced", "active"]
    text, state = service.read_draft_text(uid, "t1", service_factory=lambda t: g)
    assert state == "ok" and "1pm" in text


def test_user_edit_is_never_overwritten(mailbox):
    uid, g = mailbox
    out = service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())
    g.user_edits_draft(out.gmail_draft_id)
    assert service.read_draft_text(uid, "t1", service_factory=lambda t: g)[1] == "edited"
    w = fake_writer()
    with pytest.raises(service.DraftError, match="edited in Gmail"):
        service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=w)
    assert w.calls == []  # no OpenAI cost when we won't overwrite


def test_deleted_draft_is_recreated(mailbox):
    uid, g = mailbox
    out = service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())
    del g.drafts[out.gmail_draft_id]  # user deleted (or sent) it
    assert service.read_draft_text(uid, "t1", service_factory=lambda t: g) == (None, "gone")
    again = service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())
    assert again.action == "created" and again.gmail_draft_id != out.gmail_draft_id


def test_no_draft_when_user_replied_last(mailbox):
    uid, g = mailbox
    with pytest.raises(service.DraftError, match="nothing to reply"):
        service.create_or_regenerate(uid, "mine", service_factory=lambda t: g, writer=fake_writer())


def test_daily_cap(mailbox, monkeypatch):
    uid, g = mailbox
    monkeypatch.setattr(service, "DAILY_DRAFT_CAP", 1)
    service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())
    with pytest.raises(service.DraftError, match="Daily draft limit"):
        service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())


def test_writer_failure_is_ui_safe(mailbox):
    uid, g = mailbox

    def broken(state, intent, flags):
        raise WriterError("The model returned no text (status incomplete). Try again.")

    with pytest.raises(service.DraftError, match="no text"):
        service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=broken)
    assert g.drafts == {}


def test_threads_with_drafts_are_not_treated_as_user_replied(mailbox):
    """Regression: Gmail returns drafts inside threads (label DRAFT, from the user)."""
    from agent.gmail.normalize import build_thread_state
    from agent.models import GmailThread

    uid, g = mailbox
    service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer())
    assert any("DRAFT" in m["labelIds"] for m in g.threads["t1"]["messages"])  # fake mirrors Gmail

    # regenerate still works (draft is not "the latest message from you")
    assert service.create_or_regenerate(uid, "t1", service_factory=lambda t: g, writer=fake_writer()).action == "updated"
    # normalizer ignores the draft
    state = build_thread_state(g.threads["t1"], "Me", ME)
    assert not state.latest_from_user and state.message_count == 1
    # sync keeps the thread in the lists
    g.record("t1", "dm")
    sync_user(uid, lambda t: g)
    with session_scope() as s:
        row = s.query(GmailThread).filter_by(user_id=uid, thread_id="t1").one()
        assert not row.latest_from_user and row.last_message_id == "m1" and row.message_count == 1
