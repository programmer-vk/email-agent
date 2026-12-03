"""Label emails with the list they really belong to, measure the agent, tune thresholds (admin)."""

import json

import streamlit as st
from sqlalchemy import select

from agent.classify.evaluate import load_examples, evaluate, tune
from agent.classify.pipeline import current_decisions
from agent.db import session_scope
from agent.models import BUCKETS, GmailThread, JevResult
from agent.services import app_settings, labels
from ui import session

TARGET = 50
CHOICES = {"now": "🔴 Respond Now", "today": "🟡 Respond Today", "dnr": "⚪ Do Not Respond"}
PAGE_SIZE = 10


def _metrics(user_id: int, is_admin: bool) -> None:
    examples = load_examples(None if is_admin else user_id)
    with session_scope() as s:
        th = app_settings.load_thresholds(s)
    if not examples:
        st.info("No labels yet. Label emails below; results appear here.")
        return
    rep = evaluate(examples, th)
    c = st.columns(4)
    c[0].metric("Labelled", f"{rep.n}/{TARGET}")
    c[1].metric("Agent correct", f"{rep.accuracy:.0%}")
    c[2].metric("Missed replies (critical)", rep.critical, help="Needed a reply but the agent said Do Not Respond")
    c[3].metric("Urgent shown as Today", rep.late)
    with st.expander("Confusion matrix (rows = your label, columns = agent)"):
        st.table({CHOICES[t]: {CHOICES[p]: rep.confusion[t][p] for p in BUCKETS} for t in BUCKETS})

    if is_admin:
        with st.expander("🛠️ Tune thresholds (admin)"):
            st.caption("Re-runs the policy on stored JEV answers for all labelled emails. No new JEV calls.")
            st.json({k: getattr(th, k) for k in ("automated_yes", "needs_reply_no", "needs_reply_yes", "now_p_urgent")})
            if st.button("Find better thresholds"):
                best, best_rep = tune(examples, th)
                st.session_state["tuned"] = (best.to_dict(), best_rep.correct, best_rep.n, best_rep.critical, best_rep.late)
            tuned = st.session_state.get("tuned")
            if tuned:
                best, correct, n, critical, late = tuned
                st.write(f"Tuned: **{correct}/{n}** correct, critical {critical}, late {late}")
                st.json({k: best[k] for k in ("automated_yes", "needs_reply_no", "needs_reply_yes", "now_p_urgent")})
                if st.button("Apply tuned thresholds", type="primary"):
                    with session_scope() as s:
                        app_settings.put(s, app_settings.POLICY_THRESHOLDS, best, actor_id=session.require_user().id)
                    st.session_state.pop("tuned", None)
                    session.flash("success", "Thresholds applied. New emails use them.")
                    st.rerun()


def _rows(user_id: int) -> list[dict]:
    decisions = current_decisions(user_id)
    with session_scope() as s:
        done = labels.labels_for(s, user_id)
        threads = s.scalars(
            select(GmailThread).where(GmailThread.user_id == user_id, GmailThread.in_inbox.is_(True))
            .order_by(GmailThread.last_message_at.desc())
        ).all()
        out = []
        for t in threads:
            d = decisions.get(t.thread_id)
            if d is None or d.bucket not in BUCKETS or d.message_id != t.last_message_id:
                continue  # only label the current, classified message
            raw = None
            if d.jev_result_id:
                jr = s.get(JevResult, d.jev_result_id)
                raw = json.loads(jr.raw_json) if jr else None
            out.append({
                "thread_id": t.thread_id, "message_id": d.message_id,
                "from": t.last_sender_name or t.last_sender_email, "subject": t.subject or "(no subject)",
                "snippet": t.snippet, "bucket": d.bucket, "why": d.why, "flags": d.flags, "source": d.source,
                "label": done.get(d.message_id), "raw": raw,
            })
    return out


def _card(user_id: int, r: dict) -> None:
    with st.container(border=True):
        st.markdown(f"**{r['subject']}**  \n{r['from']}")
        st.caption(r["snippet"][:220])
        agent_says = CHOICES[r["bucket"]]
        st.markdown(f"Agent: **{agent_says}**: {r['why']}" + (f"  · flags: `{r['flags']}`" if r["flags"] else ""))
        if r["raw"]:
            with st.expander("JEV answers"):
                st.json({k: v for k, v in r["raw"].get("answers", {}).items()}, expanded=1)
        options = list(CHOICES)
        current = options.index(r["label"]) if r["label"] in options else None
        pick = st.radio("Where should it go?", options, index=current, format_func=CHOICES.get,
                        horizontal=True, key=f"lbl_{r['message_id']}")
        if pick and pick != r["label"]:
            with session_scope() as s:
                labels.set_label(s, user_id, r["thread_id"], r["message_id"], pick)
            st.rerun()


def render() -> None:
    user = session.require_user()
    st.title("🏷️ Label & measure")
    st.caption(
        f"Tell the agent where each email really belongs. Aim for about {TARGET} labels across all three lists. "
        "Your labels are used to measure accuracy and tune thresholds; nothing is sent."
    )
    _metrics(user.id, user.is_admin)
    st.divider()

    rows = _rows(user.id)
    if not rows:
        st.info("Nothing classified yet. Go to **Dashboard → Sync & classify** first.")
        return
    show = st.radio("Show", ["Unlabelled", "Labelled", "Disagreements", "All"], horizontal=True)
    if show == "Unlabelled":
        rows = [r for r in rows if not r["label"]]
    elif show == "Labelled":
        rows = [r for r in rows if r["label"]]
    elif show == "Disagreements":
        rows = [r for r in rows if r["label"] and r["label"] != r["bucket"]]
    st.caption(f"{len(rows)} email(s)")

    pages = max((len(rows) - 1) // PAGE_SIZE + 1, 1)
    page = st.number_input("Page", 1, pages, 1) if pages > 1 else 1
    for r in rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]:
        _card(user.id, r)
