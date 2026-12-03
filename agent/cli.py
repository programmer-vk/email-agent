"""Admin command line.

    python -m agent.cli init-db
    python -m agent.cli create-admin --email you@example.com --name "Your Name"
    python -m agent.cli sync --email you@gmail.com      # one user (their app account email)
    python -m agent.cli sync --all                      # every connected user
    python -m agent.cli show-thread --email you@gmail.com [--thread-id ID | --latest 3]
"""

import argparse
import getpass
import json
import sys

from sqlalchemy import select

from agent.db import init_db, session_scope
from agent.models import ROLE_ADMIN, GmailThread
from agent.security import ValidationError
from agent.services import auth

try:  # Windows consoles: print non-ASCII subjects
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def _create_admin(email: str, name: str) -> None:
    password = getpass.getpass("Password (min 8 chars): ")
    if password != getpass.getpass("Repeat password: "):
        sys.exit("Passwords don't match.")
    init_db()
    try:
        with session_scope() as s:
            user = auth.create_user(s, email, name, password, role=ROLE_ADMIN)
            print(f"Admin created: {user.email}")
    except ValidationError as exc:
        sys.exit(str(exc))


def _user_id(email: str) -> int:
    with session_scope() as s:
        user = auth.get_user_by_email(s, email)
        if user is None:
            sys.exit(f"No app user with email {email}")
        return user.id


def _sync(email: str | None, all_users: bool) -> None:
    from agent.gmail.sync import sync_all, sync_user

    init_db()
    if all_users:
        for uid, outcome in sync_all():
            print(f"user {uid}: {outcome.summary() if hasattr(outcome, 'summary') else f'ERROR {outcome}'}")
        return
    result = sync_user(_user_id(email))
    print(result.summary())


def _show_thread(email: str, thread_id: str | None, latest: int) -> None:
    from agent.gmail.sync import thread_state_for

    uid = _user_id(email)
    if thread_id:
        ids = [thread_id]
    else:
        with session_scope() as s:
            ids = list(
                s.scalars(
                    select(GmailThread.thread_id)
                    .where(GmailThread.user_id == uid, GmailThread.in_inbox.is_(True))
                    .order_by(GmailThread.last_message_at.desc())
                    .limit(latest)
                )
            )
        if not ids:
            sys.exit("No synced threads. Run `sync` first.")
    for tid in ids:
        state = thread_state_for(uid, tid)
        print(json.dumps(state.to_state(), indent=2, ensure_ascii=False))
        print("-" * 60)


def _classify(email: str | None, all_users: bool, limit: int) -> None:
    from agent.classify.pipeline import classify_user
    from agent.gmail.sync import sync_user
    from agent.models import GmailToken

    init_db()
    if all_users:
        with session_scope() as s:
            uids = [t.user_id for t in s.scalars(select(GmailToken).where(GmailToken.status == "ok"))]
    else:
        uids = [_user_id(email)]
    for uid in uids:
        print(f"user {uid}: {sync_user(uid).summary()}")
        print(f"user {uid}: {classify_user(uid, limit=limit).summary()}")


def _eval(email: str | None, do_tune: bool, apply: bool, run_baseline: bool = False,
          report: str | None = None) -> None:
    from agent.classify.evaluate import load_examples, evaluate, tune
    from agent.models import BUCKETS
    from agent.services import app_settings

    init_db()
    examples = load_examples(_user_id(email) if email else None)
    if not examples:
        sys.exit("No labelled + classified emails yet. Label some in the app (🏷️ Label page).")
    with session_scope() as s:
        current = app_settings.load_thresholds(s)

    def show(title, rep):
        print(f"\n{title}: {rep.correct}/{rep.n} correct ({rep.accuracy:.0%}) | "
              f"critical (missed reply) {rep.critical} | late (now→today) {rep.late} | safe {rep.safe}")
        print("  truth \\ pred " + "".join(f"{p:>8}" for p in BUCKETS))
        for t in BUCKETS:
            print(f"  {t:<12} " + "".join(f"{rep.confusion[t][p]:>8}" for p in BUCKETS))

    show("Current thresholds", evaluate(examples, current))
    if do_tune:
        best, rep = tune(examples, current)
        show("Tuned thresholds", rep)
        changed = {k: (getattr(current, k), getattr(best, k)) for k in
                   ("automated_yes", "needs_reply_no", "needs_reply_yes", "now_p_urgent")
                   if getattr(current, k) != getattr(best, k)}
        print("  changes:", changed or "none")
        if apply and changed:
            with session_scope() as s:
                app_settings.put(s, app_settings.POLICY_THRESHOLDS, best.to_dict())
            print("  applied. New emails use the tuned thresholds.")

    uid = _user_id(email) if email else None
    if run_baseline:
        from agent.classify import baseline

        res = baseline.run(uid, on_progress=lambda i, n: print(f"\r  baseline {i}/{n}", end="", flush=True))
        print(f"\nBaseline ({baseline.model_name()}): {res.done} classified, {res.skipped} skipped, "
              f"{res.errors} errors")
    if report or run_baseline:
        from pathlib import Path

        from agent import metrics
        from agent.classify.evaluate import compare, report_markdown

        with session_scope() as s:
            th = app_settings.load_thresholds(s)
        text = report_markdown(compare(th, uid), metrics.prices())
        if report:
            Path(report).write_text(text, encoding="utf-8")
            print(f"Report written to {report}")
        else:
            print(text)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m agent.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db", help="create database tables")

    admin = sub.add_parser("create-admin", help="create an admin account")
    admin.add_argument("--email", required=True)
    admin.add_argument("--name", required=True)

    sync = sub.add_parser("sync", help="sync Gmail (read-only)")
    who = sync.add_mutually_exclusive_group(required=True)
    who.add_argument("--email", help="app account email of the user")
    who.add_argument("--all", action="store_true", help="all connected users")

    show = sub.add_parser("show-thread", help="print the normalized Thread State (what JEV will see)")
    show.add_argument("--email", required=True)
    show.add_argument("--thread-id")
    show.add_argument("--latest", type=int, default=1, help="newest N synced threads (default 1)")

    cls = sub.add_parser("classify", help="sync, then classify new emails with JEV")
    who2 = cls.add_mutually_exclusive_group(required=True)
    who2.add_argument("--email")
    who2.add_argument("--all", action="store_true")
    cls.add_argument("--limit", type=int, default=60)

    ev = sub.add_parser("eval", help="compare decisions with your labels; optionally tune thresholds")
    ev.add_argument("--email", help="only this user's labels (default: all)")
    ev.add_argument("--tune", action="store_true", help="search for better thresholds")
    ev.add_argument("--apply", action="store_true", help="save the tuned thresholds")
    ev.add_argument("--baseline", action="store_true", help="also run the plain-LLM baseline on labelled emails")
    ev.add_argument("--report", metavar="PATH", help="write a Markdown report (e.g. docs/evaluation.md)")

    args = parser.parse_args()
    try:
        _run(args)
    finally:
        from agent.tracing import flush

        flush()  # send pending LangSmith traces before the process exits


def _run(args) -> None:
    if args.cmd == "init-db":
        init_db()
        print("Database ready.")
    elif args.cmd == "create-admin":
        _create_admin(args.email, args.name)
    elif args.cmd == "sync":
        _sync(args.email, args.all)
    elif args.cmd == "show-thread":
        _show_thread(args.email, args.thread_id, args.latest)
    elif args.cmd == "classify":
        _classify(args.email, args.all, args.limit)
    elif args.cmd == "eval":
        _eval(args.email, args.tune, args.apply, args.baseline, args.report)


if __name__ == "__main__":
    main()
