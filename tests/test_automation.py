from datetime import timedelta

import pytest
from sqlalchemy import select

from agent import automation, worker
from agent.automation import AutomationSettings
from agent.classify import pipeline
from agent.db import session_scope, utcnow
from agent.gmail.sync import sync_user
from agent.models import DraftTimer, GmailDraft, GmailThread, GmailToken, LinkCode, Notification, NotifyTarget
from agent.notify import channels
from agent.notify import service as notify
from agent.notify.channels import ChannelError
from agent.security import encrypt, hash_token
from agent.services import triage
from tests.gmail_fakes import FakeGmail, message, thread
from tests.test_classify_pipeline import fake_jev
from tests.test_drafts import fake_writer

ME = "me@gmail.com"


@pytest.fixture
def sent(monkeypatch):
    """Capture outgoing alerts instead of calling Telegram / WhatsApp."""
    out = []
    monkeypatch.setattr(channels, "send_telegram", lambda chat, text: out.append(("telegram", chat, text)))
    monkeypatch.setattr(channels, "send_whatsapp", lambda phone, text, key=None: out.append(("whatsapp", phone, text)))
    return out


@pytest.fixture
def world(admin, sent):
    uid = admin.id
    with session_scope() as s:
        s.add(GmailToken(user_id=uid, gmail_address=ME, encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.compose", status="ok"))
        s.add(NotifyTarget(user_id=uid, channel="telegram", address="111", enabled=True))
        s.add(NotifyTarget(user_id=uid, channel="whatsapp", address="+919000000000", enabled=True))
    g = FakeGmail(ME, page_size=50)
    g.put(thread("urgent", message("u1", "urgent", "Boss <boss@co.com>", subject="Server down", plain="URGENT")))
    g.put(thread("today", message("q1", "today", "Ann <ann@x.com>", subject="Question", plain="Quick question")))
    g.put(thread("news", message("n1", "news", "news@noreply.shop.com", subject="Deals",
                                 headers_extra=[("List-Unsubscribe", "<mailto:u@shop.com>")])))
    sync_user(uid, lambda t: g)
    pipeline.classify_user(uid, service_factory=lambda t: g, ask=fake_jev([]))
    with session_scope() as s:
        latest = max(t.last_message_at for t in s.scalars(select(GmailThread)))
    return uid, g, latest + timedelta(minutes=1)  # "now" just after the newest email


def _timers(uid):
    with session_scope() as s:
        return {t.thread_id: t for t in s.scalars(select(DraftTimer).where(DraftTimer.user_id == uid))}


def _deps(g):
    return {"service_factory": lambda t: g, "writer": fake_writer()}


# ---------- scheduling ----------

def test_schedule_timers_and_urgent_alerts(world):
    uid, g, now = world
    stats = automation.schedule_for_user(uid, now=now)
    assert stats == {"timers": 2, "alerts": 2}  # Now+Today get timers; urgent → telegram + whatsapp
    timers = _timers(uid)
    assert set(timers) == {"urgent", "today"} and "news" not in timers
    assert timers["urgent"].action_at == now + timedelta(minutes=60)  # dev default
    with session_scope() as s:
        texts = [n.text for n in s.scalars(select(Notification))]
    assert all("Server down" in t and "Boss" in t and "URGENT" not in t for t in texts)  # no body in alerts
    assert automation.schedule_for_user(uid, now=now) == {"timers": 0, "alerts": 0}  # idempotent


def test_old_mail_is_not_automated(world):
    uid, g, now = world
    assert automation.schedule_for_user(uid, now=now + timedelta(hours=49)) == {"timers": 0, "alerts": 0}


def test_dev_delay_then_auto_draft(world):
    uid, g, now = world
    automation.schedule_for_user(uid, now=now)
    assert automation.fire_due_timers(uid, now=now + timedelta(minutes=59), **_deps(g))["drafted"] == 0
    stats = automation.fire_due_timers(uid, now=now + timedelta(minutes=61), **_deps(g))
    assert stats["drafted"] == 2
    with session_scope() as s:
        assert {d.created_by for d in s.scalars(select(GmailDraft))} == {"auto"}
    assert {t.status for t in _timers(uid).values()} == {"fired"}
    assert len(g.drafts) == 2


def test_live_mode_drafts_immediately(world):
    uid, g, now = world
    with session_scope() as s:
        automation.save_settings(s, AutomationSettings(mode="live"))
    automation.schedule_for_user(uid, now=now)
    assert automation.fire_due_timers(uid, now=now, **_deps(g))["drafted"] == 2


@pytest.mark.parametrize("act,reason", [
    ("done", "you marked it done"),
    ("dismissed", "you marked it dismissed"),
    ("move_dnr", "moved to Do Not Respond"),
])
def test_user_action_cancels_auto_draft(world, act, reason):
    uid, g, now = world
    automation.schedule_for_user(uid, now=now)
    with session_scope() as s:
        if act == "move_dnr":
            triage.move(s, uid, "today", "dnr")
        else:
            triage.set_status(s, uid, "today", act)
    automation.fire_due_timers(uid, now=now + timedelta(hours=2), **_deps(g))
    t = _timers(uid)["today"]
    assert (t.status, t.result) == ("skipped", reason)


def test_user_replied_or_new_message_cancels(world):
    uid, g, now = world
    automation.schedule_for_user(uid, now=now)
    g.threads["today"]["messages"].append(message("q2", "today", ME, labels=("SENT",), plain="Answered"))
    g.threads["urgent"]["messages"].append(message("u2", "urgent", "Boss <boss@co.com>", plain="Still down"))
    g.record("today", "q2")
    g.record("urgent", "u2")
    sync_user(uid, lambda t: g)
    automation.fire_due_timers(uid, now=now + timedelta(hours=2), **_deps(g))
    timers = _timers(uid)
    assert timers["today"].result.startswith("thread gone") and timers["urgent"].result == "a newer message arrived"
    assert g.drafts == {}


def test_existing_drafts_are_respected(world):
    uid, g, now = world
    from agent.drafts import service as drafts

    drafts.create_or_regenerate(uid, "urgent", service_factory=lambda t: g, writer=fake_writer())  # user clicked
    automation.schedule_for_user(uid, now=now)
    assert "urgent" not in _timers(uid)  # already drafted: no timer
    # the user starts their own reply in Gmail for "today"
    g.threads["today"]["messages"].append(message("own", "today", ME, labels=("DRAFT",), plain="my draft"))
    automation.fire_due_timers(uid, now=now + timedelta(hours=2), **_deps(g))
    assert _timers(uid)["today"].result == "You already have a draft in this thread in Gmail."


def test_transient_failure_retries_then_fails(world):
    uid, g, now = world
    automation.schedule_for_user(uid, now=now)

    def flaky(*a, **k):
        raise TimeoutError("openai timeout")

    t1 = now + timedelta(hours=2)
    assert automation.fire_due_timers(uid, now=t1, drafter=flaky)["retry"] == 2
    automation.fire_due_timers(uid, now=t1 + timedelta(minutes=6), drafter=flaky)
    automation.fire_due_timers(uid, now=t1 + timedelta(minutes=12), drafter=flaky)
    assert {t.status for t in _timers(uid).values()} == {"failed"}


# ---------- alerts ----------

def test_dispatch_sends_each_channel_once(world, sent):
    uid, g, now = world
    automation.schedule_for_user(uid, now=now)
    assert notify.dispatch_due()["sent"] == 2
    assert {c for c, _, _ in sent} == {"telegram", "whatsapp"}
    assert notify.dispatch_due()["sent"] == 0


def test_dispatch_retries_with_backoff(world, monkeypatch):
    uid, g, now = world

    def down(chat, text):
        raise ChannelError("Telegram unreachable")

    monkeypatch.setattr(channels, "send_telegram", down)
    automation.schedule_for_user(uid, now=now)
    t = utcnow()
    assert notify.dispatch_due(now=t) == {"sent": 1, "retry": 1, "failed": 0, "skipped": 0}
    assert notify.dispatch_due(now=t + timedelta(seconds=30))["retry"] == 0  # waits for backoff
    for i in range(1, 6):
        notify.dispatch_due(now=t + timedelta(hours=i))
    with session_scope() as s:
        n = s.scalar(select(Notification).where(Notification.channel == "telegram"))
        assert n.status == "failed" and n.attempts == 5 and "unreachable" in n.error


def test_whatsapp_daily_cap(world, monkeypatch):
    uid, g, now = world
    monkeypatch.setattr(notify, "DAILY_WHATSAPP_CAP", 0)
    automation.schedule_for_user(uid, now=now)
    assert notify.dispatch_due()["skipped"] == 1


def test_disabled_channel_gets_nothing(world, sent):
    uid, g, now = world
    with session_scope() as s:
        notify.set_enabled(s, uid, "whatsapp", False)
    automation.schedule_for_user(uid, now=now)
    notify.dispatch_due()
    assert [c for c, _, _ in sent] == ["telegram"]


def test_phone_validation():
    assert channels.normalize_phone("91 90000-00000") == "+919000000000"
    with pytest.raises(ChannelError):
        channels.normalize_phone("12345")


# ---------- Telegram linking ----------

def test_telegram_link_flow(admin, monkeypatch, sent):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(channels, "telegram_bot_username", lambda: "test_bot")
    with session_scope() as s:
        url = notify.new_telegram_link(s, admin.id)
    code = url.split("start=")[1]
    assert url.startswith("https://t.me/test_bot?start=")

    updates = [
        {"update_id": 10, "message": {"text": f"/start {code}", "chat": {"id": 555}}},
        {"update_id": 11, "message": {"text": "/start bogus", "chat": {"id": 777}}},
    ]
    calls = []

    def api(method, **params):
        calls.append((method, params))
        return updates if method == "getUpdates" else {}

    monkeypatch.setattr(channels, "telegram_api", api)
    assert notify.process_telegram_updates() == 1
    with session_scope() as s:
        t = notify.get_targets(s, admin.id)["telegram"]
        assert t.address == "555" and t.verified_at is not None
        assert s.scalar(select(LinkCode)).used_at is not None
    assert any("Linked" in text for _, chat, text in sent if chat == "555")
    assert any("invalid or expired" in text for _, chat, text in sent if chat == "777")
    # offset advanced: the same updates are not processed again
    notify.process_telegram_updates()
    assert calls[-1][1]["offset"] == 12


# ---------- Gmail expiry ----------

def test_gmail_expiry_alerts(world):
    uid, g, now = world
    with session_scope() as s:
        s.scalar(select(GmailToken)).connected_at = utcnow() - timedelta(days=6, hours=12)
    assert automation.gmail_expiry_alerts() == 2
    assert automation.gmail_expiry_alerts() == 0  # once per connection
    with session_scope() as s:
        s.scalar(select(GmailToken)).status = "expired"
    assert automation.gmail_expiry_alerts() == 2
    with session_scope() as s:
        kinds = {n.kind for n in s.scalars(select(Notification))}
    assert kinds == {"gmail_expiring", "gmail_expired"}


# ---------- worker ----------

def test_worker_tick_end_to_end(admin, sent):
    """New urgent email → alert sent now; draft appears after the dev delay; newsletter → nothing."""
    uid = admin.id
    with session_scope() as s:
        s.add(GmailToken(user_id=uid, gmail_address=ME, encrypted_refresh_token=encrypt("1//x"),
                         scopes="gmail.compose", status="ok"))
        s.add(NotifyTarget(user_id=uid, channel="telegram", address="111", enabled=True))
        automation.save_settings(s, AutomationSettings(max_age_hours=24 * 365 * 10, dev_delay_minutes=1))
    g = FakeGmail(ME, page_size=50)
    g.put(thread("urgent", message("u1", "urgent", "Boss <boss@co.com>", subject="Server down")))
    g.put(thread("news", message("n1", "news", "news@noreply.shop.com", subject="Deals",
                                 headers_extra=[("List-Unsubscribe", "<mailto:u@shop.com>")])))
    deps = {"service_factory": lambda t: g, "ask": fake_jev([]), "writer": fake_writer()}

    stats = worker.tick(**deps)
    assert stats["synced"] == 1 and stats["timers"] == 1 and stats["sent"] == 1 and stats["drafted"] == 0
    assert "Server down" in sent[0][2]

    with session_scope() as s:  # pretend the delay has passed
        s.scalar(select(DraftTimer)).action_at = utcnow() - timedelta(seconds=1)
    stats = worker.tick(**deps)
    assert stats["drafted"] == 1 and len(g.drafts) == 1
    assert worker.tick(**deps)["drafted"] == 0  # nothing more to do


def test_heartbeat_single_instance(admin):
    assert worker.heartbeat() is True
    assert worker.worker_status()["alive"]
    with session_scope() as s:
        from agent.services import app_settings

        app_settings.put(s, worker.HEARTBEAT_KEY, {"id": "other:1", "at": utcnow().isoformat()})
    assert worker.heartbeat() is False  # another live worker


def test_release_heartbeat_allows_new_worker(admin):
    assert worker.heartbeat() is True
    worker.release_heartbeat()
    status = worker.worker_status()
    assert status["alive"] is False and status["stopped"] is True
    with session_scope() as s:
        from agent.services import app_settings

        app_settings.put(s, worker.HEARTBEAT_KEY, {**status, "id": "other:1"})
    assert worker.heartbeat() is True  # stale/stopped heartbeat doesn't block
