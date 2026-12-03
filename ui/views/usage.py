import streamlit as st

from agent import metrics
from ui import session

PERIODS = {"7 days": 7, "30 days": 30, "90 days": 90}


def render() -> None:
    user = session.require_user()
    if not user.is_admin:
        st.error("Admins only.")
        return
    st.title("📈 Usage & performance")
    st.caption("How much the agent does, what it costs, and how fast it reacts. Demo accounts are excluded.")

    choice = st.segmented_control("Period", list(PERIODS), default="30 days", key="usage_period") or "30 days"
    days = PERIODS[choice]
    u = metrics.usage(days)
    lat = metrics.latencies(days)
    pr = metrics.prices()

    # ---------- headline numbers ----------
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Emails processed", f"{u.emails:,}", help="Messages classified (JEV, rules or fallback)")
    c2.metric("Total cost", metrics.fmt_usd(u.cost), help="JEV + OpenAI, from recorded tokens × price")
    c3.metric("Cost per email", metrics.fmt_usd(u.cost_per_email))
    c4.metric("Drafts · urgent alerts", f"{u.drafts:,} · {u.alerts:,}")

    c1, c2, c3, c4 = st.columns(4)
    for col, key in zip((c1, c2, c3, c4), ("alert", "draft", "decision", "jev")):
        item = lat[key]
        col.metric(f"{item.name} (p50)", metrics.fmt_seconds(item.p50),
                   help=f"p95 {metrics.fmt_seconds(item.p95)} · n={item.n}")
        col.caption(f"p95 {metrics.fmt_seconds(item.p95)} · n={item.n}")

    if pr["jev_in"] == 0 and pr["jev_out"] == 0:
        st.info("JEV cost shows as $0: set `JEV_PRICE_INPUT_PER_1M` / `JEV_PRICE_OUTPUT_PER_1M` in `.env` to your "
                "TypeSafe price to include it.")

    # ---------- trends (one measure per chart) ----------
    if u.daily:
        st.subheader("Per day")
        left, right = st.columns(2)
        with left:
            st.caption("Emails processed")
            st.bar_chart({r["day"]: r["emails"] for r in u.daily}, height=220, y_label="emails", x_label="")
        with right:
            st.caption("Cost (USD)")
            st.bar_chart({r["day"]: round(r["cost"], 6) for r in u.daily}, height=220, y_label="USD", x_label="")
        with st.expander("Table"):
            st.dataframe([{"day": r["day"], "emails": r["emails"], "JEV calls": r["jev_calls"],
                           "drafts": r["drafts"], "alerts": r["alerts"],
                           "JEV tokens": r["jev_in"] + r["jev_out"], "OpenAI tokens": r["oa_in"] + r["oa_out"],
                           "cost (USD)": round(r["cost"], 6)} for r in u.daily], hide_index=True, width="stretch")
    else:
        st.caption("No activity in this period yet.")

    # ---------- per user ----------
    if u.per_user:
        st.subheader("Per user")
        st.dataframe([{"user": r["user"], "emails": r["emails"], "drafts": r["drafts"], "alerts": r["alerts"],
                       "cost (USD)": round(r["cost"], 6),
                       "cost per email": metrics.fmt_usd(r["cost"] / r["emails"] if r["emails"] else None)}
                      for r in u.per_user], hide_index=True, width="stretch")

    # ---------- latency detail ----------
    st.subheader("Latency")
    st.dataframe([{"step": v.name, "p50": metrics.fmt_seconds(v.p50), "p95": metrics.fmt_seconds(v.p95),
                   "samples": v.n} for v in lat.values()], hide_index=True, width="stretch")
    st.caption("Measured from the email's Gmail timestamp. Only emails that arrived while the agent was running "
               "(handled within 6 h) count, so an old backlog doesn't distort the numbers. Dev mode adds the "
               "draft delay on purpose; use live mode for real draft latency.")

    with st.expander("Pricing used"):
        st.markdown(
            f"- OpenAI `{pr['openai_model']}`: ${pr['openai_in']}/1M input, ${pr['openai_out']}/1M output tokens\n"
            f"- JEV: ${pr['jev_in']}/1M input, ${pr['jev_out']}/1M output tokens\n"
            f"- Tokens: JEV {u.jev_in + u.jev_out:,} · OpenAI {u.openai_in + u.openai_out:,}\n\n"
            "Override with `OPENAI_PRICE_*_PER_1M` / `JEV_PRICE_*_PER_1M` in `.env`."
        )
