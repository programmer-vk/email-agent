"""Clean the model's text and build a threaded reply (MIME) for Gmail."""

import base64
import re
from email.message import EmailMessage

from agent.gmail.parse import MessageMeta

_SIGNOFF = re.compile(
    r"^(best( regards| wishes)?|kind regards|warm regards|warmest regards|regards|sincerely|"
    r"yours (truly|sincerely|faithfully)|cheers|many thanks|thanks( again| so much| a lot)?|"
    r"thank you( again| so much)?|respectfully|all the best|take care)\s*[,.!]*$",
    re.I,
)
_PLACEHOLDER = re.compile(
    r"^\[?\s*(your (full )?name|name|signature|your (title|position|company|contact (info|information)))\s*\]?\s*,?$",
    re.I,
)


def clean_body(body: str, user_name: str = "") -> str:
    """Remove a subject line and any trailing sign-off / signature / name the model still added."""
    lines = body.replace("\r\n", "\n").strip().split("\n")
    while lines and re.match(r"^\s*subject\s*:", lines[0], re.I):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)

    names = {n.lower() for n in (user_name, user_name.split(" ")[0] if user_name else "") if n}
    removed = 0
    while lines and removed < 5:
        last = lines[-1].strip()
        if not last:
            lines.pop()
            continue
        if _SIGNOFF.match(last) or _PLACEHOLDER.match(last) or last.lower().rstrip(",.") in names:
            lines.pop()
            removed += 1
            continue
        break
    return "\n".join(lines).strip()


def reply_target(metas: list[MessageMeta]) -> MessageMeta | None:
    """The latest message not written by the user (what we answer)."""
    for m in reversed(metas):
        if not m.is_from_user:
            return m
    return None


def recipients(target: MessageMeta, user_address: str) -> tuple[list[str], list[str]]:
    """Reply-all: sender (or Reply-To) in To; the other original recipients in Cc; never the user."""
    me = user_address.lower()
    to = [target.reply_to or target.from_email]
    cc = []
    for addr in [*target.to, *target.cc]:
        if addr and addr != me and addr not in to and addr not in cc:
            cc.append(addr)
    return [a for a in to if a and a != me], cc


def reply_subject(subject: str) -> str:
    subject = (subject or "").strip()
    return subject if re.match(r"^re\s*:", subject, re.I) else f"Re: {subject}".strip()


def build_reply_raw(target: MessageMeta, subject: str, user_address: str, body: str) -> str:
    to, cc = recipients(target, user_address)
    msg = EmailMessage()
    msg["From"] = user_address
    if to:
        msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = reply_subject(subject)
    if target.rfc_message_id:
        msg["In-Reply-To"] = target.rfc_message_id
        msg["References"] = f"{target.references} {target.rfc_message_id}".strip()
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()
