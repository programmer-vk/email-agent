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


# ---------- metrics, baseline comparison and report (Evaluation page / CLI) ----------

LIST_NAMES = {BUCKET_NOW: "Respond Now", BUCKET_TODAY: "Respond Today", BUCKET_DNR: "Do Not Respond"}


def class_scores(rep: Report) -> dict[str, dict]:
    """Precision / recall / F1 / support per list, from the confusion matrix."""
    out = {}
    for c in BUCKETS:
        tp = rep.confusion[c][c]
        predicted = sum(rep.confusion[t][c] for t in BUCKETS)
        actual = sum(rep.confusion[c][p] for p in BUCKETS)
        precision = tp / predicted if predicted else None
        recall = tp / actual if actual else None
        f1 = (2 * precision * recall / (precision + recall)) if precision and recall else (0.0 if actual else None)
        out[c] = {"precision": precision, "recall": recall, "f1": f1, "support": actual}
    return out


def macro_f1(rep: Report) -> float | None:
    vals = [v["f1"] for v in class_scores(rep).values() if v["support"]]
    return sum(vals) / len(vals) if vals else None


def report_from_predictions(pairs: list[tuple[str, str]]) -> Report:
    """pairs: (truth, prediction)."""
    rep = Report()
    for truth, pred in pairs:
        rep.n += 1
        rep.confusion[truth][pred] += 1
        sev = severity(truth, pred)
        if sev == "ok":
            rep.correct += 1
        else:
            setattr(rep, sev, getattr(rep, sev) + 1)
    return rep


@dataclass
class Comparison:
    agent: Report  # on all labelled examples
    agent_on_shared: Report | None  # on the examples the baseline also classified
    baseline: Report | None
    baseline_model: str
    shared: int
    agent_tokens: tuple[int, int]  # JEV input/output tokens on the shared set
    baseline_tokens: tuple[int, int]
    jev_share: float  # fraction of examples that needed a JEV call (rest: free rules)


def compare(th: Thresholds, user_id: int | None = None, baseline_model: str | None = None) -> Comparison:
    from agent.classify import baseline as bl
    from agent.models import BaselineResult

    model = baseline_model or bl.model_name()
    examples = load_examples(user_id)
    agent_rep = evaluate(examples, th)
    with session_scope() as s:
        q = select(BaselineResult).where(BaselineResult.model == model)
        if user_id is not None:
            q = q.where(BaselineResult.user_id == user_id)
        base = {(b.user_id, b.message_id): b for b in s.scalars(q)}
        jev_tokens = {(j.user_id, j.message_id): (j.input_tokens, j.output_tokens)
                      for j in s.scalars(select(JevResult))}
    shared = [ex for ex in examples if (ex.user_id, ex.message_id) in base]
    agent_shared = evaluate(shared, th) if shared else None
    base_rep = report_from_predictions([(ex.truth, base[(ex.user_id, ex.message_id)].bucket) for ex in shared]) \
        if shared else None
    a_in = sum(jev_tokens.get((ex.user_id, ex.message_id), (0, 0))[0] for ex in shared)
    a_out = sum(jev_tokens.get((ex.user_id, ex.message_id), (0, 0))[1] for ex in shared)
    b_in = sum(base[(ex.user_id, ex.message_id)].input_tokens for ex in shared)
    b_out = sum(base[(ex.user_id, ex.message_id)].output_tokens for ex in shared)
    jev_share = sum(1 for ex in examples if ex.source == "jev") / len(examples) if examples else 0.0
    return Comparison(agent_rep, agent_shared, base_rep, model, len(shared), (a_in, a_out), (b_in, b_out), jev_share)


def _pct(v: float | None) -> str:
    return "–" if v is None else f"{v:.0%}"


def report_markdown(cmp: Comparison, prices: dict) -> str:
    """A shareable summary (e.g. docs/evaluation.md)."""
    a = cmp.agent
    scores = class_scores(a)
    lines = [
        "# Evaluation",
        "",
        f"Labelled emails: **{a.n}** (the user's own judgement of the right list).",
        "",
        "## Agent (JEV + policy)",
        "",
        f"- Accuracy: **{_pct(a.accuracy)}** · macro-F1: **{_pct(macro_f1(a))}**",
        f"- Missed replies (needed a reply, sorted as Do Not Respond): **{a.critical}**",
        f"- Late (urgent, sorted as Respond Today): **{a.late}** · Over-attention (safe direction): {a.safe}",
        f"- {cmp.jev_share:.0%} of emails needed a JEV call; the rest were decided by free rules",
        "",
        "| List | Precision | Recall | F1 | Emails |",
        "|---|---|---|---|---|",
    ]
    for c in BUCKETS:
        v = scores[c]
        lines.append(f"| {LIST_NAMES[c]} | {_pct(v['precision'])} | {_pct(v['recall'])} | {_pct(v['f1'])} | {v['support']} |")
    lines += ["", "Confusion matrix (rows = truth, columns = agent):", "",
              "| truth ↓ / agent → | " +" | ".join(LIST_NAMES[p] for p in BUCKETS) + " |",
              "|---|" + "---|" * len(BUCKETS)]
    for t in BUCKETS:
        lines.append(f"| {LIST_NAMES[t]} | " + " | ".join(str(a.confusion[t][p]) for p in BUCKETS) + " |")
    if cmp.baseline and cmp.agent_on_shared:
        b, s = cmp.baseline, cmp.agent_on_shared
        a_cost = (cmp.agent_tokens[0] * prices["jev_in"] + cmp.agent_tokens[1] * prices["jev_out"]) / 1e6
        b_cost = (cmp.baseline_tokens[0] * prices["openai_in"] + cmp.baseline_tokens[1] * prices["openai_out"]) / 1e6
        sa, sb = class_scores(s), class_scores(b)
        lines += [
            "", f"## Agent vs. plain LLM baseline (`{cmp.baseline_model}`, one prompt, no JEV/policy)", "",
            f"Same {cmp.shared} emails.", "",
            "| Metric | Agent | Baseline |", "|---|---|---|",
            f"| Accuracy | {_pct(s.accuracy)} | {_pct(b.accuracy)} |",
            f"| Macro-F1 | {_pct(macro_f1(s))} | {_pct(macro_f1(b))} |",
            f"| Respond Now recall | {_pct(sa[BUCKET_NOW]['recall'])} | {_pct(sb[BUCKET_NOW]['recall'])} |",
            f"| Missed replies (critical) | {s.critical} | {b.critical} |",
            f"| Late (now → today) | {s.late} | {b.late} |",
            f"| Classification cost per email | ${a_cost / cmp.shared:.6f} | ${b_cost / cmp.shared:.6f} |",
        ]
        if not (prices["jev_in"] or prices["jev_out"]):
            lines.append("\nAgent cost excludes JEV pricing (set `JEV_PRICE_*_PER_1M` to include it).")
    return "\n".join(lines) + "\n"
