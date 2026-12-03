import streamlit as st

from agent import metrics
from agent.classify import baseline
from agent.classify.evaluate import (BUCKETS, LIST_NAMES, class_scores, compare, macro_f1, report_markdown,
                                     tune)
from agent.db import session_scope
from agent.services import app_settings
from ui import session

MIN_LABELS = 30


def _pct(v) -> str:
    return "–" if v is None else f"{v:.0%}"


def _scores_table(rep) -> list[dict]:
    return [{"list": LIST_NAMES[c], "precision": _pct(v["precision"]), "recall": _pct(v["recall"]),
             "F1": _pct(v["f1"]), "emails": v["support"]} for c, v in class_scores(rep).items()]


def _confusion(rep) -> list[dict]:
    return [{"truth ↓ / agent →": LIST_NAMES[t], **{LIST_NAMES[p]: rep.confusion[t][p] for p in BUCKETS}}
            for t in BUCKETS]


def render() -> None:
    user = session.require_user()
    if not user.is_admin:
        st.error("Admins only.")
        return
    st.title("🎯 Evaluation")
    st.caption("How well the agent sorts email, measured against your own labels (🏷️ Label page), and compared "
               "with a plain one-prompt LLM classifier.")

    with session_scope() as s:
        th = app_settings.load_thresholds(s)
    cmp = compare(th)
    a = cmp.agent
    if a.n == 0:
        st.info("No labelled emails yet. Open **🏷️ Label** and label at least 50 emails (a mix of urgent, "
                "normal and newsletters) to get meaningful numbers.")
        return
    if a.n < MIN_LABELS:
        st.warning(f"Only {a.n} labelled emails. Numbers become reliable from about {MIN_LABELS}–50.")

    # ---------- headline ----------
    scores = class_scores(a)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Accuracy", _pct(a.accuracy), help=f"{a.correct} of {a.n} labelled emails in the right list")
    c2.metric("Macro-F1", _pct(macro_f1(a)), help="Average F1 over the three lists")
    c3.metric("Respond Now recall", _pct(scores["now"]["recall"]), help="Share of truly urgent emails caught as urgent")
    c4.metric("Missed replies", a.critical, help="Needed a reply but sorted as Do Not Respond (the costly mistake)")
    st.caption(f"Late (urgent → Today): {a.late} · Over-attention (safe direction): {a.safe} · "
               f"{cmp.jev_share:.0%} of emails needed a JEV call; the rest were decided by free rules.")

    left, right = st.columns(2)
    with left:
        st.markdown("**Per list**")
        st.dataframe(_scores_table(a), hide_index=True, width="stretch")
    with right:
        st.markdown("**Confusion matrix** (rows: your label)")
        st.dataframe(_confusion(a), hide_index=True, width="stretch")

    # ---------- baseline ----------
    st.subheader("Agent vs. plain LLM")
    model = baseline.model_name()
    st.caption(f"Baseline: `{model}` with a single prompt that picks the list directly (no JEV, no policy rules). "
               "Runs only on labelled emails, only when you click.")
    if st.button(f"▶ Run baseline on new labelled emails ({model})"):
        bar = st.progress(0.0, text="Classifying with the baseline…")
        res = baseline.run(on_progress=lambda i, n: bar.progress(i / n, text=f"Baseline {i}/{n}…"))
        session.flash("success" if not res.errors else "warning",
                      f"Baseline: {res.done} classified, {res.skipped} skipped (already done or thread has newer "
                      f"mail), {res.errors} errors.")
        st.rerun()

    if cmp.baseline and cmp.agent_on_shared:
        pr = metrics.prices()
        s, b = cmp.agent_on_shared, cmp.baseline
        sa, sb = class_scores(s), class_scores(b)
        a_cost = (cmp.agent_tokens[0] * pr["jev_in"] + cmp.agent_tokens[1] * pr["jev_out"]) / 1e6 / cmp.shared
        b_cost = (cmp.baseline_tokens[0] * pr["openai_in"] + cmp.baseline_tokens[1] * pr["openai_out"]) / 1e6 / cmp.shared
        st.dataframe([
            {"metric": "Accuracy", "agent": _pct(s.accuracy), "baseline": _pct(b.accuracy)},
            {"metric": "Macro-F1", "agent": _pct(macro_f1(s)), "baseline": _pct(macro_f1(b))},
            {"metric": "Respond Now recall", "agent": _pct(sa["now"]["recall"]), "baseline": _pct(sb["now"]["recall"])},
            {"metric": "Missed replies (critical)", "agent": s.critical, "baseline": b.critical},
            {"metric": "Late (now → today)", "agent": s.late, "baseline": b.late},
            {"metric": "Classification cost / email", "agent": metrics.fmt_usd(a_cost),
             "baseline": metrics.fmt_usd(b_cost)},
        ], hide_index=True, width="stretch")
        st.caption(f"Same {cmp.shared} emails for both."
                   + ("" if pr["jev_in"] or pr["jev_out"] else " Agent cost excludes JEV pricing (set JEV_PRICE_*)."))
    else:
        st.caption("No baseline results yet.")

    # ---------- tuning ----------
    with st.expander("Tune thresholds on these labels"):
        st.caption("Grid search over the policy thresholds, without new JEV calls. Ranks by fewest missed replies, "
                   "then fewest late, then fewest errors.")
        if st.button("Find best thresholds"):
            best, rep = tune(_examples(), th)
            st.session_state["tuned"] = (best.to_dict(), rep.correct, rep.n, rep.critical, rep.late)
        tuned = st.session_state.get("tuned")
        if tuned:
            best, correct, n, critical, late = tuned
            changes = {k: (getattr(th, k), v) for k, v in best.items() if getattr(th, k, v) != v}
            st.markdown(f"Tuned: **{correct}/{n}** correct · missed replies {critical} · late {late}")
            st.write(changes or "Current thresholds are already the best.")
            if changes and st.button("Apply tuned thresholds", type="primary"):
                with session_scope() as s:
                    app_settings.put(s, app_settings.POLICY_THRESHOLDS, best, actor_id=user.id)
                st.session_state.pop("tuned", None)
                session.flash("success", "Applied. New emails use the tuned thresholds.")
                st.rerun()

    st.download_button("⬇ Download report (Markdown)", report_markdown(cmp, metrics.prices()),
                       file_name="evaluation.md", mime="text/markdown")


def _examples():
    from agent.classify.evaluate import load_examples

    return load_examples()
