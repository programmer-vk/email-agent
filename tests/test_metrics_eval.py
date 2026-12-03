"""Usage/cost/latency metrics, evaluation scores, the plain-LLM baseline and the two admin pages."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from agent import demo, metrics
from agent.classify import baseline, pipeline
from agent.classify.evaluate import class_scores, compare, macro_f1, report_from_predictions, report_markdown
from agent.classify.policy import Thresholds
from agent.db import session_scope, utcnow
from agent.drafts import service as drafts
from agent.gmail.sync import sync_user
from agent.models import GmailMessage, GmailToken, Label, Notification, UsageDaily
from agent.security import encrypt
from tests.gmail_fakes import FakeGmail, message, thread
from tests.test_classify_pipeline import fake_jev
from tests.test_drafts import fake_writer
from tests.test_ui import _app, _sign_in, _texts

ME = "me@gmail.com"


@pytest.fixture
def inbox(admin):
    with session_scope() as s:
        s.add(GmailToken(user_id=admin.id, gmail_address=ME, encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.compose", status="ok"))
    g = FakeGmail(ME, page_size=50)
    g.put(thread("urgent", message("u1", "urgent", "Boss <boss@co.com>", subject="Server down", plain="URGENT")))
    g.put(thread("today", message("q1", "today", "Ann <ann@x.com>", subject="Question", plain="Quick question")))
    g.put(thread("news", message("n1", "news", "news@noreply.shop.com", subject="Deals",
                                 headers_extra=[("List-Unsubscribe", "<mailto:u@shop.com>")])))
    sync_user(admin.id, lambda t: g)
    pipeline.classify_user(admin.id, service_factory=lambda t: g, ask=fake_jev([]))
    return admin.id, g


def test_percentile():
    assert metrics.percentile([], 50) is None
    assert metrics.percentile([5, 1, 3], 50) == 3
    assert metrics.percentile(list(range(1, 101)), 95) == 95


def test_usage_and_cost_exclude_demo_users(inbox, monkeypatch):
    uid, _ = inbox
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5-nano")
    monkeypatch.setenv("JEV_PRICE_INPUT_PER_1M", "1.0")
    demo.create_demo_user()  # must not count
    with session_scope() as s:
        row = s.get(UsageDaily, (uid, utcnow().strftime("%Y-%m-%d")))
        row.openai_input_tokens, row.openai_output_tokens, row.drafts = 1_000_000, 100_000, 3
    u = metrics.usage(7)
    assert u.emails == 3 and u.jev_calls == 2 and u.drafts == 3  # urgent + today via JEV, news via rule
    assert u.cost_openai == pytest.approx(0.05 + 0.04)
    assert u.cost_jev == pytest.approx(200 / 1e6)  # 2 calls × 100 input tokens × $1/1M
    assert u.cost_per_email == pytest.approx(u.cost / 3)
    assert [r["user"] for r in u.per_user] == ["Admin"]


def test_latencies_from_email_timestamp(inbox):
    uid, g = inbox
    now = utcnow()
    with session_scope() as s:
        for m in s.scalars(select(GmailMessage)):
            m.sent_at = now - timedelta(seconds=40)  # emails arrived 40 s ago
        s.add(Notification(user_id=uid, kind="urgent", dedupe_key="u1", channel="telegram", text="x",
                           status="sent", sent_at=now - timedelta(seconds=10)))
    drafts.create_or_regenerate(uid, "today", created_by="auto", service_factory=lambda t: g, writer=fake_writer())
    lat = metrics.latencies(7)
    assert lat["alert"].n == 1 and lat["alert"].p50 == pytest.approx(30, abs=1)
    assert lat["draft"].n == 1 and 30 < lat["draft"].p50 < 120
    assert lat["decision"].n == 3 and lat["decision"].p50 == pytest.approx(40, abs=2)
    with session_scope() as s:
        for m in s.scalars(select(GmailMessage)):
            m.sent_at = now - timedelta(days=3)  # old backlog: ignored
    assert metrics.latencies(7)["alert"].n == 0
    assert metrics.fmt_seconds(4.2) == "4.2 s" and metrics.fmt_seconds(90) == "1.5 min"


def test_class_scores_and_macro_f1():
    rep = report_from_predictions([("now", "now"), ("now", "today"), ("today", "today"), ("dnr", "dnr"),
                                   ("today", "dnr")])
    sc = class_scores(rep)
    assert sc["now"]["recall"] == 0.5 and sc["now"]["precision"] == 1.0
    assert sc["today"]["precision"] == 0.5 and sc["dnr"]["recall"] == 1.0
    assert rep.critical == 1 and rep.late == 1
    assert 0 < macro_f1(rep) < 1


def _label_all(uid, truth: dict):
    with session_scope() as s:
        for tid, bucket in truth.items():
            s.add(Label(user_id=uid, thread_id=tid, message_id={"urgent": "u1", "today": "q1", "news": "n1"}[tid],
                        bucket=bucket))


def test_baseline_run_and_comparison(inbox):
    uid, g = inbox
    # The test JEV answers carry no urgency detail, so re-scored they say "today" for every reply-needed email.
    _label_all(uid, {"urgent": "today", "today": "today", "news": "dnr"})
    picks = {"urgent": "today", "today": "dnr", "news": "dnr"}  # baseline drops a reply-needed email

    def fake_classifier(state):
        return baseline.BaselineAnswer(picks[state.thread_id], "r", baseline.model_name(), 300, 20, 500)

    res = baseline.run(service_factory=lambda t: g, classifier=fake_classifier)
    assert (res.done, res.errors) == (3, 0)
    assert baseline.run(service_factory=lambda t: g, classifier=fake_classifier).done == 0  # not repeated

    cmp = compare(Thresholds())
    assert cmp.shared == 3 and cmp.agent.correct == 3 and cmp.baseline.correct == 2 and cmp.baseline.critical == 1
    md = report_markdown(cmp, metrics.prices())
    assert "Agent vs. plain LLM baseline" in md and "| Missed replies (critical) | 0 | 1 |" in md


def test_admin_pages_render(inbox):
    uid, _ = inbox
    _label_all(uid, {"urgent": "now", "today": "today", "news": "dnr"})
    at = _sign_in(_app().run(), "admin@test.dev", "admin-pass-1")
    for page, text in (("usage", "Usage & performance"), ("evaluation", "Evaluation")):
        at.session_state["goto"] = page
        at = at.run()
        assert not at.exception, at.exception
        assert text in _texts(at)
    assert "Respond Now recall" in [m.label for m in at.metric][2]
