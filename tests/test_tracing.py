from agent import tracing
from agent.gmail import sync as sync_mod
from agent.gmail.sync import SyncResult


def test_disabled_by_default_in_tests():
    assert tracing.enabled() is False
    assert tracing.client() is None

    def f(x):
        return x

    assert tracing.traceable(name="x")(f) is f  # no-op decorator
    sentinel = object()
    assert tracing.wrap_openai(sentinel) is sentinel


def test_enabled_needs_flag_and_key(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    assert tracing.enabled() is False
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_test")
    assert tracing.enabled() is True


def test_redact_hides_content_keeps_structure():
    state = {
        "thread_id": "t1",
        "subject": "Salary revision",
        "user": {"name": "Me", "email": "me@gmail.com"},
        "latest_message": {"from": "Boss <b@x.com>", "date": "2026-11-26 10:00 UTC", "text": "Your new salary is…"},
        "participants": ["b@x.com"],
        "signals": {"list_unsubscribe": False},
        "message_count": 2,
        "answers": {"urgency": {"score": 2.7, "confidence": 0.68}},
    }
    out = tracing.redact(state)
    assert out["thread_id"] == "t1" and out["message_count"] == 2
    assert out["subject"] == "[redacted 15 chars]"
    assert out["latest_message"]["text"].startswith("[redacted")
    assert out["latest_message"]["date"] == "2026-11-26 10:00 UTC"  # non-content kept
    assert out["user"]["email"].startswith("[redacted")
    assert out["participants"] == ["[redacted 7 chars]"]
    assert out["answers"]["urgency"]["score"] == 2.7  # JEV scores stay visible
    assert tracing.redact(b"\x89PNG") == "[4 bytes]"


def test_hide_content_default_true(monkeypatch):
    monkeypatch.delenv("LANGSMITH_HIDE_CONTENT", raising=False)
    assert tracing.hide_content() is True
    monkeypatch.setenv("LANGSMITH_HIDE_CONTENT", "false")
    assert tracing.hide_content() is False


def test_trace_processors_drop_clients_and_serialize_results():
    inputs = {"service": object(), "service_factory": print, "result": SyncResult(1), "user_id": 1, "thread_id": "t"}
    assert sync_mod._trace_inputs(inputs) == {"user_id": 1, "thread_id": "t"}
    out = sync_mod._trace_result(SyncResult(user_id=1, mode="full", new=3))
    assert out["mode"] == "full" and out["new"] == 3
    assert sync_mod._trace_result("new") == {"output": "new"}
