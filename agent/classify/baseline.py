"""Evaluation baseline: classify with a single LLM prompt (no JEV, no policy), to compare against the agent.

Runs only on labelled messages, only when asked (CLI `eval --baseline` or the Evaluation page).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import select

from agent.db import session_scope
from agent.drafts.writer import _client
from agent.gmail.client import build_service
from agent.gmail.normalize import ThreadState
from agent.gmail.sync import thread_state_for
from agent.models import BaselineResult, GmailThread, Label

INSTRUCTIONS = """You triage email for the user ({user_name}). Put `latest_message` in exactly one list:
- "now": the user should reply within hours: someone is blocked or waiting right now, an escalation,
  or a deadline within a few hours.
- "today": the user should reply, but it can wait until later today or the next few days.
- "dnr": no reply needed: newsletters, notifications, receipts, automated mail, cold sales pitches,
  FYI messages, or messages that need no answer.
Return JSON: "bucket" (now|today|dnr) and "reason" (max 15 words)."""

SCHEMA = {
    "type": "object",
    "properties": {"bucket": {"type": "string", "enum": ["now", "today", "dnr"]}, "reason": {"type": "string"}},
    "required": ["bucket", "reason"],
    "additionalProperties": False,
}


@dataclass
class BaselineAnswer:
    bucket: str
    reason: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int


def model_name() -> str:
    return os.getenv("BASELINE_MODEL", "").strip() or os.getenv("OPENAI_MODEL", "gpt-5-nano").strip() or "gpt-5-nano"


def classify(state: ThreadState) -> BaselineAnswer:
    model = model_name()
    d = state.to_state()
    payload = {k: d[k] for k in ("subject", "latest_message", "earlier_messages", "participants") if k in d}
    kwargs = dict(
        model=model,
        instructions=INSTRUCTIONS.format(user_name=state.user.get("name") or "the user"),
        input=json.dumps(payload, ensure_ascii=False),
        max_output_tokens=400,
        text={"format": {"type": "json_schema", "name": "triage", "schema": SCHEMA, "strict": True}},
    )
    if model.startswith("gpt-5"):
        kwargs["reasoning"] = {"effort": "minimal"}
    started = time.monotonic()
    resp = _client().responses.create(**kwargs)
    data = json.loads(resp.output_text or "{}")
    usage = resp.usage
    return BaselineAnswer(
        bucket=data.get("bucket", "today"), reason=(data.get("reason") or "")[:200], model=model,
        input_tokens=getattr(usage, "input_tokens", 0) or 0, output_tokens=getattr(usage, "output_tokens", 0) or 0,
        latency_ms=int((time.monotonic() - started) * 1000),
    )


@dataclass
class RunResult:
    done: int = 0
    skipped: int = 0  # thread has a newer message than the labelled one, or already run
    errors: int = 0


def run(user_id: int | None = None, limit: int = 200, service_factory: Callable = build_service,
        classifier: Callable[[ThreadState], BaselineAnswer] = classify,
        on_progress: Callable[[int, int], None] | None = None) -> RunResult:
    """Classify every labelled message (not yet run for this model) with the baseline."""
    model = model_name()
    with session_scope() as s:
        q = select(Label)
        if user_id is not None:
            q = q.where(Label.user_id == user_id)
        done = set(s.execute(select(BaselineResult.user_id, BaselineResult.message_id)
                             .where(BaselineResult.model == model)).all())
        latest = {(t.user_id, t.thread_id): t.last_message_id for t in s.scalars(select(GmailThread))}
        todo = [(lb.user_id, lb.thread_id, lb.message_id) for lb in s.scalars(q)]
    result = RunResult()
    pending = []
    for uid, tid, mid in todo:
        if (uid, mid) in done or latest.get((uid, tid)) != mid:
            result.skipped += 1
        else:
            pending.append((uid, tid, mid))
    pending = pending[:limit]
    for i, (uid, tid, mid) in enumerate(pending, 1):
        try:
            ans = classifier(thread_state_for(uid, tid, service_factory, with_attachments=False))
            with session_scope() as s:
                s.add(BaselineResult(user_id=uid, thread_id=tid, message_id=mid, model=model,
                                     bucket=ans.bucket, reason=ans.reason, input_tokens=ans.input_tokens,
                                     output_tokens=ans.output_tokens, latency_ms=ans.latency_ms))
            result.done += 1
        except Exception:
            result.errors += 1
        if on_progress:
            on_progress(i, len(pending))
    return result
