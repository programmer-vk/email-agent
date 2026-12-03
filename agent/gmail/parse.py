"""Parse Gmail API message JSON (format=full): headers, bodies, attachments, inline images."""

import base64
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import getaddresses, parseaddr

NOREPLY_RE = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon|postmaster|notifications?@)", re.I)


@dataclass
class AttachmentInfo:
    part_id: str
    filename: str
    mime_type: str
    size: int
    attachment_id: str | None  # None when the data is inline in the message JSON
    inline: bool  # inline image referenced from the HTML (Content-ID)
    content_id: str | None

    def to_dict(self) -> dict:
        return asdict(self)


def decode_b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def headers_of(part: dict) -> dict[str, str]:
    """Lower-cased header name -> first value."""
    out: dict[str, str] = {}
    for h in part.get("headers", []) or []:
        out.setdefault(h["name"].lower(), h["value"])
    return out


def walk(part: dict):
    yield part
    for child in part.get("parts", []) or []:
        yield from walk(child)


def _charset(part: dict) -> str:
    ctype = headers_of(part).get("content-type", "")
    m = re.search(r'charset="?([\w.-]+)"?', ctype, re.I)
    return m.group(1) if m else "utf-8"


def _decode_text(part: dict) -> str:
    data = (part.get("body") or {}).get("data")
    if not data:
        return ""
    raw = decode_b64(data)
    try:
        return raw.decode(_charset(part), errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def _is_attachment(part: dict) -> bool:
    disp = headers_of(part).get("content-disposition", "").lower()
    return bool(part.get("filename")) or disp.startswith("attachment")


def extract_bodies(payload: dict) -> tuple[str, str]:
    """Return (plain_text, html) from the non-attachment text parts."""
    plain, html = [], []
    for part in walk(payload):
        mime = (part.get("mimeType") or "").lower()
        if _is_attachment(part):
            continue
        if mime == "text/plain":
            plain.append(_decode_text(part))
        elif mime == "text/html":
            html.append(_decode_text(part))
    return "\n".join(p for p in plain if p.strip()), "\n".join(h for h in html if h.strip())


def extract_attachments(payload: dict) -> list[AttachmentInfo]:
    found = []
    for part in walk(payload):
        mime = (part.get("mimeType") or "").lower()
        if mime.startswith("multipart/"):
            continue
        hdrs = headers_of(part)
        body = part.get("body") or {}
        content_id = (hdrs.get("content-id") or hdrs.get("x-attachment-id") or "").strip("<> ") or None
        disp = hdrs.get("content-disposition", "").lower()
        is_inline_image = mime.startswith("image/") and (disp.startswith("inline") or (content_id and not disp.startswith("attachment")))
        if not (_is_attachment(part) or is_inline_image):
            continue
        if not (body.get("attachmentId") or body.get("data")):
            continue
        found.append(
            AttachmentInfo(
                part_id=part.get("partId", ""),
                filename=part.get("filename") or (f"inline-image.{mime.split('/')[-1]}" if is_inline_image else "attachment"),
                mime_type=mime,
                size=int(body.get("size") or 0),
                attachment_id=body.get("attachmentId"),
                inline=bool(is_inline_image),
                content_id=content_id,
            )
        )
    return found


def parse_address(value: str) -> tuple[str, str]:
    name, email = parseaddr(value or "")
    return name.strip().strip('"'), email.strip().lower()


def address_list(value: str) -> list[str]:
    return [email.lower() for _, email in getaddresses([value or ""]) if email]


def real_messages(thread: dict) -> list[dict]:
    """Messages of a thread, oldest first, WITHOUT unsent drafts.

    Gmail returns drafts inside threads (label DRAFT, "from" the user). Treating one as a message
    would make every drafted thread look like "you replied last".
    """
    msgs = [m for m in thread.get("messages", []) if "DRAFT" not in (m.get("labelIds") or [])]
    return sorted(msgs, key=lambda m: int(m.get("internalDate") or 0))


def internal_date(msg: dict) -> datetime:
    ms = int(msg.get("internalDate") or 0)
    return datetime.fromtimestamp(ms / 1000, timezone.utc).replace(tzinfo=None)


@dataclass
class MessageMeta:
    message_id: str
    thread_id: str
    from_name: str
    from_email: str
    to: list[str]
    cc: list[str]
    subject: str
    sent_at: datetime
    label_ids: list[str]
    snippet: str
    is_from_user: bool
    attachments: list[AttachmentInfo]
    automated_signals: dict
    rfc_message_id: str = ""  # Message-ID header (for In-Reply-To / References)
    references: str = ""
    reply_to: str = ""  # Reply-To address, if any


def automated_signals(hdrs: dict, from_email: str) -> dict:
    """Cheap header hints that an email is bulk/automated (used by later hard rules)."""
    precedence = hdrs.get("precedence", "").lower()
    auto_submitted = hdrs.get("auto-submitted", "").lower()
    return {
        "list_unsubscribe": "list-unsubscribe" in hdrs,
        "mailing_list": "list-id" in hdrs,
        "bulk_precedence": precedence in ("bulk", "list", "junk"),
        "auto_submitted": bool(auto_submitted) and auto_submitted != "no",
        "from_noreply": bool(NOREPLY_RE.search(from_email)),
    }


def message_meta(msg: dict, user_address: str) -> MessageMeta:
    payload = msg.get("payload") or {}
    hdrs = headers_of(payload)
    from_name, from_email = parse_address(hdrs.get("from", ""))
    labels = msg.get("labelIds", []) or []
    return MessageMeta(
        message_id=msg["id"],
        thread_id=msg.get("threadId", ""),
        from_name=from_name,
        from_email=from_email,
        to=address_list(hdrs.get("to", "")),
        cc=address_list(hdrs.get("cc", "")),
        subject=hdrs.get("subject", ""),
        sent_at=internal_date(msg),
        label_ids=labels,
        snippet=msg.get("snippet", ""),
        is_from_user="SENT" in labels or (bool(user_address) and from_email == user_address.lower()),
        attachments=extract_attachments(payload),
        automated_signals=automated_signals(hdrs, from_email),
        rfc_message_id=hdrs.get("message-id", "").strip(),
        references=hdrs.get("references", "").strip(),
        reply_to=parse_address(hdrs.get("reply-to", ""))[1],
    )
