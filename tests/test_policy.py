import pytest

from agent.classify.jev import JevAnswers
from agent.classify.policy import Thresholds, decide, fallback, prescreen, skip_decision


def answers(needs_reply=0.9, automated=0.05, intent="question", intent_prob=0.8, urgency=(0.1, 0.6, 0.2, 0.1),
            sensitive=0.1, simple=0.3, attachment=0.1, fits=0.9, confidence=0.7):
    probs = {i: p for i, p in enumerate(urgency)}
    return JevAnswers(
        nouls={"needs_reply": needs_reply, "is_automated": automated, "sensitive": sensitive,
               "simple_reply_ok": simple, "needs_attachment": attachment, "intent_fits": fits},
        intent=intent, intent_probs={intent: intent_prob}, intent_confidence=confidence,
        urgency_score=sum(i * p for i, p in probs.items()), urgency_probs=probs, urgency_confidence=0.6,
    )


def test_automated_goes_to_dnr():
    d = decide(answers(automated=0.9))
    assert (d.bucket, d.reason_code) == ("dnr", "automated")


def test_promo_intent_goes_to_dnr():
    assert decide(answers(intent="sales_pitch", intent_prob=0.8)).reason_code == "promo_intent"


def test_no_reply_and_unsure():
    assert decide(answers(needs_reply=0.1)).reason_code == "no_reply_needed"
    d = decide(answers(needs_reply=0.5))
    assert d.reason_code == "unsure_reply" and "review" in d.flags and d.bucket == "dnr"


def test_urgent_goes_to_now_else_today():
    d = decide(answers(urgency=(0.0, 0.0, 0.3, 0.7)))
    assert d.bucket == "now" and "right now" in d.why
    assert decide(answers(urgency=(0.0, 0.2, 0.6, 0.2))).bucket == "today"


def test_thank_you_always_gets_a_draft():
    d = decide(answers(intent="thank_you", intent_prob=0.9, needs_reply=0.1))
    assert (d.bucket, d.reason_code) == ("today", "always_reply_intent")
    # ...but not when it's automated
    assert decide(answers(intent="thank_you", intent_prob=0.9, needs_reply=0.1, automated=0.9)).bucket == "dnr"


def test_flags():
    d = decide(answers(sensitive=0.9, attachment=0.8, fits=0.2))
    assert set(d.flags) == {"sensitive", "needs_attachment", "review"}


def test_auto_eligible_only_for_safe_simple_intents():
    ok = answers(intent="thank_you", intent_prob=0.95, simple=0.9, sensitive=0.05, attachment=0.05)
    assert decide(ok).auto_eligible
    assert not decide(answers(intent="thank_you", intent_prob=0.95, simple=0.9, sensitive=0.6)).auto_eligible
    assert not decide(answers(intent="question", intent_prob=0.95, simple=0.9)).auto_eligible


def test_thresholds_are_configurable():
    a = answers(urgency=(0.0, 0.1, 0.4, 0.5))
    assert decide(a).bucket == "today"
    assert decide(a, Thresholds(now_p_urgent=0.45)).bucket == "now"
    assert Thresholds.from_dict({"now_p_urgent": 0.45, "unknown": 1}).now_p_urgent == 0.45


@pytest.mark.parametrize("signals,hit", [
    ({"from_noreply": True, "list_unsubscribe": True}, True),
    ({"from_noreply": True, "auto_submitted": True}, True),
    ({"from_noreply": True}, False),  # transactional no-reply (e.g. OTP) still goes to JEV
    ({"list_unsubscribe": True}, False),  # real people use mailing lists too
])
def test_prescreen(signals, hit):
    d = prescreen(signals)
    assert (d is not None) == hit
    if d:
        assert d.bucket == "dnr" and d.source == "rule"


def test_skip_and_fallback():
    assert skip_decision().bucket == "skip"
    f = fallback("fallback_jev_error", "x")
    assert f.bucket == "today" and "review" in f.flags  # never silently dropped
