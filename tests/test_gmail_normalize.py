from agent.gmail.normalize import (
    EARLIER_MAX_MESSAGES,
    IMAGE_MAX_BYTES,
    build_thread_state,
    clean_body,
    extract_attachment_text,
    html_to_text,
    strip_quoted,
    strip_signature,
)
from agent.gmail.parse import extract_attachments, extract_bodies, message_meta
from tests.gmail_fakes import (
    attachment_part,
    inline_image_part,
    make_docx,
    make_pdf,
    message,
    text_part,
    thread,
)

ME = "me@gmail.com"


def _fetcher(store):
    return lambda message_id, info: store[(message_id, info.attachment_id)]


# ---------- parsing ----------

def test_plain_and_html_bodies():
    m = message("m1", "t1", "Ann <ann@x.com>", plain="Plain body", html="<p>Html <b>body</b></p>")
    plain, html = extract_bodies(m["payload"])
    assert plain == "Plain body" and "<b>body</b>" in html


def test_html_only_is_converted_to_text():
    m = message("m1", "t1", "ann@x.com", plain=None, html="<div>Hello<br>World</div><style>x{}</style>")
    assert clean_body(m["payload"]) == "Hello\nWorld"


def test_non_utf8_charset():
    m = message("m1", "t1", "ann@x.com", plain=None)
    m["payload"]["parts"][0]["parts"] = [text_part("text/plain", "Café olé", charset="iso-8859-1")]
    assert clean_body(m["payload"]) == "Café olé"


def test_meta_sender_recipients_and_from_user():
    m = message("m1", "t1", '"Ann Lee" <Ann@X.com>', to="me@gmail.com, bob@y.com", subject="Hi")
    meta = message_meta(m, ME)
    assert (meta.from_name, meta.from_email) == ("Ann Lee", "ann@x.com")
    assert meta.to == ["me@gmail.com", "bob@y.com"] and not meta.is_from_user
    sent = message("m2", "t1", f"Me <{ME}>", labels=("SENT",))
    assert message_meta(sent, ME).is_from_user


def test_automated_signals():
    m = message(
        "m1", "t1", "no-reply@shop.com",
        headers_extra=[("List-Unsubscribe", "<mailto:u@shop.com>"), ("Precedence", "bulk")],
    )
    sig = message_meta(m, ME).automated_signals
    assert sig["list_unsubscribe"] and sig["bulk_precedence"] and sig["from_noreply"]
    assert not any(message_meta(message("m2", "t1", "ann@x.com"), ME).automated_signals.values())


def test_attachments_and_inline_images_detected():
    m = message(
        "m1", "t1", "ann@x.com",
        parts_extra=[
            attachment_part("invoice.pdf", "application/pdf", "a1", 1200),
            inline_image_part("image/png", "a2", 500),
        ],
    )
    found = {a.filename: a for a in extract_attachments(m["payload"])}
    assert found["invoice.pdf"].attachment_id == "a1" and not found["invoice.pdf"].inline
    assert found["inline-image.png"].inline and found["inline-image.png"].content_id == "img1"


# ---------- cleaning ----------

def test_strip_gmail_quote_and_angle_brackets():
    text = "Sounds good, see you then.\n\nOn Mon, 3 Nov 2026 at 10:00, Bob <bob@y.com> wrote:\n> Shall we meet?\n> Thanks"
    assert strip_quoted(text).strip() == "Sounds good, see you then."


def test_strip_wrapped_gmail_header():
    text = "Yes.\n\nOn Mon, 3 Nov 2026 at 10:00 AM Bob Smith <bob.smith@example.com>\nwrote:\n> old"
    assert strip_quoted(text).strip() == "Yes."


def test_strip_outlook_quote():
    text = "Approved.\n\nFrom: Bob <bob@y.com>\nSent: Monday, 3 Nov 2026 10:00\nTo: Me\nSubject: Approval\n\nPlease approve"
    assert strip_quoted(text).strip() == "Approved."


def test_strip_signatures():
    assert strip_signature("Thanks!\n-- \nBob\nCEO").strip() == "Thanks!"
    assert strip_signature("On my way\n\nSent from my iPhone").strip() == "On my way"


def test_html_gmail_quote_removed():
    html = '<div>New reply</div><div class="gmail_quote">On Mon Bob wrote:<blockquote>old</blockquote></div>'
    assert html_to_text(html) == "New reply"


# ---------- attachment text ----------

def test_pdf_docx_txt_extraction():
    assert "Invoice total 4200" in extract_attachment_text("a.pdf", "application/pdf", make_pdf("Invoice total 4200"))
    assert "Contract draft v2" in extract_attachment_text("c.docx", "application/octet-stream", make_docx("Contract draft v2"))
    assert extract_attachment_text("n.txt", "text/plain", b"hello") == "hello"
    assert extract_attachment_text("x.zip", "application/zip", b"PK") is None
    assert extract_attachment_text("bad.pdf", "application/pdf", b"not a pdf") is None


# ---------- Thread State ----------

def test_thread_state_full():
    store = {
        ("m3", "pdf1"): make_pdf("Total due 4200"),
        ("m3", "img1"): b"\x89PNG fake",
    }
    t = thread(
        "t1",
        message("m1", "t1", "Ann <ann@x.com>", subject="Invoice", plain="Please see the invoice."),
        message("m2", "t1", f"Me <{ME}>", to="ann@x.com", labels=("SENT",), plain="Thanks, checking."),
        message(
            "m3", "t1", "Ann <ann@x.com>", to=ME, cc="boss@x.com", subject="Re: Invoice",
            plain="Can you pay by Friday?\n\nOn Tue Ann wrote:\n> old stuff\n-- \nAnn",
            parts_extra=[
                attachment_part("invoice.pdf", "application/pdf", "pdf1", 900),
                inline_image_part("image/png", "img1", 10),
            ],
        ),
    )
    state = build_thread_state(t, "Me Person", ME, _fetcher(store))
    d = state.to_state()

    assert d["subject"] == "Invoice"
    assert d["user"] == {"name": "Me Person", "email": ME}
    assert d["participants"] == ["ann@x.com", "boss@x.com"]  # user excluded
    assert d["latest_message"]["text"] == "Can you pay by Friday?"
    assert d["latest_message"]["from"] == "Ann <ann@x.com>"
    assert [m["from_user"] for m in d["earlier_messages"]] == [False, True]
    assert d["attachments"] == [
        {"filename": "invoice.pdf", "mime_type": "application/pdf", "size": 900, "inline": False,
         "text_excerpt": "Total due 4200"}
    ]
    assert d["images"] == [{"filename": "inline-image.png", "mime_type": "image/png", "size": 10}]
    assert state.images[0].data == b"\x89PNG fake"  # bytes kept for JEV, not in the JSON
    assert not d["latest_from_user"] and d["message_count"] == 3


def test_thread_state_limits_and_latest_from_user():
    msgs = [message(f"m{i}", "t1", "ann@x.com", plain=f"msg {i} " + "x" * 2000) for i in range(7)]
    msgs.append(message("m9", "t1", ME, labels=("SENT",), plain="my reply"))
    state = build_thread_state(thread("t1", *msgs), "Me", ME)
    assert len(state.earlier_messages) == EARLIER_MAX_MESSAGES
    assert all(len(m["text"]) < 900 for m in state.earlier_messages)
    assert state.latest_from_user


def test_big_images_skipped_and_no_fetcher_ok():
    t = thread("t1", message(
        "m1", "t1", "ann@x.com",
        parts_extra=[attachment_part("photo.jpg", "image/jpeg", "big", IMAGE_MAX_BYTES + 1)],
    ))
    state = build_thread_state(t, "Me", ME)  # no fetcher: metadata only
    assert state.images == []
    assert state.attachments[0]["filename"] == "photo.jpg"


def test_strip_split_reply_header():
    text = (
        "Great, confirmed for Friday.\n\n"
        "On Thu, 26 Nov 2026 at 10:00\n"
        "      ,  Bob Smith <bob@example.com>  wrote:\n"
        "Can we meet Friday?"
    )
    assert strip_quoted(text).strip() == "Great, confirmed for Friday."


def test_reply_header_without_on_line():
    text = "Done.\n\n   ,  News Desk <desk@paper.com>  wrote:\nOld content"
    assert strip_quoted(text).strip() == "Done."


def test_wrote_in_normal_sentence_is_kept():
    text = "She wrote: the plan is fine.\nThanks"
    assert strip_quoted(text) == text
