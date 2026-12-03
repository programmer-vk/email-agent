"""Measure decisions against the user's labels, and tune thresholds offline (no new JEV calls).

Error severity (what "mistakes go to the safer bucket" means):
  critical: needs a reply (now/today) but predicted Do Not Respond, so it could be missed
  late:     truly urgent (now) but predicted today
  safe:     over-attention (dnr→today/now, today→now), so a human still sees it
"""

import itertools
import json
from dataclasses import dataclass, field, replace

from sqlalchemy import select

from agent.classify import policy
from agent.classify.jev import JevAnswers
from agent.classify.policy import Thresholds
from agent.db import session_scope
from agent.models import BUCKETS, BUCKET_DNR, BUCKET_NOW, BUCKET_TODAY, JevResult, Label, ThreadDecision


@dataclass
class Example:
    user_id: int
    thread_id: str
    message_id: str
    truth: str
    source: str  # jev | rule | fallback
    fixed_bucket: str  # bucket from the stored decision (used when no JEV answers)
    answers: JevAnswers | None


@dataclass
class Report:
    n: int = 0
    correct: int = 0
    critical: int = 0
    late: int = 0
    safe: int = 0
    confusion: dict = field(default_factory=lambda: {t: {p: 0 for p in BUCKETS} for t in BUCKETS})
    mistakes: list[dict] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return self.correct / self.n if self.n else 0.0

    def key(self) -> tuple:
        """Lower is better: fewest critical, then late, then total errors."""
        return (self.critical, self.late, self.n - self.correct)


def severity(truth: str, pred: str) -> str:
    if truth == pred:
        return "ok"
    if truth in (BUCKET_NOW, BUCKET_TODAY) and pred == BUCKET_DNR:
        return "critical"
    if truth == BUCKET_NOW and pred == BUCKET_TODAY:
        return "late"
    return "safe"


def load_examples(user_id: int | None = None) -> list[Example]:
    """Labels joined with the decision for the same message (and its raw JEV answers)."""
    with session_scope() as s:
        q = select(Label)
        if user_id is not None:
            q = q.where(Label.user_id == user_id)
        examples = []
        for label in s.scalars(q):
            dec = s.scalar(
                select(ThreadDecision)
                .where(ThreadDecision.user_id == label.user_id, ThreadDecision.message_id == label.message_id)
                .order_by(ThreadDecision.id.desc())
            )
            if dec is None or dec.bucket not in BUCKETS:
                continue
            answers = None
            if dec.jev_result_id:
                jr = s.get(JevResult, dec.jev_result_id)
                answers = JevAnswers.from_raw(json.loads(jr.raw_json)) if jr else None
            examples.append(Example(label.user_id, label.thread_id, label.message_id, label.bucket,
                                    dec.source, dec.bucket, answers))
    return examples


def evaluate(examples: list[Example], th: Thresholds) -> Report:
    rep = Report()
    for ex in examples:
        pred = policy.decide(ex.answers, th).bucket if ex.answers is not None else ex.fixed_bucket
        rep.n += 1
        rep.confusion[ex.truth][pred] += 1
        sev = severity(ex.truth, pred)
        if sev == "ok":
            rep.correct += 1
            continue
        setattr(rep, sev, getattr(rep, sev) + 1)
        rep.mistakes.append({"thread_id": ex.thread_id, "truth": ex.truth, "pred": pred,
                             "severity": sev, "source": ex.source})
    return rep


GRID = {
    "automated_yes": [0.5, 0.6, 0.7, 0.8, 0.9],
    "needs_reply_no": [0.15, 0.2, 0.3, 0.4],
    "needs_reply_yes": [0.5, 0.6, 0.7, 0.8],
    "now_p_urgent": [0.4, 0.5, 0.6, 0.7, 0.8],
}


def tune(examples: list[Example], base: Thresholds) -> tuple[Thresholds, Report]:
    """Grid search over the main thresholds. Ties prefer values closest to the current ones."""
    def distance(th: Thresholds) -> float:
        return sum(abs(getattr(th, k) - getattr(base, k)) for k in GRID)

    best_th, best_rep = base, evaluate(examples, base)
    for values in itertools.product(*GRID.values()):
        cand = replace(base, **dict(zip(GRID, values)))
        if cand.needs_reply_no >= cand.needs_reply_yes:
            continue
        rep = evaluate(examples, cand)
        if (rep.key(), distance(cand)) < (best_rep.key(), distance(best_th)):
            best_th, best_rep = cand, rep
    return best_th, best_rep
