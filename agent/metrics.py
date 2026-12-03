"""Cost and latency metrics for the admin "Usage & performance" page (demo users excluded).

Cost = tokens × price. Prices are USD per 1M tokens, overridable in .env:
    OPENAI_PRICE_INPUT_PER_1M / OPENAI_PRICE_OUTPUT_PER_1M  (default: known price of OPENAI_MODEL)
    JEV_PRICE_INPUT_PER_1M / JEV_PRICE_OUTPUT_PER_1M        (default 0: set your TypeSafe plan's price)

Latency is measured from the email's own timestamp (Gmail internalDate):
    decision: email → classified
    alert:    email → urgent alert delivered (Telegram/WhatsApp)
    draft:    email → automatic reply draft in Gmail
Only emails that arrived while the agent was running count (≤ MAX_LATENCY); old backlog is ignored.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import and_, func, select

from agent.db import session_scope, utcnow
from agent.models import (ROLE_DEMO, GmailDraft, GmailMessage, JevResult, Notification, ThreadDecision,
                          UsageDaily, User)

# USD per 1M tokens (input, output). Check your provider's current pricing.
KNOWN_OPENAI_PRICES = {
    "gpt-5-nano": (0.05, 0.40),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-4o-mini": (0.15, 0.60),
}
MAX_LATENCY = timedelta(hours=6)


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def prices() -> dict:
    model = os.getenv("OPENAI_MODEL", "gpt-5-nano").strip() or "gpt-5-nano"
    o_in, o_out = KNOWN_OPENAI_PRICES.get(model, (0.0, 0.0))
    return {
        "openai_model": model,
        "openai_in": _float_env("OPENAI_PRICE_INPUT_PER_1M", o_in),
        "openai_out": _float_env("OPENAI_PRICE_OUTPUT_PER_1M", o_out),
        "jev_in": _float_env("JEV_PRICE_INPUT_PER_1M", 0.0),
        "jev_out": _float_env("JEV_PRICE_OUTPUT_PER_1M", 0.0),
    }


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile (p in 0..100)."""
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
    return ordered[k]


@dataclass
class Usage:
    days: int
    emails: int = 0  # messages classified (JEV, rules or fallback)
    jev_calls: int = 0
    drafts: int = 0
    alerts: int = 0
    jev_in: int = 0
    jev_out: int = 0
    openai_in: int = 0
    openai_out: int = 0
    cost_jev: float = 0.0
    cost_openai: float = 0.0
    daily: list[dict] = field(default_factory=list)
    per_user: list[dict] = field(default_factory=list)

    @property
    def cost(self) -> float:
        return self.cost_jev + self.cost_openai

    @property
    def cost_per_email(self) -> float | None:
        return self.cost / self.emails if self.emails else None


@dataclass
class Latency:
    name: str
    seconds: list[float]

    @property
    def n(self) -> int:
        return len(self.seconds)

    @property
    def p50(self) -> float | None:
        return percentile(self.seconds, 50)

    @property
    def p95(self) -> float | None:
        return percentile(self.seconds, 95)


def _real_user_ids(s) -> set[int]:
    return set(s.scalars(select(User.id).where(User.role != ROLE_DEMO)))


def _costs(pr: dict, jev_in: int, jev_out: int, oa_in: int, oa_out: int) -> tuple[float, float]:
    return ((jev_in * pr["jev_in"] + jev_out * pr["jev_out"]) / 1e6,
            (oa_in * pr["openai_in"] + oa_out * pr["openai_out"]) / 1e6)


def usage(days: int = 30, now=None) -> Usage:
    now = now or utcnow()
    since = now - timedelta(days=days)
    since_day = since.strftime("%Y-%m-%d")
    pr = prices()
    out = Usage(days=days)
    with session_scope() as s:
        real = _real_user_ids(s)
        names = dict(s.execute(select(User.id, User.name)).all())
        by_day: dict[str, dict] = {}
        by_user: dict[int, dict] = {}

        def bucket(store, key):
            return store.setdefault(key, {"emails": 0, "drafts": 0, "alerts": 0, "jev_calls": 0,
                                          "jev_in": 0, "jev_out": 0, "oa_in": 0, "oa_out": 0})

        for u in s.scalars(select(UsageDaily).where(UsageDaily.day >= since_day)):
            if u.user_id not in real:
                continue
            for store, key in ((by_day, u.day), (by_user, u.user_id)):
                b = bucket(store, key)
                b["jev_calls"] += u.jev_calls
                b["jev_in"] += u.jev_input_tokens
                b["jev_out"] += u.jev_output_tokens
                b["drafts"] += u.drafts
                b["oa_in"] += u.openai_input_tokens
                b["oa_out"] += u.openai_output_tokens
        for uid, created in s.execute(select(ThreadDecision.user_id, ThreadDecision.created_at).where(
                ThreadDecision.created_at >= since, ThreadDecision.source != "skip")):
            if uid in real:
                bucket(by_day, created.strftime("%Y-%m-%d"))["emails"] += 1
                bucket(by_user, uid)["emails"] += 1
        for uid, sent in s.execute(select(Notification.user_id, Notification.sent_at).where(
                Notification.status == "sent", Notification.kind == "urgent", Notification.sent_at >= since)):
            if uid in real:
                bucket(by_day, sent.strftime("%Y-%m-%d"))["alerts"] += 1
                bucket(by_user, uid)["alerts"] += 1

    def finish(b: dict) -> dict:
        cj, co = _costs(pr, b["jev_in"], b["jev_out"], b["oa_in"], b["oa_out"])
        return {**b, "cost_jev": cj, "cost_openai": co, "cost": cj + co}

    for day in sorted(by_day):
        out.daily.append({"day": day, **finish(by_day[day])})
    for uid, b in sorted(by_user.items()):
        out.per_user.append({"user": names.get(uid, f"#{uid}"), **finish(b)})
    for row in out.daily:
        out.emails += row["emails"]
        out.jev_calls += row["jev_calls"]
        out.drafts += row["drafts"]
        out.alerts += row["alerts"]
        out.jev_in += row["jev_in"]
        out.jev_out += row["jev_out"]
        out.openai_in += row["oa_in"]
        out.openai_out += row["oa_out"]
        out.cost_jev += row["cost_jev"]
        out.cost_openai += row["cost_openai"]
    return out


def latencies(days: int = 30, now=None) -> dict[str, Latency]:
    now = now or utcnow()
    since = now - timedelta(days=days)
    limit = MAX_LATENCY.total_seconds()

    def keep(rows) -> list[float]:
        vals = []
        for done_at, arrived in rows:
            if done_at and arrived:
                sec = (done_at - arrived).total_seconds()
                if 0 <= sec <= limit:
                    vals.append(sec)
        return vals

    with session_scope() as s:
        real = _real_user_ids(s)
        msg = and_(GmailMessage.user_id == ThreadDecision.user_id, GmailMessage.message_id == ThreadDecision.message_id)
        decision = keep(s.execute(
            select(ThreadDecision.created_at, GmailMessage.sent_at).join(GmailMessage, msg)
            .where(ThreadDecision.created_at >= since, ThreadDecision.source != "skip",
                   ThreadDecision.user_id.in_(real))))
        alert = keep(s.execute(
            select(func.min(Notification.sent_at), GmailMessage.sent_at)
            .join(GmailMessage, and_(GmailMessage.user_id == Notification.user_id,
                                     GmailMessage.message_id == Notification.dedupe_key))
            .where(Notification.kind == "urgent", Notification.status == "sent", Notification.sent_at >= since,
                   Notification.user_id.in_(real))
            .group_by(Notification.user_id, Notification.dedupe_key, GmailMessage.sent_at)))
        draft = keep(s.execute(
            select(GmailDraft.created_at, GmailMessage.sent_at)
            .join(GmailMessage, and_(GmailMessage.user_id == GmailDraft.user_id,
                                     GmailMessage.message_id == GmailDraft.reply_to_message_id))
            .where(GmailDraft.created_by == "auto", GmailDraft.created_at >= since, GmailDraft.user_id.in_(real))))
        jev = [ms / 1000 for ms in s.scalars(select(JevResult.latency_ms).where(
            JevResult.created_at >= since, JevResult.user_id.in_(real), JevResult.latency_ms > 0))]
    return {
        "decision": Latency("Email → classified", decision),
        "alert": Latency("Email → urgent alert delivered", alert),
        "draft": Latency("Email → auto draft in Gmail", draft),
        "jev": Latency("JEV call", jev),
    }


def fmt_seconds(sec: float | None) -> str:
    if sec is None:
        return "–"
    if sec < 60:
        return f"{sec:.1f} s" if sec < 10 else f"{sec:.0f} s"
    if sec < 3600:
        return f"{sec / 60:.1f} min"
    return f"{sec / 3600:.1f} h"


def fmt_usd(value: float | None) -> str:
    if value is None:
        return "–"
    if value == 0:
        return "$0"
    if value < 0.01:
        return f"${value:.5f}"
    return f"${value:,.2f}"
