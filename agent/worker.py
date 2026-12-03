"""Background worker: sync → classify → timers → drafts → alerts, for every connected user.

    python -m agent.worker            # run forever (Ctrl+C to stop)
    python -m agent.worker --once     # one tick (testing)
"""

import argparse
import logging
import os
import socket
import sys
import time
from datetime import timedelta

from sqlalchemy import select

from agent import automation
from agent.classify.pipeline import classify_user
from agent.db import init_db, session_scope, utcnow
from agent.gmail import push
from agent.gmail.client import GmailAuthError
from agent.gmail.sync import SyncBusy, sync_user
from agent.models import ROLE_DEMO, GmailToken, SyncState, User
from agent.notify import service as notify
from agent.services import app_settings
from agent.tracing import flush

TICK_SECONDS = int(os.getenv("WORKER_TICK_SECONDS", "30"))
LIVE_TICK_SECONDS = int(os.getenv("WORKER_LIVE_TICK_SECONDS", "10"))  # live mode + Gmail push
HEARTBEAT_KEY = "worker_heartbeat"
STALE_AFTER = timedelta(minutes=3)

log = logging.getLogger("worker")
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"


def _dead_local_worker(worker_id: str) -> bool:
    """True if the heartbeat belongs to a process on this machine that no longer exists
    (e.g. it crashed and systemd restarted us). Linux/macOS only; elsewhere wait for STALE_AFTER."""
    host, _, pid = worker_id.rpartition(":")
    if os.name != "posix" or host != socket.gethostname() or not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)  # signal 0: existence check only
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def heartbeat(stats: dict | None = None) -> bool:
    """Record that this worker is alive. Returns False if another live worker owns the heartbeat."""
    with session_scope() as s:
        hb = app_settings.get(s, HEARTBEAT_KEY) or {}
        other = hb.get("id") and hb.get("id") != WORKER_ID
        from datetime import datetime

        if other and hb.get("at") and utcnow() - datetime.fromisoformat(hb["at"]) < STALE_AFTER \
                and not _dead_local_worker(hb["id"]):
            return False
        app_settings.put(s, HEARTBEAT_KEY, {"id": WORKER_ID, "at": utcnow().isoformat(), "last": stats or {}})
    return True


def release_heartbeat() -> None:
    """On clean exit: mark this worker stopped so a new one can start right away."""
    with session_scope() as s:
        hb = app_settings.get(s, HEARTBEAT_KEY) or {}
        if hb.get("id") == WORKER_ID:
            app_settings.put(s, HEARTBEAT_KEY, {**hb, "id": None, "stopped": True,
                                                "at": (utcnow() - STALE_AFTER * 2).isoformat()})


def worker_status() -> dict | None:
    """For the UI: {'id', 'at', 'last', 'alive'}."""
    from datetime import datetime

    with session_scope() as s:
        hb = app_settings.get(s, HEARTBEAT_KEY)
    if not hb:
        return None
    hb["alive"] = utcnow() - datetime.fromisoformat(hb["at"]) < STALE_AFTER
    return hb


def _active_user_ids() -> list[int]:
    with session_scope() as s:
        return list(s.scalars(
            select(GmailToken.user_id).join(User, User.id == GmailToken.user_id)
            .where(User.is_active.is_(True), GmailToken.status == "ok", User.role != ROLE_DEMO)))


def _sync_due(user_id: int, poll: timedelta) -> bool:
    with session_scope() as s:
        state = s.get(SyncState, user_id)
        return state is None or state.last_sync_at is None or utcnow() - state.last_sync_at >= poll


def tick(**deps) -> dict:
    """One pass over all users. Dependencies can be injected for tests:
    service_factory, ask (JEV), writer (OpenAI)."""
    stats = {"users": 0, "synced": 0, "classified": 0, "timers": 0, "alerts": 0, "drafted": 0, "errors": 0}
    sync_kw = {k: deps[k] for k in ("service_factory",) if k in deps}
    classify_kw = {k: deps[k] for k in ("service_factory", "ask") if k in deps}
    draft_kw = {k: deps[k] for k in ("service_factory", "writer") if k in deps}

    try:
        notify.process_telegram_updates()
    except Exception as exc:
        log.warning("telegram updates: %s", exc)

    if push.enabled():
        try:
            stats["pushed"] = len(push.pull(deps.get("pubsub")))
        except Exception as exc:
            stats["errors"] += 1
            log.warning("push pull failed: %s", exc)

    with session_scope() as s:
        cfg = automation.load_settings(s)
    for uid in _active_user_ids():
        stats["users"] += 1
        try:
            if push.enabled():
                push.ensure_watch(uid, **sync_kw)
            poll = cfg.safety_poll if push.watch_active(uid) else cfg.poll
            pushed = push.take_pending(uid)
            if pushed or _sync_due(uid, poll):
                sync_user(uid, **sync_kw)
                stats["synced"] += 1
                stats["classified"] += classify_user(uid, **classify_kw).classified
            sched = automation.schedule_for_user(uid)
            stats["timers"] += sched["timers"]
            stats["alerts"] += sched["alerts"]
            stats["drafted"] += automation.fire_due_timers(uid, **draft_kw)["drafted"]
        except (GmailAuthError, SyncBusy) as exc:
            log.info("user %s: %s", uid, exc)
        except Exception as exc:  # one user's failure never stops the others
            stats["errors"] += 1
            log.exception("user %s failed: %s", uid, exc)

    stats["alerts"] += automation.gmail_expiry_alerts()
    from agent import demo

    if demo.enabled():
        stats["demo_cleaned"] = demo.cleanup()
    sent = notify.dispatch_due()
    stats["sent"] = sent["sent"]
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m agent.worker")
    parser.add_argument("--once", action="store_true", help="run a single tick and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    import signal

    def _stop(*_):  # systemd sends SIGTERM: stop like Ctrl+C so the heartbeat is released
        raise KeyboardInterrupt

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)

    init_db()
    if not heartbeat():
        sys.exit("Another worker is already running (see Admin → Automation). Stop it first.")
    with session_scope() as s:
        cfg = automation.load_settings(s)
    log.info("worker %s started: mode=%s, draft delay=%s, poll=%s, gmail push=%s", WORKER_ID, cfg.mode,
             cfg.delay, cfg.poll, "on" if push.enabled() else "off (polling)")
    try:
        while True:
            started = time.monotonic()
            stats = tick()
            heartbeat(stats)
            flush()
            if any(stats.get(k) for k in ("pushed", "synced", "timers", "alerts", "drafted", "sent", "errors")):
                log.info("tick: %s", stats)
            if args.once:
                break
            with session_scope() as s:
                live = automation.load_settings(s).mode == "live"
            every = LIVE_TICK_SECONDS if live and push.enabled() else TICK_SECONDS
            time.sleep(max(every - (time.monotonic() - started), 1))
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        release_heartbeat()


if __name__ == "__main__":
    main()
