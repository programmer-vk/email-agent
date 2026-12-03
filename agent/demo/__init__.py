"""Public demo: a "Try the demo" visitor gets a private, short-lived account with a fictional inbox.

Safety and cost:
  * Demo users have role "demo". The background worker skips them: no timers, alerts or real Gmail.
  * Their "Gmail" is an in-memory fake (agent/demo/fake_gmail.py). No Google account is involved.
  * Classification uses canned JEV answers and drafts use canned text, so there are no paid API calls.
  * My Settings is read-only for them (no Telegram/WhatsApp/password changes).
  * Accounts and data are deleted after DEMO_TTL_MINUTES. At most DEMO_MAX_USERS exist at once.

Enable with DEMO_ENABLED=true.
"""

from __future__ import annotations

import os
import secrets
import threading
from datetime import timedelta, timezone

from sqlalchemy import delete, select

from agent.classify.jev import JevAnswers
from agent.db import session_scope, utcnow
from agent.demo.fake_gmail import FakeGmail, message, thread
from agent.drafts.writer import DraftText
from agent.models import ROLE_DEMO, GmailToken, User

TTL = timedelta(minutes=int(os.getenv("DEMO_TTL_MINUTES", "120")))
MAX_USERS = int(os.getenv("DEMO_MAX_USERS", "30"))
DEMO_NAME = "Alex Demo"

_lock = threading.Lock()
_mailboxes: dict[str, FakeGmail] = {}  # keyed by the demo's unique fake address (user ids can be reused)


def enabled() -> bool:
    return os.getenv("DEMO_ENABLED", "").strip().lower() in ("1", "true", "yes")


def is_demo_user(user_id: int | None) -> bool:
    if user_id is None:
        return False
    with session_scope() as s:  # no cache: ids of deleted demo users can be reused by real users
        return s.scalar(select(User.role).where(User.id == user_id)) == ROLE_DEMO


# ---------- fictional inbox ----------

UNSUB = [("List-Unsubscribe", "<mailto:unsubscribe@news.example.com>")]

# thread id: (from, subject, body, minutes ago, extra headers)
INBOX = {
    "outage": ("Priya Sharma <priya@acme-example.com>", "URGENT: Checkout API down, need go/no-go on rollback",
               "Hi Alex,\n\nCheckout has been failing for 20 minutes (500s on /pay). The team can roll back "
               "release 4.2 now, but it reverts the new pricing page. Can you approve the rollback? "
               "We need a decision in the next 30 minutes.\n\nPriya", 12, ()),
    "contract": ("Rahul Mehta <rahul@northwind-example.com>", "Vendor contract: signature needed before 5 PM today",
                 "Hi Alex,\n\nThe hosting renewal expires today. Please sign the attached contract before 5 PM "
                 "so we keep the current rate.\n\nThanks,\nRahul", 40, ()),
    "q3": ("Ann Lee <ann.lee@contoso-example.com>", "Can you share the Q3 report by Friday?",
           "Hi Alex,\n\nThe board deck is due Monday. Could you share the Q3 report by Friday? "
           "A draft is fine.\n\nThanks!\nAnn", 75, ()),
    "meeting": ("Daniel Kim <daniel@fabrikam-example.com>", "Sync on the onboarding redesign next week?",
                "Hey Alex,\n\nDo you have 30 minutes next Tuesday or Wednesday to go through the onboarding "
                "redesign? Happy to work around your calendar.\n\nDaniel", 130, ()),
    "invoice": ("Billing Team <billing@tailspin-example.com>", "Invoice #4821: question about line items",
                "Hello Alex,\n\nBefore we process invoice #4821, could you confirm whether the 3 extra seats "
                "should be billed from October or November?\n\nRegards,\nTailspin Billing", 210, ()),
    "thanks": ("Maria Garcia <maria@litware-example.com>", "Thanks for the quick turnaround!",
               "Alex, thanks a lot for turning the proposal around so fast. The client loved it!\n\nMaria", 300, ()),
    "digest": ("Product Weekly <digest@news.example.com>", "Your weekly product digest: 5 new features",
               "This week: dark mode, faster search, new integrations...", 360, UNSUB),
    "ci": ("CI Bot <noreply@ci-example.com>", "Build #482 passed on main", "All checks passed.", 420, ()),
    "seo": ("Jake <jake@growthhacks-example.com>", "Boost your organic traffic by 300% this quarter",
            "Hi there, I noticed your website could rank higher. We offer a proven SEO package...", 500, ()),
}

# "Simulate a new email" button: arrives one at a time, in this order
NEW_MAIL = [
    ("security", "Security Team <security@acme-example.com>", "Suspicious login on the admin account, confirm now",
     "Alex, we blocked a login to the admin console from an unknown device 5 minutes ago. Was this you? "
     "Please confirm right away so we can decide whether to lock the account.", ),
    ("lunch", "Sara Ito <sara@contoso-example.com>", "Lunch on Thursday?",
     "Hi Alex, are you free for lunch on Thursday? There's a new place near the office.", ),
    ("webinar", "Events <events@news.example.com>", "Last chance: register for our cloud webinar",
     "Seats are filling up for our free webinar on cloud cost optimization.", ),
]


def _answers(needs_reply=0.9, automated=0.05, intent="question", intent_prob=0.8, urgency=(0.1, 0.6, 0.2, 0.1),
             sensitive=0.1, simple=0.3, attachment=0.1) -> JevAnswers:
    probs = dict(enumerate(urgency))
    return JevAnswers(
        nouls={"needs_reply": needs_reply, "is_automated": automated, "sensitive": sensitive,
               "simple_reply_ok": simple, "needs_attachment": attachment, "intent_fits": 0.9},
        intent=intent, intent_probs={intent: intent_prob}, intent_confidence=0.7,
        urgency_score=sum(i * p for i, p in probs.items()), urgency_probs=probs, urgency_confidence=0.6,
        model="jev-demo", input_tokens=900, output_tokens=60,
        raw={"answers": {}, "model": "jev-demo", "usage": {"input_tokens": 900, "output_tokens": 60}},
    )


ANSWERS = {
    "outage": dict(urgency=(0.0, 0.0, 0.1, 0.9), intent="approval_needed", intent_prob=0.85, sensitive=0.3),
    "contract": dict(urgency=(0.0, 0.05, 0.25, 0.7), intent="legal_contract", sensitive=0.8, attachment=0.2),
    "q3": dict(urgency=(0.05, 0.6, 0.3, 0.05), intent="action_request", attachment=0.7),
    "meeting": dict(urgency=(0.1, 0.7, 0.15, 0.05), intent="meeting_request", intent_prob=0.9, simple=0.6),
    "invoice": dict(urgency=(0.1, 0.6, 0.25, 0.05), intent="invoice_payment", intent_prob=0.85, sensitive=0.6),
    "thanks": dict(needs_reply=0.6, urgency=(0.7, 0.25, 0.05, 0.0), intent="thank_you", intent_prob=0.9, simple=0.9),
    "digest": dict(needs_reply=0.05, automated=0.9, intent="newsletter_notification", intent_prob=0.95),
    "ci": dict(needs_reply=0.05, automated=0.95, intent="newsletter_notification", intent_prob=0.95),
    "seo": dict(needs_reply=0.1, automated=0.4, intent="sales_pitch", intent_prob=0.9),
    "security": dict(urgency=(0.0, 0.0, 0.05, 0.95), intent="action_request", intent_prob=0.85, sensitive=0.5),
    "lunch": dict(urgency=(0.3, 0.6, 0.1, 0.0), intent="meeting_request", intent_prob=0.85, simple=0.9),
    "webinar": dict(needs_reply=0.05, automated=0.9, intent="newsletter_notification", intent_prob=0.9),
}

DRAFTS = {
    "outage": ("Approve the rollback",
               "Hi Priya,\n\nApproved: please roll back release 4.2 now. We'll re-enable the pricing page once "
               "checkout is stable. Send me an update when /pay is back to normal.\n\nBest regards,"),
    "contract": ("Confirm you will sign before 5 PM",
                 "Hi Rahul,\n\nThanks for the reminder. I'll review and sign the contract before 5 PM today.\n\n"
                 "Best regards,"),
    "q3": ("Confirm the Q3 report will be shared by Friday",
           "Hi Ann,\n\nYes, I will share the Q3 report by Friday. I'll send the current draft on Thursday so you "
           "have time to review it before the board deck.\n\nBest regards,"),
    "meeting": ("Accept and propose a time",
                "Hi Daniel,\n\nHappy to go through the onboarding redesign. Tuesday at [time] works for me; "
                "please send an invite.\n\nBest regards,"),
    "invoice": ("Answer the billing question",
                "Hello,\n\nThe 3 extra seats should be billed from [month]. Let me know if you need anything "
                "else to process invoice #4821.\n\nBest regards,"),
    "thanks": ("Thank Maria back",
               "Hi Maria,\n\nThank you, great to hear the client liked it! Happy to help anytime.\n\nBest regards,"),
    "security": ("Confirm whether the login was you",
                 "Hi team,\n\nThat login was not me. Please lock the admin account and reset its sessions. "
                 "I'll be available for the follow-up.\n\nBest regards,"),
    "lunch": ("Accept the lunch invitation",
              "Hi Sara,\n\nThursday works for me, I'd love to try the new place. Shall we meet at [time]?\n\n"
              "Best regards,"),
}


def ask(state) -> tuple[JevAnswers, int]:
    """Canned JEV answers for the demo threads (no API call)."""
    return _answers(**ANSWERS.get(state.thread_id, {})), 140


def writer(state, intent=None, flags=None) -> DraftText:
    """Canned reply drafts (no API call)."""
    what, body = DRAFTS.get(state.thread_id, ("Reply", "Hi,\n\nThanks for your email. I'll get back to you "
                                                        "shortly.\n\nBest regards,"))
    return DraftText(what=what, body=body, model="gpt-5-nano (demo)", input_tokens=700, output_tokens=90)


def _now_ms() -> int:
    return int(utcnow().replace(tzinfo=timezone.utc).timestamp() * 1000)


def _mail(address: str, tid: str, frm: str, subject: str, body: str, minutes_ago: float, extra=()) -> dict:
    m = message(f"{tid}1", tid, frm, to=address, subject=subject, plain=body, headers_extra=list(extra))
    m["internalDate"] = str(int(_now_ms() - minutes_ago * 60_000))
    return thread(tid, m)


def _new_mailbox(address: str) -> FakeGmail:
    g = FakeGmail(address, page_size=50)
    for tid, (frm, subject, body, ago, extra) in INBOX.items():
        g.put(_mail(address, tid, frm, subject, body, ago, extra))
    return g


def mailbox(token: GmailToken) -> FakeGmail:
    """The demo user's fake Gmail (rebuilt if the process restarted)."""
    with _lock:
        g = _mailboxes.get(token.gmail_address)
        if g is None:
            g = _mailboxes[token.gmail_address] = _new_mailbox(token.gmail_address)
        return g


def simulate_new_email(user_id: int) -> str | None:
    """Deliver the next scripted email into the demo inbox. Returns its subject, or None when all arrived."""
    with session_scope() as s:
        token = s.scalar(select(GmailToken).where(GmailToken.user_id == user_id))
        g = mailbox(token)
    for tid, frm, subject, body in NEW_MAIL:
        if tid not in g.threads:
            g.put(_mail(g.address, tid, frm, subject, body, 0))
            g.record(tid, f"{tid}1")
            return subject
    return None


# ---------- accounts ----------

def cleanup(now=None) -> int:
    """Delete expired demo accounts (all their rows cascade). Returns how many were removed."""
    now = now or utcnow()
    with session_scope() as s:
        ids = set(s.scalars(select(User.id).where(User.role == ROLE_DEMO, User.created_at < now - TTL)))
        ids |= set(s.scalars(select(User.id).where(User.role == ROLE_DEMO).order_by(User.created_at.desc())
                             .offset(MAX_USERS - 1)))  # keep room for one more
        if ids:
            s.execute(delete(User).where(User.id.in_(ids)))
        live = set(s.scalars(select(GmailToken.gmail_address).join(User, User.id == GmailToken.user_id)
                             .where(User.role == ROLE_DEMO)))
    with _lock:
        for address in [a for a in _mailboxes if a not in live]:
            del _mailboxes[address]
    return len(ids)


def create_demo_user() -> int:
    """New private demo account with a synced, classified inbox and two ready drafts."""
    from agent.classify.pipeline import classify_user
    from agent.drafts import service as drafts
    from agent.gmail.sync import sync_user
    from agent.security import encrypt, hash_password

    cleanup()
    tag = secrets.token_hex(4)
    with session_scope() as s:
        user = User(email=f"demo-{tag}@demo.invalid", name=DEMO_NAME, role=ROLE_DEMO,
                    password_hash=hash_password(secrets.token_urlsafe(24)))
        s.add(user)
        s.flush()
        uid = user.id
        s.add(GmailToken(user_id=uid, gmail_address=f"alex.demo+{tag}@example.com",
                         encrypted_refresh_token=encrypt("demo"), status="ok",
                         scopes=" ".join(f"https://www.googleapis.com/auth/gmail.{x}"
                                         for x in ("readonly", "compose", "modify"))))
    sync_user(uid)
    classify_user(uid)
    for tid in ("q3", "meeting"):
        drafts.create_or_regenerate(uid, tid, created_by="user")
    return uid
