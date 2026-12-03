import os

import streamlit as st

from agent.db import session_scope
from agent.models import User
from agent.notify import channels
from agent.notify import service as notify
from agent.notify.channels import ChannelError
from agent.security import ValidationError
from agent.services import auth, gmail_oauth
from ui import session


def _snapshot(user_id: int) -> dict | None:
    with session_scope() as s:
        t = gmail_oauth.get_connection(s, user_id)
        if t is None:
            return None
        return {
            "address": t.gmail_address,
            "status": t.status,
            "scopes": t.scopes.split(),
            "connected_at": t.connected_at,
            "days_left": gmail_oauth.days_left(t),
            "last_checked_at": t.last_checked_at,
            "last_error": t.last_error,
        }


def _start_connect(user_id: int) -> None:
    try:
        with session_scope() as s:
            st.session_state["oauth_url"] = gmail_oauth.start_connect(s, s.get(User, user_id))
    except gmail_oauth.GmailConnectError as exc:
        st.error(str(exc))


def _google_link() -> None:
    url = st.session_state.get("oauth_url")
    if url:
        st.link_button("Continue to Google sign-in ↗", url, type="primary")
        st.caption(
            "Opens Google in a new tab. Choose your Gmail, click **Continue** on the "
            "\"unverified app\" screen, and **tick every permission**. You'll come back to this app."
        )


def _gmail_section(user_id: int) -> None:
    st.subheader("Gmail")
    g = _snapshot(user_id)

    if g is None:
        st.write("Not connected. The agent will ask Google for these permissions:")
        for label in gmail_oauth.SCOPE_LABELS.values():
            st.markdown(f"- ✅ {label}")
        st.markdown("- 🚫 Send email: **not requested** (the agent only creates drafts)")
        if st.button("Connect Gmail", type="primary"):
            _start_connect(user_id)
        _google_link()
        return

    expired = g["status"] != "ok" or g["days_left"] <= 0
    with st.container(border=True):
        c1, c2 = st.columns([2, 1])
        with c1:
            icon = "❌" if expired else "✅"
            st.markdown(f"{icon} **{g['address']}**")
            st.caption(f"Connected {g['connected_at']:%d %b %Y %H:%M} UTC")
            granted = [gmail_oauth.SCOPE_LABELS[sc] for sc in g["scopes"] if sc in gmail_oauth.SCOPE_LABELS]
            st.caption("Permissions: " + ", ".join(granted))
        with c2:
            if expired:
                st.error("Access expired: reconnect")
            else:
                days = max(g["days_left"], 0)
                st.metric("Access expires in", f"{days:.1f} days")
                ttl = 7
                st.progress(min(days / ttl, 1.0))
        if g["last_error"]:
            st.warning(g["last_error"])
        if not expired and g["days_left"] <= 1:
            st.warning("Expires within a day. Click **Reconnect** to renew it for another 7 days.")

    b1, b2, b3 = st.columns(3)
    if b1.button("Test connection", width="stretch"):
        with session_scope() as s:
            ok = gmail_oauth.check_connection(s, gmail_oauth.get_connection(s, user_id))
        session.flash("success" if ok else "error", "Gmail connection works." if ok else "Gmail check failed (see below).")
        st.rerun()
    if b2.button("Reconnect", width="stretch"):
        _start_connect(user_id)
    if b3.button("Disconnect", width="stretch"):
        st.session_state["confirm_disconnect"] = True
    _google_link()

    if st.session_state.get("confirm_disconnect"):
        st.warning("Disconnect Gmail? The agent stops working for you until you connect again.")
        y, n = st.columns(2)
        if y.button("Yes, disconnect", type="primary", width="stretch"):
            with session_scope() as s:
                gmail_oauth.disconnect(s, user_id)
            st.session_state.pop("confirm_disconnect", None)
            session.flash("success", "Gmail disconnected.")
            st.rerun()
        if n.button("Cancel", width="stretch"):
            st.session_state.pop("confirm_disconnect", None)
            st.rerun()


def _password_section(user_id: int) -> None:
    st.subheader("Account")
    with st.form("change_password", clear_on_submit=True):
        current = st.text_input("Current password", type="password")
        new = st.text_input("New password (min 8 characters)", type="password")
        confirm = st.text_input("Repeat new password", type="password")
        submitted = st.form_submit_button("Change password")
    if submitted:
        if new != confirm:
            st.error("New passwords don't match.")
            return
        try:
            with session_scope() as s:
                auth.change_password(s, s.get(User, user_id), current, new)
            st.success("Password changed.")
        except ValidationError as exc:
            st.error(str(exc))


def _target_snapshot(user_id: int) -> dict:
    with session_scope() as s:
        return {
            ch: {"address": t.address, "enabled": t.enabled, "verified": t.verified_at is not None,
                 "has_key": bool(t.encrypted_key)}
            for ch, t in notify.get_targets(s, user_id).items()
        }


def _channel_controls(user_id: int, channel: str, info: dict) -> None:
    c1, c2, c3 = st.columns(3)
    enabled = c1.toggle("Alerts on", value=info["enabled"], key=f"{channel}_enabled")
    if enabled != info["enabled"]:
        with session_scope() as s:
            notify.set_enabled(s, user_id, channel, enabled)
        st.rerun()
    if c2.button("Send test", key=f"{channel}_test", width="stretch"):
        try:
            notify.send_test(user_id, channel)
            st.success("Test message sent.")
        except ChannelError as exc:
            st.error(str(exc))
    if c3.button("Remove", key=f"{channel}_remove", width="stretch"):
        with session_scope() as s:
            notify.remove_target(s, user_id, channel)
        st.rerun()


def _notifications_section(user_id: int) -> None:
    st.subheader("Notifications")
    st.caption("You get an alert for 🔴 Respond Now emails (sender, subject and reason; never the email body), "
               "and a reminder before your Gmail access expires.")
    targets = _target_snapshot(user_id)

    st.markdown("**💬 Telegram**")
    tg = targets.get("telegram")
    if not channels.telegram_configured():
        st.caption("Telegram is not configured on the server.")
    elif tg:
        st.markdown(f"✅ Linked (chat `{tg['address']}`)")
        _channel_controls(user_id, "telegram", tg)
    else:
        if st.button("Link Telegram", key="tg_link"):
            try:
                with session_scope() as s:
                    st.session_state["tg_link_url"] = notify.new_telegram_link(s, user_id)
            except ChannelError as exc:
                st.error(str(exc))
        link = st.session_state.get("tg_link_url")
        if link:
            st.link_button("Open Telegram and press Start ↗", link, type="primary")
            st.caption("The link works once, for 30 minutes. After pressing **Start** in Telegram, click below.")
            if st.button("I pressed Start: check", key="tg_check"):
                try:
                    notify.process_telegram_updates()
                except ChannelError as exc:
                    st.error(str(exc))
                if "telegram" in _target_snapshot(user_id):
                    st.session_state.pop("tg_link_url", None)
                    session.flash("success", "Telegram linked.")
                else:
                    session.flash("warning", "Not linked yet. Press Start in Telegram, then check again.")
                st.rerun()

    st.markdown("**🟢 WhatsApp**")
    wa = targets.get("whatsapp")
    provider = channels.whatsapp_provider()
    if wa:
        st.markdown(f"{'✅' if wa['verified'] else '⏳'} {wa['address']}" + ("" if wa["verified"] else " (send a test to verify)"))
        _channel_controls(user_id, "whatsapp", wa)
    with st.expander("Set up WhatsApp" if not wa else "Change WhatsApp number"):
        if provider == "twilio":
            join = os.getenv("TWILIO_SANDBOX_JOIN_CODE", "").strip()
            sender = os.getenv("TWILIO_WHATSAPP_FROM", "+14155238886").strip()
            st.caption(
                f"First, from your phone's WhatsApp send **join {join or '<code from your admin>'}** to **{sender}**. "
                "(Test sandbox: WhatsApp only delivers if you messaged the sandbox in the last 24 h. "
                "If alerts stop arriving, send it any message again.)"
            )
        else:
            st.caption("Add the CallMeBot contact in WhatsApp and send the activation message from "
                       "callmebot.com. You'll receive a personal API key; paste it below.")
        with st.form("whatsapp_form"):
            phone = st.text_input("Your WhatsApp number", value=wa["address"] if wa else "", placeholder="+919876543210")
            key = st.text_input("CallMeBot API key", type="password") if provider == "callmebot" else None
            if st.form_submit_button("Save"):
                try:
                    with session_scope() as s:
                        notify.set_whatsapp(s, user_id, phone, key)
                    session.flash("success", "WhatsApp saved. Use **Send test** to verify.")
                    st.rerun()
                except ChannelError as exc:
                    st.error(str(exc))


def _demo_settings() -> None:
    """Demo accounts can't connect Gmail, message phones or change passwords."""
    st.info("🧪 **Demo account:** settings are read-only. Here is what a real user configures:")
    st.markdown(
        "**Gmail**\n"
        "- **Connect Gmail** with Google sign-in (OAuth 2.0 + PKCE). The agent asks for *read*, *compose* and "
        "*modify* access only. It **cannot send** email.\n"
        "- Connection health, days until Google asks to reconnect, Test / Reconnect / Disconnect.\n\n"
        "**Notifications** for 🔴 Respond Now emails (sender, subject and reason; never the email body)\n"
        "- **Telegram**: one-click link to the bot.\n"
        "- **WhatsApp**: via Twilio or CallMeBot, with a test message and per-channel on/off.\n\n"
        "**Password**: change it at any time. Accounts lock for 15 minutes after 5 failed sign-ins."
    )


def render() -> None:
    user = session.require_user()
    st.title("⚙️ My Settings")
    if user.is_demo:
        _demo_settings()
        return
    _gmail_section(user.id)
    st.divider()
    _notifications_section(user.id)
    st.divider()
    _password_section(user.id)
