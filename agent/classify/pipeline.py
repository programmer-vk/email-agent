"""Classify a user's synced inbox threads that have a new latest message.

For each pending thread:
  latest message from the user → skip
  obvious bulk/no-reply mail    → rule (no JEV call)
  daily JEV cap reached         → fallback to Respond Today (+review)
  otherwise                     → JEV (one request) → policy → decision
Gmail fetch + JEV run in a small thread pool; all DB writes happen in the calling thread.
"""

import contextvars
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import or_, select

from agent.classify import policy
from agent.classify.jev import JevAnswers, ask_jev
from agent.classify.policy import Decision, Thresholds
from agent.db import session_scope
from agent.gmail.client import GmailAuthError, build_service
from agent.gmail.normalize import ThreadState
from agent.gmail.sync import ServiceFactory, thread_state_for
from agent.models import GmailThread, JevResult, ThreadDecision, UsageDaily
from agent.services import app_settings
from agent.tracing import traceable

DAILY_JEV_CAP = int(os.getenv("DAILY_JEV_CAP", "300"))
BATCH_LIMIT = int(os.getenv("CLASSIFY_BATCH_LIMIT", "60"))
WORKERS = int(os.getenv("CLASSIFY_WORKERS", "3"))  # more workers hit Gmail's per-user per-minute quota

AskJev = Callable[[ThreadState], tuple[JevAnswers, int]]


@dataclass
class ClassifyResult:
    user_id: int
    classified: int = 0
    by_bucket: dict = field(default_factory=dict)
    jev_calls: int = 0
    rule_hits: int = 0
    fallbacks: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = ", ".join(f"{k}: {v}" for k, v in sorted(self.by_bucket.items())) or "nothing new"
        return f"classified {self.classified} ({parts}); JEV calls {self.jev_calls}, rules {self.rule_hits}, fallbacks {self.fallbacks}"


@dataclass
class _Work:
    thread_id: str
    message_id: str
    state: ThreadState | None = None
    answers: JevAnswers | None = None
    latency_ms: int = 0
    decision: Decision | None = None
    error: str | None = None


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _jev_calls_today(user_id: int) -> int:
    with session_scope() as s:
        row = s.get(UsageDaily, (user_id, _today()))
        return row.jev_calls if row else 0


def pending_threads(user_id: int, limit: int = BATCH_LIMIT) -> list[tuple[str, str]]:
    """Inbox threads whose latest message hasn't been classified yet (newest first)."""
    with session_scope() as s:
        rows = s.execute(
            select(GmailThread.thread_id, GmailThread.last_message_id)
            .where(GmailThread.user_id == user_id, GmailThread.in_inbox.is_(True))
            .where(or_(GmailThread.processed_message_id.is_(None),
                       GmailThread.processed_message_id != GmailThread.last_message_id))
            .order_by(GmailThread.last_message_at.desc())
            .limit(limit)
        ).all()
    return [(r[0], r[1]) for r in rows]


def _process(work: _Work, user_id: int, th: Thresholds, use_jev: bool,
             service_factory: ServiceFactory, ask: AskJev) -> _Work:
    """Runs in a worker thread: Gmail fetch + (maybe) JEV. No DB writes here."""
    try:
        work.state = thread_state_for(user_id, work.thread_id, service_factory, with_attachments=True)
    except GmailAuthError:
        raise
    except Exception as exc:
        work.error = f"fetch {type(exc).__name__}: {exc}"[:300]
        return work

    if work.state.latest_from_user:
        work.decision = policy.skip_decision()
        return work
    rule = policy.prescreen(work.state.signals)
    if rule:
        work.decision = rule
        return work
    if not use_jev:
        work.decision = policy.fallback("fallback_daily_cap", "Daily JEV limit reached; please review manually.")
        return work
    try:
        work.answers, work.latency_ms = ask(work.state)
        work.decision = policy.decide(work.answers, th)
    except Exception as exc:
        work.decision = policy.fallback("fallback_jev_error", f"JEV unavailable ({type(exc).__name__}); please review.")
        work.error = f"jev {type(exc).__name__}: {exc}"[:300]
    return work


def _store(user_id: int, work: _Work, result: ClassifyResult) -> None:
    d = work.decision
    with session_scope() as s:
        jev_id = None
        if work.answers is not None:
            jr = JevResult(
                user_id=user_id, thread_id=work.thread_id, message_id=work.message_id, model=work.answers.model,
                raw_json=json.dumps(work.answers.raw), input_tokens=work.answers.input_tokens,
                output_tokens=work.answers.output_tokens, latency_ms=work.latency_ms,
            )
            s.add(jr)
            s.flush()
            jev_id = jr.id
            usage = s.get(UsageDaily, (user_id, _today())) or UsageDaily(user_id=user_id, day=_today())
            usage.jev_calls = (usage.jev_calls or 0) + 1
            usage.jev_input_tokens = (usage.jev_input_tokens or 0) + work.answers.input_tokens
            usage.jev_output_tokens = (usage.jev_output_tokens or 0) + work.answers.output_tokens
            s.add(usage)
            result.jev_calls += 1

        s.add(ThreadDecision(
            user_id=user_id, thread_id=work.thread_id, message_id=work.message_id,
            bucket=d.bucket, reason_code=d.reason_code, why=d.why, source=d.source,
            intent=d.intent, intent_prob=d.intent_prob, urgency_score=d.urgency_score, p_urgent=d.p_urgent,
            needs_reply=d.needs_reply, is_automated=d.is_automated, sensitive=d.sensitive,
            flags=" ".join(d.flags), auto_eligible=d.auto_eligible,
            signals_json=policy.signals_json(work.state.signals if work.state else {}),
            jev_result_id=jev_id,
        ))
        thread = s.scalar(select(GmailThread).where(GmailThread.user_id == user_id,
                                                    GmailThread.thread_id == work.thread_id))
        # Only mark processed if Gmail hasn't moved on since we fetched.
        if thread and thread.last_message_id == work.message_id:
            thread.processed_message_id = work.message_id

    result.classified += 1
    result.by_bucket[d.bucket] = result.by_bucket.get(d.bucket, 0) + 1
    result.rule_hits += d.source == "rule"
    result.fallbacks += d.source == "fallback"


@traceable(name="classify.user", tags=["classify"],
           process_inputs=lambda i: {"user_id": i.get("user_id"), "limit": i.get("limit")},
           process_outputs=lambda r: r.__dict__ if isinstance(r, ClassifyResult) else {"output": str(r)})
def classify_user(user_id: int, limit: int = BATCH_LIMIT, service_factory: ServiceFactory = build_service,
                  ask: AskJev = ask_jev, on_progress: Callable[[int, int], None] | None = None) -> ClassifyResult:
    from agent import demo

    if ask is ask_jev and demo.is_demo_user(user_id):
        ask = demo.ask  # canned answers: the demo never calls JEV
    result = ClassifyResult(user_id=user_id)
    pending = pending_threads(user_id, limit)
    if not pending:
        return result
    with session_scope() as s:
        th = app_settings.load_thresholds(s)
    budget = max(DAILY_JEV_CAP - _jev_calls_today(user_id), 0)

    works = [_Work(thread_id=t, message_id=m) for t, m in pending]
    with ThreadPoolExecutor(max_workers=max(WORKERS, 1)) as pool:
        futures = []
        for i, w in enumerate(works):
            ctx = contextvars.copy_context()  # keep worker traces nested under classify.user
            futures.append(pool.submit(ctx.run, _process, w, user_id, th, i < budget, service_factory, ask))
        for done, fut in enumerate(futures, start=1):
            work = fut.result()  # GmailAuthError propagates: stop, Gmail must be reconnected
            if work.decision is None:
                result.errors.append(f"{work.thread_id}: {work.error}")
            else:
                if work.error:
                    result.errors.append(f"{work.thread_id}: {work.error}")
                _store(user_id, work, result)
            if on_progress:
                on_progress(done, len(works))
    return result


def current_decisions(user_id: int) -> dict[str, ThreadDecision]:
    """Latest decision per thread for this user."""
    with session_scope() as s:
        rows = s.scalars(
            select(ThreadDecision).where(ThreadDecision.user_id == user_id).order_by(ThreadDecision.id)
        ).all()
        latest: dict[str, ThreadDecision] = {}
        for r in rows:
            latest[r.thread_id] = r
        return latest
