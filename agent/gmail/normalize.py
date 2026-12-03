"""Turn a Gmail thread into a clean Thread State: the input for JEV and the draft writer."""

import io
import re
from dataclasses import asdict, dataclass, field
from typing import Callable

from bs4 import BeautifulSoup

from agent.gmail.parse import AttachmentInfo, extract_bodies, message_meta, real_messages

# Limits keep JEV/LLM input small and cheap.
LATEST_MAX_CHARS = 6000
EARLIER_MAX_CHARS = 800
EARLIER_MAX_MESSAGES = 4
ATTACHMENT_MAX_BYTES = 5 * 1024 * 1024
ATTACHMENT_MAX_COUNT = 3
ATTACHMENT_EXCERPT_CHARS = 1500
IMAGE_MAX_BYTES = 3 * 1024 * 1024
IMAGE_MAX_COUNT = 3
IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp"}
TEXT_TYPES = {"text/plain", "text/csv", "text/markdown", "application/json"}

# A function that downloads attachment bytes: (message_id, AttachmentInfo) -> bytes
Fetcher = Callable[[str, AttachmentInfo], bytes]


# ---------- text cleaning ----------

_QUOTE_HTML_SELECTORS = [
    ".gmail_quote", ".gmail_extra", "blockquote", "#appendonsend", "#divRplyFwdMsg",
    ".yahoo_quoted", "#mail-editor-reference-message-container",
]


_BLOCK_TAGS = ["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "section", "article", "header", "footer"]


def html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "head", "title"]):
        tag.decompose()
    for selector in _QUOTE_HTML_SELECTORS:  # quoted history in replies
        for tag in soup.select(selector):
            tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(_BLOCK_TAGS):  # block elements end a line
        block.append("\n")
    for cell in soup.find_all(["td", "th"]):
        cell.append(" ")
    return _tidy(soup.get_text(""))


_REPLY_HEADER_PATTERNS = [
    re.compile(r"^On\b[^\n]{0,300}(\n[^\n]{0,300})?\bwrote:\s*$", re.M),  # Gmail / Apple
    re.compile(r"^[^\n]{0,300}<[^<>\n]+@[^<>\n]+>\s*wrote:\s*$", re.M),  # "..., Name <a@b.c> wrote:" (date split off)
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}", re.M | re.I),  # Outlook classic
    re.compile(r"^_{8,}\s*\nFrom:", re.M),  # Outlook separator line
    re.compile(r"^From:\s[^\n]+\n(Sent|Date):\s", re.M),  # Outlook header block
]
_SIGNATURE_PATTERNS = [
    re.compile(r"^--\s*$", re.M),  # standard "-- " delimiter
    re.compile(r"^Sent from my (iPhone|iPad|Android|Samsung|mobile)[^\n]*$", re.M | re.I),
    re.compile(r"^Get Outlook for (iOS|Android)[^\n]*$", re.M | re.I),
]


def strip_quoted(text: str) -> str:
    """Remove the quoted earlier conversation from a reply."""
    cut = len(text)
    for pattern in _REPLY_HEADER_PATTERNS:
        m = pattern.search(text)
        if m and m.start() > 0:  # never cut the whole message
            cut = min(cut, m.start())
    # A header split over lines ("On Thu, 26 Nov 2026 at 10:00" / ", Bob <b@x> wrote:"): include the "On" line.
    before = text[:cut].rstrip("\n").rsplit("\n", 1)
    if len(before) == 2 and re.match(r"\s*On\b", before[1]):
        cut = len(before[0]) + 1
    text = text[:cut]
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    return "\n".join(lines)


def strip_signature(text: str) -> str:
    cut = len(text)
    for pattern in _SIGNATURE_PATTERNS:
        m = pattern.search(text)
        if m and m.start() > 0:
            cut = min(cut, m.start())
    return text[:cut]


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\xa0", " ")
    text = "\n".join(ln.rstrip() for ln in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + " …[truncated]"


def clean_body(payload: dict) -> str:
    plain, html = extract_bodies(payload)
    text = plain if plain.strip() else (html_to_text(html) if html else "")
    return _tidy(strip_signature(strip_quoted(_tidy(text))))


# ---------- attachments ----------

def extract_attachment_text(filename: str, mime_type: str, data: bytes) -> str | None:
    name = filename.lower()
    try:
        if mime_type == "application/pdf" or name.endswith(".pdf"):
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            return _tidy("\n".join((p.extract_text() or "") for p in reader.pages[:5]))
        if name.endswith(".docx") or "wordprocessingml" in mime_type:
            import docx

            document = docx.Document(io.BytesIO(data))
            return _tidy("\n".join(p.text for p in document.paragraphs))
        if mime_type in TEXT_TYPES or name.endswith((".txt", ".csv", ".md", ".json")):
            return _tidy(data.decode("utf-8", errors="replace"))
    except Exception:
        return None
    return None


# ---------- Thread State ----------

@dataclass
class ImageRef:
    filename: str
    mime_type: str
    size: int
    data: bytes | None = field(default=None, repr=False)


@dataclass
class ThreadState:
    thread_id: str
    subject: str
    user: dict
    participants: list[str]
    signals: dict
    latest_message: dict
    earlier_messages: list[dict]
    attachments: list[dict]
    images: list[ImageRef]
    latest_from_user: bool
    message_count: int

    def to_state(self) -> dict:
        """JSON-safe dict for JEV / the draft writer. Image bytes are sent separately."""
        d = asdict(self)
        d["images"] = [{"filename": i.filename, "mime_type": i.mime_type, "size": i.size} for i in self.images]
        return d


def _message_view(meta, text: str, limit: int) -> dict:
    sender = f"{meta.from_name} <{meta.from_email}>" if meta.from_name else meta.from_email
    return {
        "from": sender,
        "date": meta.sent_at.strftime("%Y-%m-%d %H:%M UTC"),
        "from_user": meta.is_from_user,
        "text": truncate(text, limit),
    }


def build_thread_state(
    thread: dict,
    user_name: str,
    user_address: str,
    fetch: Fetcher | None = None,
) -> ThreadState:
    """thread: Gmail threads.get(format='full') JSON. fetch: downloads attachment bytes (optional)."""
    messages = real_messages(thread)
    if not messages:
        raise ValueError("thread has no messages")
    metas = [message_meta(m, user_address) for m in messages]
    latest_msg, latest = messages[-1], metas[-1]

    participants = []
    for meta in metas:
        for addr in [meta.from_email, *meta.to, *meta.cc]:
            if addr and addr != user_address.lower() and addr not in participants:
                participants.append(addr)

    earlier = [
        _message_view(meta, clean_body(msg.get("payload") or {}), EARLIER_MAX_CHARS)
        for msg, meta in list(zip(messages, metas))[:-1][-EARLIER_MAX_MESSAGES:]
    ]

    attachments, images = [], []
    for info in latest.attachments:
        is_image = info.mime_type in IMAGE_TYPES
        entry = {"filename": info.filename, "mime_type": info.mime_type, "size": info.size, "inline": info.inline}
        if is_image:
            if len(images) < IMAGE_MAX_COUNT and info.size <= IMAGE_MAX_BYTES:
                data = _safe_fetch(fetch, latest.message_id, info)
                images.append(ImageRef(info.filename, info.mime_type, info.size, data))
            if info.inline:
                continue  # inline images are shown to JEV as images, not listed as files
        elif fetch and len(attachments) < ATTACHMENT_MAX_COUNT and info.size <= ATTACHMENT_MAX_BYTES:
            data = _safe_fetch(fetch, latest.message_id, info)
            text = extract_attachment_text(info.filename, info.mime_type, data) if data else None
            if text:
                entry["text_excerpt"] = truncate(text, ATTACHMENT_EXCERPT_CHARS)
        attachments.append(entry)

    return ThreadState(
        thread_id=thread.get("id", latest.thread_id),
        subject=metas[0].subject or latest.subject,
        user={"name": user_name, "email": user_address},
        participants=participants,
        signals=latest.automated_signals,
        latest_message=_message_view(latest, clean_body(latest_msg.get("payload") or {}), LATEST_MAX_CHARS),
        earlier_messages=earlier,
        attachments=attachments,
        images=images,
        latest_from_user=latest.is_from_user,
        message_count=len(messages),
    )


def _safe_fetch(fetch: Fetcher | None, message_id: str, info: AttachmentInfo) -> bytes | None:
    if fetch is None:
        return None
    try:
        return fetch(message_id, info)
    except Exception:
        return None
