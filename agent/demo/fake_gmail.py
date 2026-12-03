"""In-memory fake of the Gmail API: used by the public demo inbox and by the tests."""

import base64
import io
import itertools

import httplib2
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

_ts = itertools.count(1_760_000_000_000, 60_000)  # internalDate in ms, 1 minute apart


def b64(data) -> str:
    if isinstance(data, str):
        data = data.encode()
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def text_part(mime: str, text: str, charset: str = "utf-8") -> dict:
    return {
        "mimeType": mime,
        "filename": "",
        "headers": [{"name": "Content-Type", "value": f'{mime}; charset="{charset}"'}],
        "body": {"size": len(text), "data": b64(text.encode(charset))},
    }


def attachment_part(filename: str, mime: str, att_id: str, size: int) -> dict:
    return {
        "mimeType": mime,
        "filename": filename,
        "headers": [{"name": "Content-Disposition", "value": f'attachment; filename="{filename}"'}],
        "body": {"size": size, "attachmentId": att_id},
    }


def inline_image_part(mime: str, att_id: str, size: int, cid: str = "img1") -> dict:
    return {
        "mimeType": mime,
        "filename": "",
        "headers": [
            {"name": "Content-ID", "value": f"<{cid}>"},
            {"name": "Content-Disposition", "value": "inline"},
        ],
        "body": {"size": size, "attachmentId": att_id},
    }


def message(
    msg_id: str,
    thread_id: str,
    frm: str,
    to: str = "me@gmail.com",
    cc: str | None = None,
    subject: str = "Hello",
    plain: str | None = "Hi there",
    html: str | None = None,
    labels=("INBOX", "UNREAD"),
    parts_extra=(),
    headers_extra=(),
    snippet: str = "",
) -> dict:
    alt = []
    if plain is not None:
        alt.append(text_part("text/plain", plain))
    if html is not None:
        alt.append(text_part("text/html", html))
    body = {"mimeType": "multipart/alternative", "filename": "", "headers": [], "body": {"size": 0}, "parts": alt}
    payload = {
        "mimeType": "multipart/mixed",
        "filename": "",
        "headers": [
            {"name": "From", "value": frm},
            {"name": "To", "value": to},
            {"name": "Subject", "value": subject},
            *([{"name": "Cc", "value": cc}] if cc else []),
            *[{"name": k, "value": v} for k, v in headers_extra],
        ],
        "body": {"size": 0},
        "parts": [body, *parts_extra],
    }
    return {
        "id": msg_id,
        "threadId": thread_id,
        "labelIds": list(labels),
        "snippet": snippet or (plain or "")[:100],
        "internalDate": str(next(_ts)),
        "historyId": "1",
        "payload": payload,
    }


def thread(thread_id: str, *messages) -> dict:
    return {"id": thread_id, "historyId": "1", "messages": list(messages)}


def http_error(status: int) -> HttpError:
    return HttpError(httplib2.Response({"status": status}), b"error")


def make_pdf(text: str) -> bytes:
    """A tiny valid one-page PDF containing `text`."""
    stream = f"BT /F1 18 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 144] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def make_docx(text: str) -> bytes:
    import docx

    document = docx.Document()
    document.add_paragraph(text)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


# ---------- fake Gmail service ----------

class _Req:
    def __init__(self, fn):
        self.fn = fn

    def execute(self, num_retries=0):
        return self.fn()


class FakeGmail:
    """Just enough of the Gmail API for sync + normalize tests."""

    def __init__(self, address: str, history_id: int = 100, page_size: int = 2):
        self.address = address
        self.history_id = history_id
        self.page_size = page_size
        self.threads: dict[str, dict] = {}
        self.history_records: list[dict] = []
        self.attachments: dict[tuple[str, str], bytes] = {}
        self.refresh_error = False
        self.history_expired = False
        self.fetched: list[str] = []
        self.drafts: dict[str, dict] = {}  # draft id -> {"id", "message": {"id", "threadId", "raw"}}
        self._draft_seq = 0
        self.watches: list[dict] = []
        self.watch_error = False
        self.watch_expiration_ms = 0  # set by tests

    def user_edits_draft(self, draft_id: str) -> None:
        """Simulate an edit in Gmail: the draft gets a new message id."""
        self._draft_seq += 1
        self.drafts[draft_id]["message"]["id"] = f"edited{self._draft_seq}"

    # helpers for tests
    def put(self, t: dict) -> None:
        self.threads[t["id"]] = t

    def record(self, thread_id: str, msg_id: str = "m", key: str = "messagesAdded") -> None:
        self.history_id += 1
        self.history_records.append(
            {"id": str(self.history_id), key: [{"message": {"id": msg_id, "threadId": thread_id}}]}
        )

    def _check(self):
        if self.refresh_error:
            raise RefreshError("invalid_grant: Token has been expired or revoked.")

    # API surface
    def users(self):
        return _Users(self)


class _Users:
    def __init__(self, g: FakeGmail):
        self.g = g

    def getProfile(self, userId):
        def run():
            self.g._check()
            return {"emailAddress": self.g.address, "historyId": str(self.g.history_id)}
        return _Req(run)

    def watch(self, userId, body):
        def run():
            self.g._check()
            if self.g.watch_error:
                raise http_error(403)
            self.g.watches.append(body)
            return {"historyId": str(self.g.history_id), "expiration": str(self.g.watch_expiration_ms)}
        return _Req(run)

    def stop(self, userId):
        return _Req(lambda: self.g.watches.clear() or {})

    def threads(self):
        return _Threads(self.g)

    def history(self):
        return _History(self.g)

    def messages(self):
        return _Messages(self.g)

    def drafts(self):
        return _Drafts(self.g)


class _Drafts:
    def __init__(self, g):
        self.g = g

    def _new_msg(self, message, replaces: str | None = None):
        """Like real Gmail: the draft also shows up inside its thread as a DRAFT-labelled message."""
        self.g._draft_seq += 1
        msg_id = f"dm{self.g._draft_seq}"
        tid = message.get("threadId")
        if tid in self.g.threads:
            msgs = self.g.threads[tid]["messages"]
            if replaces:
                msgs[:] = [m for m in msgs if m["id"] != replaces]
            msgs.append(globals()["message"](msg_id, tid, self.g.address, labels=("DRAFT",), plain="draft"))
        return {"id": msg_id, "threadId": tid, "raw": message["raw"]}

    def create(self, userId, body):
        def run():
            self.g._check()
            self.g._draft_seq += 1
            did = f"d{self.g._draft_seq}"
            self.g.drafts[did] = {"id": did, "message": self._new_msg(body["message"])}
            return self.g.drafts[did]
        return _Req(run)

    def update(self, userId, id, body):
        def run():
            if id not in self.g.drafts:
                raise http_error(404)
            old_msg = self.g.drafts[id]["message"]["id"]
            self.g.drafts[id] = {"id": id, "message": self._new_msg(body["message"], replaces=old_msg)}
            return self.g.drafts[id]
        return _Req(run)

    def get(self, userId, id, format="full"):
        def run():
            if id not in self.g.drafts:
                raise http_error(404)
            d = self.g.drafts[id]
            import email
            mime = email.message_from_bytes(base64.urlsafe_b64decode(d["message"]["raw"] + "=="))
            text = mime.get_payload(decode=True).decode() if not mime.is_multipart() else ""
            payload = {"mimeType": "text/plain", "filename": "", "headers": [],
                       "body": {"size": len(text), "data": b64(text)}}
            return {"id": id, "message": {"id": d["message"]["id"], "threadId": d["message"]["threadId"],
                                          "payload": payload}}
        return _Req(run)


class _Threads:
    def __init__(self, g):
        self.g = g

    def list(self, userId, q=None, maxResults=100, pageToken=None):
        def run():
            self.g._check()
            inbox = [
                tid for tid, t in self.g.threads.items()
                if any("INBOX" in m["labelIds"] for m in t["messages"])
            ]
            start = int(pageToken or 0)
            page = inbox[start:start + self.g.page_size]
            resp = {"threads": [{"id": tid} for tid in page]}
            if start + self.g.page_size < len(inbox):
                resp["nextPageToken"] = str(start + self.g.page_size)
            return resp
        return _Req(run)

    def get(self, userId, id, format="full"):
        def run():
            self.g._check()
            if id not in self.g.threads:
                raise http_error(404)
            self.g.fetched.append(id)
            return self.g.threads[id]
        return _Req(run)


class _History:
    def __init__(self, g):
        self.g = g

    def list(self, userId, startHistoryId, pageToken=None, maxResults=500):
        def run():
            self.g._check()
            if self.g.history_expired:
                raise http_error(404)
            records = [r for r in self.g.history_records if int(r["id"]) > int(startHistoryId)]
            return {"history": records, "historyId": str(self.g.history_id)}
        return _Req(run)


class _Messages:
    def __init__(self, g):
        self.g = g

    def attachments(self):
        return self

    def get(self, userId, messageId, id):
        return _Req(lambda: {"data": b64(self.g.attachments[(messageId, id)])})
