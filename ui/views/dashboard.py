"""Triage dashboard: 🔴 Respond Now · 🟡 Respond Today · ⚪ Do Not Respond · ✔ Handled."""

import json
from datetime import timezone

import streamlit as st

from agent import automation, demo
from agent.classify.pipeline import classify_user
from agent.worker import worker_status
from agent.db import session_scope
from agent.drafts import service as drafts
from agent.gmail.client import GmailAuthError
from agent.gmail.sync import SyncBusy, sync_user, thread_state_for
from agent.models import JevResult, SyncState
from agent.services import gmail_oauth, triage
from ui import session

LISTS = {"now": "🔴 Respond Now", "today": "🟡 Respond Today", "dnr": "⚪ Do Not Respond"}
STATUS_LABEL = {"done": "✔ Done", "dismissed": "✖ Dismissed", "reviewed": "👁 Reviewed"}
FLAG_LABEL = {"review": "🔎 review", "sensitive": "🔒 sensitive", "needs_attachment": "📎 needs attachment"}


def _local(dt, fmt="%d %b %H:%M"):
    """Stored times are naive UTC; show them in the server's local time."""
    return dt.replace(tzinfo=timezone.utc).astimezone().strftime(fmt) if dt else "—"


# ---------- header: connection + sync ----------

def _gmail_status(user_id: int) -> tuple[bool, str | None]:
    with session_scope() as s:
        token = gmail_oauth.get_connection(s, user_id)
        if token is None:
            st.warning("Gmail not connected. Go to **My Settings → Connect Gmail**.")
            return False, None
        days = gmail_oauth.days_left(token)
        if token.status != "ok" or days <= 0:
            st.error(f"Gmail access for **{token.gmail_address}** has expired. Reconnect it in **My Settings**.")
            return False, token.gmail_address
        if days <= 1:
            st.warning("Your Gmail access expires within a day. Reconnect it in **My Settings**.")
        return True, token.gmail_address


def _sync_bar(user_id: int, can_sync: bool) -> None:
    with session_scope() as s:
        state = s.get(SyncState, user_id)
        info = (state.last_sync_at, state.last_error) if state else (None, None)
    c1, c2 = st.columns([3, 1], vertical_alignment="center")
    c1.caption(f"Last sync: {_local(info[0])}")
    if info[1]:
        c1.error(f"Last sync failed: {info[1]}")
    if c2.button("🔄 Sync & classify", disabled=not can_sync, width="stretch", type="primary"):
        try:
            with st.spinner("Reading your inbox (read-only)…"):
                synced = sync_user(user_id)
            bar = st.progress(0.0, text="Classifying with JEV…")
            result = classify_user(
                user_id, on_progress=lambda done, total: bar.progress(done / total, text=f"Classifying {done}/{total}…")
            )
            msg = f"{synced.summary()} · {result.summary()}"
            if result.errors:
                msg += f" · {len(result.errors)} error(s): {result.errors[0]}"
            session.flash("warning" if result.errors else "success", msg)
        except (GmailAuthError, SyncBusy) as exc:
            session.flash("error", str(exc))
        except Exception as exc:
            session.flash("error", f"Failed: {type(exc).__name__}: {exc}")
        st.session_state["inbox_fingerprint"] = _inbox_fingerprint(user_id)  # don't auto-reload over the message
        st.rerun()


# ---------- actions ----------

def _act(user_id: int, thread_id: str, *, move: str | None = None, status: str | None = None, note: str = "") -> None:
    with session_scope() as s:
        if move:
            triage.move(s, user_id, thread_id, move)
        if status:
            triage.set_status(s, user_id, thread_id, status)
    if note:
        st.toast(note)


def _move_menu(user_id: int, item, key: str) -> None:
    with st.popover("Move", width="stretch"):
        for bucket, label in LISTS.items():
            if bucket != item.bucket and st.button(label, key=f"{key}_mv_{bucket}", width="stretch"):
                _act(user_id, item.thread_id, move=bucket, note=f"Moved to {label}")
                st.rerun()


# ---------- thread view ----------

@st.dialog("Thread", width="large")
def _thread_dialog(user_id: int, gmail_address: str | None, item) -> None:
    st.markdown(f"### {item.subject}")
    st.caption(f"{item.sender} · {_local(item.last_message_at)} · {item.message_count} message(s)")
    st.markdown(f"**{LISTS.get(item.bucket, 'Not classified yet')}**" + (" (moved by you)" if item.moved else ""))
    if item.why:
        st.info(item.why)
    if item.flags:
        st.markdown(" ".join(f"`{FLAG_LABEL.get(f, f)}`" for f in item.flags))

    try:
        with st.spinner("Loading from Gmail…"):
            state = thread_state_for(user_id, item.thread_id)
    except GmailAuthError as exc:
        st.error(str(exc))
        return
    except Exception as exc:
        st.error(f"Couldn't load the thread: {type(exc).__name__}")
        return

    if state.earlier_messages:
        with st.expander(f"Earlier messages ({len(state.earlier_messages)} shown, trimmed)"):
            for m in state.earlier_messages:
                who = "You" if m["from_user"] else m["from"]
                st.markdown(f"**{who}** · {m['date']}")
                st.text(m["text"])
                st.divider()
    lm = state.latest_message
    st.markdown(f"**Latest: {lm['from']}** · {lm['date']}")
    st.text(lm["text"] or "(no text)")

    if state.attachments:
        st.markdown("**Attachments**")
        for a in state.attachments:
            st.markdown(f"- 📎 {a['filename']} ({a['size'] // 1024} KB)")
            if a.get("text_excerpt"):
                st.caption(a["text_excerpt"][:400])
    for img in state.images:
        if img.data:
            st.image(img.data, caption=img.filename, width=260)

    if item.jev_result_id:
        with session_scope() as s:
            jr = s.get(JevResult, item.jev_result_id)
            raw = json.loads(jr.raw_json) if jr else None
        if raw:
            with st.expander("JEV answers"):
                st.json(raw.get("answers", {}), expanded=1)
    with st.expander("Thread State (what JEV sees)"):
        st.json(state.to_state(), expanded=1)

    st.divider()
    _draft_section(user_id, item)
    if gmail_address and not demo.is_demo_user(user_id):
        url = f"https://mail.google.com/mail/?authuser={gmail_address}#all/{item.thread_id}"
        st.link_button("Open in Gmail ↗", url)


def _make_draft(user_id: int, thread_id: str) -> bool:
    try:
        with st.spinner("Writing the reply and saving it to Gmail Drafts…"):
            out = drafts.create_or_regenerate(user_id, thread_id)
    except (drafts.DraftError, GmailAuthError) as exc:
        st.error(str(exc))
        return False
    except Exception as exc:
        st.error(f"Couldn't create the draft: {type(exc).__name__}: {exc}")
        return False
    st.session_state[f"draft_text_{thread_id}"] = out.body
    st.toast("Draft saved in Gmail" if out.action == "created" else "Draft regenerated in Gmail")
    return True


def _draft_section(user_id: int, item) -> None:
    st.markdown("#### ✍️ Reply draft")
    if item.bucket == "dnr":
        st.caption("No draft for Do Not Respond. Move it to a reply list first if it needs an answer.")
        return
    existing = drafts.active_draft(user_id, item.thread_id)
    if existing is None:
        st.caption("Nothing is sent: the draft is saved in your Gmail Drafts, in this thread, for you to review.")
        if st.button("✍️ Draft reply", type="primary", key=f"dlg_draft_{item.thread_id}"):
            if _make_draft(user_id, item.thread_id):
                st.rerun()
        return

    text, state = st.session_state.pop(f"draft_text_{item.thread_id}", None), "ok"
    if text is None:
        try:
            text, state = drafts.read_draft_text(user_id, item.thread_id)
        except Exception as exc:
            st.warning(f"Couldn't load the draft from Gmail ({type(exc).__name__}).")
    if state == "gone":
        st.info("The draft is no longer in Gmail (sent or deleted).")
        if st.button("✍️ Draft again", key=f"dlg_redraft_{item.thread_id}"):
            if _make_draft(user_id, item.thread_id):
                st.rerun()
        return
    if existing.what:
        st.markdown(f"**What:** {existing.what}")
    if existing.reply_to_message_id != item.message_id:
        st.warning("A newer message arrived after this draft was written. Consider regenerating.")
    st.text_area("Draft (as it is in Gmail now)", text or "", height=220, disabled=True,
                 key=f"draft_view_{item.thread_id}_{existing.id}")
    if state == "edited":
        st.caption("✏️ You edited this draft in Gmail. Regenerate is disabled so your edits are kept.")
    c1, c2 = st.columns(2)
    if c1.button("🔁 Regenerate", disabled=state == "edited", key=f"dlg_regen_{item.thread_id}", width="stretch"):
        if _make_draft(user_id, item.thread_id):
            st.rerun()
    c2.caption(f"Saved {_local(existing.updated_at)} · {existing.model}")


# ---------- lists ----------

def _card(user_id: int, gmail_address: str | None, item, handled: bool = False, draft=None, timer=None) -> None:
    key = f"{item.thread_id}"
    with st.container(border=True):
        c1, c2 = st.columns([5, 2], vertical_alignment="top")
        with c1:
            unread = "● " if item.unread else ""
            st.markdown(f"{unread}**{item.subject}**")
            meta = f"{item.sender} · {_local(item.last_message_at)}"
            if item.message_count > 1:
                meta += f" · {item.message_count} msgs"
            if item.has_attachments:
                meta += " · 📎"
            st.caption(meta)
            if draft is not None and draft.what:
                st.markdown(f"**What:** {draft.what}")
            if item.why:
                st.markdown(f"<small>**Why:** {item.why}</small>", unsafe_allow_html=True)
            tags = [FLAG_LABEL.get(f, f) for f in item.flags]
            if draft is not None:
                tags.insert(0, "📝 draft ready in Gmail" + (" (older message)" if draft.reply_to_message_id != item.message_id else ""))
            elif timer is not None and timer.message_id == item.message_id and not handled:
                tags.insert(0, f"⏱ auto-draft at {_local(timer.action_at, '%H:%M')} unless you act first")
            if item.moved:
                tags.append("✋ moved by you")
            if item.stale:
                tags.append("⏳ new message: sync & classify")
            if item.bucket is None:
                tags.append("⏳ not classified yet")
            if handled:
                tags.append(STATUS_LABEL.get(item.status, item.status))
            if tags:
                st.caption(" · ".join(tags))
        with c2:
            if st.button("Open", key=f"{key}_open", width="stretch"):
                _thread_dialog(user_id, gmail_address, item)
            if not handled and item.bucket in ("now", "today") and draft is None:
                if st.button("✍️ Draft", key=f"{key}_draft", width="stretch", type="primary"):
                    if _make_draft(user_id, item.thread_id):
                        st.rerun()
            if handled:
                if st.button("↩ Reopen", key=f"{key}_reopen", width="stretch"):
                    _act(user_id, item.thread_id, status="open", note="Reopened")
                    st.rerun()
                return
            b1, b2 = st.columns(2)
            if item.bucket == "dnr":
                if b1.button("👁 Reviewed", key=f"{key}_rev", width="stretch", help="Agree: no reply needed"):
                    _act(user_id, item.thread_id, status="reviewed", note="Marked reviewed")
                    st.rerun()
            elif b1.button("✔ Done", key=f"{key}_done", width="stretch", help="Handled (e.g. replied in Gmail)"):
                _act(user_id, item.thread_id, status="done", note="Marked done")
                st.rerun()
            if b2.button("✖", key=f"{key}_dismiss", width="stretch", help="Dismiss: hide without handling"):
                _act(user_id, item.thread_id, status="dismissed", note="Dismissed")
                st.rerun()
            _move_menu(user_id, item, key)


PAGE = 20


def _list(user_id: int, gmail_address: str | None, items, empty: str, name: str, handled: bool = False,
          draft_map: dict | None = None, timer_map: dict | None = None) -> None:
    if not items:
        st.caption(empty)
        return
    shown_key = f"shown_{name}"
    shown = st.session_state.get(shown_key, PAGE)
    for item in items[:shown]:
        _card(user_id, gmail_address, item, handled=handled, draft=(draft_map or {}).get(item.thread_id),
              timer=(timer_map or {}).get(item.thread_id))
    if len(items) > shown:
        if st.button(f"Show more ({len(items) - shown} left)", key=f"more_{name}", width="stretch"):
            st.session_state[shown_key] = shown + PAGE
            st.rerun()


REFRESH_SECONDS = 30


def _demo_bar(user_id: int) -> None:
    """Demo only: explain, and let the visitor receive a new email the way the live worker would."""
    with st.container(border=True):
        c1, c2 = st.columns([3, 1.3], vertical_alignment="center")
        c1.markdown("**🧪 Demo inbox.** Fictional emails, sorted by the agent. Open a card to see *why* it was "
                    "sorted that way and the reply draft. Nothing is ever sent.")
        if c2.button("📨 Simulate a new email", type="primary", width="stretch"):
            subject = demo.simulate_new_email(user_id)
            if subject is None:
                session.flash("info", "That was the last scripted email. Sign out and start a new demo to reset.")
                st.rerun()
            sync_user(user_id)
            classify_user(user_id)
            with session_scope() as s:
                item = next((i for i in triage.list_items(s, user_id) if i.subject == subject), None)
            if item and item.bucket in ("now", "today"):
                drafts.create_or_regenerate(user_id, item.thread_id, created_by="auto")
            if item and item.bucket == "now":
                st.session_state["demo_alert"] = automation.urgent_text(item, None)
            label = {"now": "🔴 Respond Now", "today": "🟡 Respond Today", "dnr": "⚪ Do Not Respond"}
            session.flash("success", f"New email: “{subject}” → {label.get(item.bucket if item else None, 'sorted')}"
                          + (" · reply draft ready" if item and item.bucket in ("now", "today") else ""))
            st.session_state["inbox_fingerprint"] = _inbox_fingerprint(user_id)  # already showing the change
            st.rerun()
    alert = st.session_state.pop("demo_alert", None)
    if alert:
        st.warning("🔔 **In the real app this alert goes to your Telegram and WhatsApp now:**")
        st.code(alert, language=None)


def _inbox_fingerprint(user_id: int) -> tuple:
    """Changes whenever the worker syncs new mail, classifies, drafts or fires a timer."""
    from sqlalchemy import func, select

    from agent.models import DraftTimer, GmailDraft, GmailThread, ThreadDecision

    with session_scope() as s:
        return (
            s.scalar(select(func.max(GmailThread.updated_at)).where(GmailThread.user_id == user_id)),
            s.scalar(select(func.max(ThreadDecision.id)).where(ThreadDecision.user_id == user_id)),
            s.scalar(select(func.max(GmailDraft.id)).where(GmailDraft.user_id == user_id)),
            s.scalar(select(func.count()).select_from(DraftTimer).where(
                DraftTimer.user_id == user_id, DraftTimer.status == "pending")),
        )


@st.fragment(run_every=REFRESH_SECONDS)
def _auto_refresh(user_id: int) -> None:
    """Reload the inbox when the background worker changed something (no reload if nothing changed)."""
    key = "inbox_fingerprint"
    current = _inbox_fingerprint(user_id)
    previous = st.session_state.get(key)
    st.session_state[key] = current
    if previous is not None and previous != current:
        st.rerun(scope="app")


def render() -> None:
    user = session.require_user()
    st.title("📥 Inbox")
    _auto_refresh(user.id)
    if user.is_demo:
        _demo_bar(user.id)
    can_sync, gmail_address = _gmail_status(user.id)
    hb = worker_status()
    with session_scope() as s:
        cfg = automation.load_settings(s)
    if hb and hb["alive"]:
        delay = "immediately" if cfg.mode == "live" else f"after {cfg.dev_delay_minutes} min"
        st.caption(f"🤖 Automatic: syncs in the background; replies are drafted {delay} ({cfg.mode} mode).")
    else:
        st.caption("🤖 Background worker is not running, so sync and drafts are manual. "
                   + ("Start it with `python -m agent.worker`." if user.is_admin else "Contact your admin."))
    _sync_bar(user.id, can_sync)

    with session_scope() as s:
        items = triage.list_items(s, user.id)
    open_items = [i for i in items if i.status == "open"]
    by_list = {b: [i for i in open_items if i.bucket == b] for b in LISTS}
    unclassified = [i for i in open_items if i.bucket is None]
    handled = [i for i in items if i.status in triage.HANDLED]

    tab_names = [f"{LISTS['now']} ({len(by_list['now'])})", f"{LISTS['today']} ({len(by_list['today']) + len(unclassified)})",
                 f"{LISTS['dnr']} ({len(by_list['dnr'])})", f"✔ Handled ({len(handled)})"]
    draft_map = drafts.active_drafts(user.id)
    timer_map = automation.pending_timers(user.id)
    tabs = st.tabs(tab_names, key="inbox_tabs")
    with tabs[0]:
        _list(user.id, gmail_address, by_list["now"], "Nothing urgent. 🎉", "now", draft_map=draft_map,
              timer_map=timer_map)
    with tabs[1]:
        _list(user.id, gmail_address, by_list["today"] + unclassified, "Nothing to reply to today.", "today",
              draft_map=draft_map, timer_map=timer_map)
    with tabs[2]:
        st.caption("The agent thinks these need no reply. Mark them 👁 Reviewed when you agree, or move them.")
        _list(user.id, gmail_address, by_list["dnr"], "Nothing here.", "dnr")
    with tabs[3]:
        _list(user.id, gmail_address, handled, "Nothing handled yet.", "handled", handled=True, draft_map=draft_map)
