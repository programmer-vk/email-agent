"""Policy engine: JEV probabilities + header signals → bucket, reason and flags. Pure functions only."""

import json
from dataclasses import asdict, dataclass, field, fields

from agent.classify.jev import JevAnswers
from agent.models import BUCKET_DNR, BUCKET_NOW, BUCKET_SKIP, BUCKET_TODAY

INTENT_LABELS = {
    "thank_you": "thank-you", "acknowledgement": "acknowledgement", "meeting_request": "meeting request",
    "meeting_change": "meeting change", "question": "question", "action_request": "action request",
    "approval_needed": "approval needed", "follow_up_reminder": "follow-up", "complaint": "complaint",
    "invoice_payment": "invoice / payment", "legal_contract": "legal / contract", "hr_personal": "HR / personal",
    "sales_pitch": "sales pitch", "newsletter_notification": "newsletter / notification", "other": "other",
}
URGENCY_LABELS = ["no rush", "within days", "today", "right now"]


@dataclass(frozen=True)
class Thresholds:
    # Screening → Do Not Respond
    automated_yes: float = 0.7  # is_automated ≥ → DNR
    needs_reply_no: float = 0.3  # needs_reply ≤ → DNR
    needs_reply_yes: float = 0.7  # between no and yes → DNR + "review"
    promo_intent_prob: float = 0.7  # sales_pitch / newsletter intent ≥ → DNR
    # Urgency → Respond Now
    now_p_urgent: float = 0.6  # P(top urgency level) ≥ → NOW
    # Intents that always get a draft (user asked: thank-you mails drafted too)
    always_reply_intents: tuple[str, ...] = ("thank_you",)
    always_reply_prob: float = 0.7
    # Flags
    intent_fits_min: float = 0.5
    intent_conf_min: float = 0.3
    sensitive_flag: float = 0.7  # real contract/HR asks score ~0.98; some newsletters ~0.5–0.6
    attachment_flag: float = 0.7
    # Future auto-send eligibility (not used to send in this phase)
    auto_intents: tuple[str, ...] = ("thank_you", "acknowledgement")
    auto_intent_prob: float = 0.85
    auto_simple_reply: float = 0.8
    auto_sensitive_max: float = 0.2
    auto_attachment_max: float = 0.3

    @classmethod
    def from_dict(cls, data: dict | None) -> "Thresholds":
        if not data:
            return cls()
        known = {f.name for f in fields(cls)}
        clean = {k: (tuple(v) if isinstance(v, list) else v) for k, v in data.items() if k in known}
        return cls(**clean)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Decision:
    bucket: str
    reason_code: str
    why: str
    source: str  # jev | rule | fallback | skip
    flags: list[str] = field(default_factory=list)
    auto_eligible: bool = False
    intent: str | None = None
    intent_prob: float | None = None
    urgency_score: float | None = None
    p_urgent: float | None = None
    needs_reply: float | None = None
    is_automated: float | None = None
    sensitive: float | None = None

    def to_dict(self) -> dict:
        return asdict(self)


# ---------- rules that don't need JEV ----------

def prescreen(signals: dict) -> Decision | None:
    """Obvious bulk mail from a no-reply sender: skip the JEV call (saves cost)."""
    bulk = signals.get("list_unsubscribe") or signals.get("bulk_precedence") or signals.get("auto_submitted")
    if signals.get("from_noreply") and bulk:
        return Decision(
            bucket=BUCKET_DNR, reason_code="rule_bulk_noreply", source="rule",
            why="Automated bulk email from a no-reply sender (unsubscribe/bulk headers).",
        )
    return None


def skip_decision() -> Decision:
    return Decision(bucket=BUCKET_SKIP, reason_code="user_replied_last", source="skip",
                    why="You sent the latest message; nothing to answer.")


def fallback(reason_code: str, why: str) -> Decision:
    """When JEV can't be used: put it where a human will look (never silently drop)."""
    return Decision(bucket=BUCKET_TODAY, reason_code=reason_code, source="fallback", why=why, flags=["review"])


# ---------- main decision ----------

def decide(a: JevAnswers, th: Thresholds = Thresholds()) -> Decision:
    needs_reply = a.noul("needs_reply")
    automated = a.noul("is_automated")
    sensitive = a.noul("sensitive")
    intent_label = INTENT_LABELS.get(a.intent, a.intent)
    level = round(a.urgency_score)
    urgency_text = URGENCY_LABELS[max(0, min(level, 3))]

    flags = []
    if a.noul("intent_fits", 1.0) < th.intent_fits_min or a.intent_confidence < th.intent_conf_min:
        flags.append("review")
    if sensitive >= th.sensitive_flag:
        flags.append("sensitive")
    if a.noul("needs_attachment") >= th.attachment_flag:
        flags.append("needs_attachment")

    auto_eligible = (
        a.intent in th.auto_intents
        and a.intent_prob >= th.auto_intent_prob
        and a.noul("simple_reply_ok") >= th.auto_simple_reply
        and sensitive <= th.auto_sensitive_max
        and a.noul("needs_attachment") <= th.auto_attachment_max
    )

    def make(bucket: str, code: str, why: str, extra_flags=()) -> Decision:
        return Decision(
            bucket=bucket, reason_code=code, why=why, source="jev",
            flags=list(dict.fromkeys([*flags, *extra_flags])), auto_eligible=auto_eligible and bucket != BUCKET_DNR,
            intent=a.intent, intent_prob=round(a.intent_prob, 3), urgency_score=round(a.urgency_score, 3),
            p_urgent=round(a.p_urgent, 3), needs_reply=round(needs_reply, 3), is_automated=round(automated, 3),
            sensitive=round(sensitive, 3),
        )

    # 1) Screen out what doesn't need a reply.
    if automated >= th.automated_yes:
        return make(BUCKET_DNR, "automated", f"Automated / bulk email ({automated:.2f}); {intent_label}.")
    if a.intent in ("sales_pitch", "newsletter_notification") and a.intent_prob >= th.promo_intent_prob:
        return make(BUCKET_DNR, "promo_intent", f"Looks like a {intent_label} ({a.intent_prob:.2f}).")
    always = a.intent in th.always_reply_intents and a.intent_prob >= th.always_reply_prob
    if not always:
        if needs_reply <= th.needs_reply_no:
            return make(BUCKET_DNR, "no_reply_needed", f"No reply expected (needs reply {needs_reply:.2f}); {intent_label}.")
        if needs_reply < th.needs_reply_yes:
            return make(BUCKET_DNR, "unsure_reply",
                        f"Unclear whether a reply is needed ({needs_reply:.2f}); {intent_label}. Please review.",
                        extra_flags=["review"])

    # 2) Needs a reply: how urgent?
    if a.p_urgent >= th.now_p_urgent:
        return make(BUCKET_NOW, "urgent",
                    f"{intent_label.capitalize()} ({a.intent_prob:.2f}); urgency: {urgency_text} (P={a.p_urgent:.2f}).")
    if always and needs_reply <= th.needs_reply_no:
        return make(BUCKET_TODAY, "always_reply_intent", f"{intent_label.capitalize()}: a short reply draft will be prepared.")
    return make(BUCKET_TODAY, "reply_today",
                f"{intent_label.capitalize()} ({a.intent_prob:.2f}); urgency: {urgency_text} (score {a.urgency_score:.1f}/3).")


def signals_json(signals: dict) -> str:
    return json.dumps(signals or {}, sort_keys=True)
