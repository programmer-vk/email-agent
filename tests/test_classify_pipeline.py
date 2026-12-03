import json

import pytest
from sqlalchemy import select

from agent.classify import pipeline
from agent.classify.evaluate import evaluate, load_examples, severity, tune
from agent.classify.policy import Thresholds
from agent.db import session_scope
from agent.gmail.sync import sync_user
from agent.models import GmailThread, GmailToken, JevResult, ThreadDecision, UsageDaily
from agent.security import encrypt
from agent.services import app_settings, labels
from tests.gmail_fakes import FakeGmail, message, thread
from tests.test_policy import answers


@pytest.fixture
def inbox(admin):
    with session_scope() as s:
        s.add(GmailToken(user_id=admin.id, gmail_address="me@gmail.com", encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.readonly", status="ok"))
    g = FakeGmail("me@gmail.com", page_size=50)
    g.put(thread("urgent", message("u1", "urgent", "Boss <boss@co.com>", subject="Server down", plain="URGENT")))
    g.put(thread("today", message("q1", "today", "Ann <ann@x.com>", subject="Question", plain="Quick question")))
    g.put(thread("news", message("n1", "news", "news@noreply.shop.com", subject="Weekly deals", plain="Sale",
                                 headers_extra=[("List-Unsubscribe", "<mailto:u@shop.com>")])))
    g.put(thread("mine",
                 message("m1", "mine", "Dee <dee@w.com>", subject="Hi"),
                 message("m2", "mine", "Me <me@gmail.com>", labels=("SENT",), plain="Answered")))
    sync_user(admin.id, lambda token: g)
    return admin.id, g


def fake_jev(calls):
    """Answers keyed by subject words; records which threads reached JEV."""
    def ask(state):
        calls.append(state.thread_id)
        if state.thread_id == "urgent":
            a = answers(urgency=(0.0, 0.0, 0.2, 0.8), intent="action_request")
        else:
            a = answers()
        a.raw = {"answers": {"needs_reply": {"type": "noul", "noul": a.nouls["needs_reply"]}}, "model": "jev-test",
                 "usage": {"input_tokens": 100, "output_tokens": 20}}
        a.input_tokens, a.output_tokens = 100, 20
        return a, 5
    return ask


def _decisions(uid):
    with session_scope() as s:
        return {d.thread_id: d for d in s.scalars(select(ThreadDecision).where(ThreadDecision.user_id == uid))}


def test_classify_routes_rules_skip_and_jev(inbox):
    uid, g = inbox
    calls = []
    result = pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev(calls))
    assert result.classified == 4 and result.jev_calls == 2 and result.rule_hits == 1
    assert sorted(calls) == ["today", "urgent"]  # newsletter + own reply never reach JEV
    d = _decisions(uid)
    assert d["urgent"].bucket == "now" and d["urgent"].jev_result_id
    assert d["today"].bucket == "today"
    assert d["news"].bucket == "dnr" and d["news"].source == "rule"
    assert d["mine"].bucket == "skip"
    with session_scope() as s:
        assert all(t.processed_message_id == t.last_message_id for t in s.scalars(select(GmailThread)))
        usage = s.scalars(select(UsageDaily)).one()
        assert (usage.jev_calls, usage.jev_input_tokens, usage.jev_output_tokens) == (2, 200, 40)
        assert s.query(JevResult).count() == 2


def test_only_new_messages_are_reclassified(inbox):
    uid, g = inbox
    pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev([]))
    calls = []
    assert pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev(calls)).classified == 0

    g.threads["today"]["messages"].append(message("q2", "today", "Ann <ann@x.com>", plain="Any update?"))
    g.record("today", "q2")
    sync_user(uid, lambda t: g)
    result = pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev(calls))
    assert result.classified == 1 and calls == ["today"]
    assert pipeline.current_decisions(uid)["today"].message_id == "q2"


def test_jev_failure_falls_back_to_today_for_review(inbox):
    uid, g = inbox

    def broken(state):
        raise TimeoutError("jev timeout")

    result = pipeline.classify_user(uid, service_factory=lambda t: g, ask=broken)
    d = _decisions(uid)
    assert d["urgent"].bucket == "today" and d["urgent"].source == "fallback" and "review" in d["urgent"].flags
    assert result.fallbacks == 2 and result.errors


def test_daily_cap(inbox, monkeypatch):
    uid, g = inbox
    monkeypatch.setattr(pipeline, "DAILY_JEV_CAP", 0)
    calls = []
    pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev(calls))
    assert calls == []
    assert _decisions(uid)["urgent"].reason_code == "fallback_daily_cap"


def test_admin_thresholds_are_used(inbox):
    uid, g = inbox
    with session_scope() as s:
        app_settings.put(s, app_settings.POLICY_THRESHOLDS, {"now_p_urgent": 0.95})
    pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev([]))
    assert _decisions(uid)["urgent"].bucket == "today"  # 0.8 < 0.95


# ---------- evaluation / tuning ----------

def test_severity():
    assert severity("now", "dnr") == "critical" and severity("today", "dnr") == "critical"
    assert severity("now", "today") == "late"
    assert severity("dnr", "today") == "safe" and severity("today", "now") == "safe"
    assert severity("today", "today") == "ok"


def _store_answers(uid, thread_id, a):
    """Replace the stored raw JEV answers so offline re-decisions use realistic data."""
    raw = {
        "model": "jev-test",
        "answers": {
            **{k: {"type": "noul", "noul": v} for k, v in a.nouls.items()},
            "intent": {"type": "choice", "choice": a.intent, "probabilities": a.intent_probs,
                       "confidence": a.intent_confidence},
            "urgency": {"type": "score", "score": a.urgency_score,
                        "probabilities": {str(k): v for k, v in a.urgency_probs.items()}, "confidence": 0.6},
        },
    }
    with session_scope() as s:
        d = s.scalar(select(ThreadDecision).where(ThreadDecision.user_id == uid, ThreadDecision.thread_id == thread_id))
        s.get(JevResult, d.jev_result_id).raw_json = json.dumps(raw)


def test_evaluate_and_tune(inbox):
    uid, g = inbox
    pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev([]))
    # "urgent" has P(top)=0.55: below default 0.6 → predicted today, but the user says now.
    _store_answers(uid, "urgent", answers(urgency=(0.0, 0.05, 0.4, 0.55)))
    _store_answers(uid, "today", answers(urgency=(0.1, 0.5, 0.3, 0.1)))
    with session_scope() as s:
        labels.set_label(s, uid, "urgent", "u1", "now")
        labels.set_label(s, uid, "today", "q1", "today")
        labels.set_label(s, uid, "news", "n1", "dnr")

    examples = load_examples(uid)
    assert len(examples) == 3
    rep = evaluate(examples, Thresholds())
    assert (rep.correct, rep.late, rep.critical) == (2, 1, 0)

    best, best_rep = tune(examples, Thresholds())
    assert best_rep.correct == 3 and best_rep.late == 0
    assert best.now_p_urgent <= 0.55
