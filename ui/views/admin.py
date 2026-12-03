import streamlit as st

from agent.db import session_scope
from agent.models import Invite, User
from agent.security import ValidationError
from agent.services import invites, users
from ui import session

GOOGLE_TEST_USERS_URL = "https://console.cloud.google.com/auth/audience"
STATUS_ICON = {"pending": "🟡", "used": "✅", "expired": "⌛", "revoked": "🚫"}
EMAIL_ICON = {"sent": "📧 sent", "failed": "⚠️ failed", "not_sent": "—"}


def _remember_link(email: str, link: str, emailed: bool | None, error: str | None) -> None:
    st.session_state["last_invite"] = {"email": email, "link": link, "emailed": emailed, "error": error}


def _last_invite_box() -> None:
    info = st.session_state.get("last_invite")
    if not info:
        return
    with st.container(border=True):
        if info["emailed"] is True:
            st.success(f"Invite email sent to **{info['email']}**.")
        elif info["emailed"] is False:
            st.error(f"Email to {info['email']} failed: {info['error']}. Share the link below instead.")
        else:
            st.info(f"Invite link for **{info['email']}**:")
        st.code(info["link"], language=None)
        st.caption(
            "Use the copy icon on the right of the box. This link is shown only now; "
            "later, use **New link** to get a fresh one (the old one then stops working)."
        )
        st.markdown(
            f"☐ Add **{info['email']}** as a *Test user* in the "
            f"[Google OAuth consent screen]({GOOGLE_TEST_USERS_URL}), otherwise Google blocks their Gmail sign-in."
        )
        if st.button("Done", key="dismiss_last_invite"):
            st.session_state.pop("last_invite", None)
            st.rerun()


def _invite_form(admin_id: int) -> None:
    st.subheader("Invite a user")
    with st.form("invite", clear_on_submit=True):
        email = st.text_input("Email address")
        send = st.checkbox("Send invite by email", value=True)
        submitted = st.form_submit_button("Create invite", type="primary")
    if submitted:
        try:
            with session_scope() as s:
                admin = s.get(User, admin_id)
                invite, token = invites.create_invite(s, email, admin)
                emailed = invites.send_invite_email(s, invite, token, admin) if send else None
                _remember_link(invite.email, invites.invite_link(token), emailed, invite.email_error)
        except ValidationError as exc:
            st.error(str(exc))
    _last_invite_box()


def _invite_list(admin_id: int) -> None:
    st.subheader("Invites")
    with session_scope() as s:
        rows = [
            {
                "id": i.id, "email": i.email, "status": i.status, "email_status": i.email_status,
                "email_error": i.email_error, "expires_at": i.expires_at, "created_at": i.created_at,
            }
            for i in invites.list_invites(s)
        ]
    if not rows:
        st.caption("No invites yet.")
        return

    for r in rows:
        with st.container(border=True):
            c1, c2, c3, c4, c5 = st.columns([3, 1.3, 1.3, 1.4, 1.4])
            c1.markdown(f"**{r['email']}**")
            c1.caption(f"Created {r['created_at']:%d %b %H:%M} · expires {r['expires_at']:%d %b %H:%M} UTC")
            c2.markdown(f"{STATUS_ICON[r['status']]} {r['status']}")
            c3.markdown(EMAIL_ICON.get(r["email_status"], r["email_status"]))
            if r["email_status"] == "failed" and r["email_error"]:
                c3.caption(r["email_error"][:80])

            if r["status"] in ("pending", "expired"):
                if c4.button("Email new link", key=f"resend_{r['id']}", width="stretch"):
                    _regenerate(admin_id, r["id"], send=True)
                if c5.button("Copy new link", key=f"newlink_{r['id']}", width="stretch"):
                    _regenerate(admin_id, r["id"], send=False)
            if r["status"] == "pending":
                if c5.button("Revoke", key=f"revoke_{r['id']}", width="stretch"):
                    with session_scope() as s:
                        invites.revoke(s, s.get(Invite, r["id"]), s.get(User, admin_id))
                    session.flash("success", f"Invite for {r['email']} revoked.")
                    st.rerun()


def _regenerate(admin_id: int, invite_id: int, send: bool) -> None:
    try:
        with session_scope() as s:
            admin, invite = s.get(User, admin_id), s.get(Invite, invite_id)
            token = invites.regenerate(s, invite, admin)
            emailed = invites.send_invite_email(s, invite, token, admin) if send else None
            _remember_link(invite.email, invites.invite_link(token), emailed, invite.email_error)
    except invites.InviteError as exc:
        session.flash("error", str(exc))
    st.rerun()


def _user_list(admin_id: int) -> None:
    st.subheader("Users")
    with session_scope() as s:
        rows = [
            {
                "id": u.id, "name": u.name, "email": u.email, "role": u.role, "active": u.is_active,
                "gmail": u.gmail.gmail_address if u.gmail else None,
                "gmail_status": u.gmail.status if u.gmail else None,
                "last_login": u.last_login_at,
            }
            for u in users.list_users(s)
        ]
    for r in rows:
        with st.container(border=True):
            c1, c2, c3, c4 = st.columns([3, 2.5, 1.5, 1.5])
            c1.markdown(f"**{r['name']}** · {r['role']}")
            c1.caption(r["email"])
            if r["gmail"]:
                c2.markdown(f"{'✅' if r['gmail_status'] == 'ok' else '❌'} {r['gmail']}")
            else:
                c2.markdown("Gmail not connected")
            c3.markdown("🟢 active" if r["active"] else "⚫ deactivated")
            c3.caption(f"Last login {r['last_login']:%d %b %H:%M}" if r["last_login"] else "Never signed in")
            if r["id"] != admin_id and r["role"] != "admin":
                label = "Deactivate" if r["active"] else "Activate"
                if c4.button(label, key=f"toggle_{r['id']}", width="stretch"):
                    try:
                        with session_scope() as s:
                            users.set_active(s, s.get(User, r["id"]), not r["active"], s.get(User, admin_id))
                        session.flash("success", f"{r['email']} {label.lower()}d.")
                    except users.UserAdminError as exc:
                        session.flash("error", str(exc))
                    st.rerun()


def render() -> None:
    user = session.require_user()
    if not user.is_admin:
        st.error("Admins only.")
        return
    st.title("🛡️ Admin")
    _automation(user.id)
    st.divider()
    _invite_form(user.id)
    st.divider()
    _invite_list(user.id)
    st.divider()
    _user_list(user.id)


def _automation(admin_id: int) -> None:
    from dataclasses import replace

    from agent import automation
    from agent.models import DraftTimer, Notification
    from agent.worker import worker_status

    st.subheader("⚙️ Automation")
    hb = worker_status()
    if hb is None:
        st.warning("Worker has never run. Start it: `python -m agent.worker`")
    elif hb["alive"]:
        st.success(f"Worker running ({hb['id']}), last tick {hb['at'][11:19]} UTC · {hb.get('last') or ''}")
    elif hb.get("stopped"):
        st.warning("Worker stopped. Start it: `python -m agent.worker`")
    else:
        st.error(f"Worker not running (last seen {hb['at'][:19]} UTC). Start it: `python -m agent.worker`")

    from agent.gmail import push

    if push.enabled():
        st.info("📡 **Gmail push is on**: new mail is picked up within seconds. "
                "A safety check also runs every few minutes in case a push is lost.")
        with st.expander("Gmail push status per user"):
            st.dataframe(push.status_rows(), hide_index=True, width="stretch")
    else:
        st.caption("📡 Gmail push is off: the worker polls Gmail. Set `GMAIL_PUBSUB_TOPIC` and "
                   "`GMAIL_PUBSUB_SUBSCRIPTION` to turn it on (see docs/phase7-deploy.md).")

    with session_scope() as s:
        cfg = automation.load_settings(s)
    with st.form("automation"):
        mode = st.radio("Mode", ["dev", "live"], index=["dev", "live"].index(cfg.mode), horizontal=True,
                        help="dev: draft after a delay, unless the user acts first. live: draft immediately.")
        c1, c2, c3 = st.columns(3)
        delay = c1.number_input("Dev draft delay (minutes)", 1, 24 * 60, cfg.dev_delay_minutes)
        poll_dev = c2.number_input("Dev sync every (seconds)", 30, 3600, cfg.dev_poll_seconds)
        poll_live = c3.number_input("Live sync every (seconds)", 30, 3600, cfg.live_poll_seconds)
        c4, c5 = st.columns(2)
        max_age = c4.number_input("Only automate emails newer than (hours)", 1, 24 * 30, cfg.max_age_hours)
        safety = c5.number_input("With Gmail push: safety check every (minutes)", 2, 120, cfg.safety_poll_minutes)
        if st.form_submit_button("Save automation settings"):
            with session_scope() as s:
                automation.save_settings(s, replace(cfg, mode=mode, dev_delay_minutes=int(delay),
                                                    dev_poll_seconds=int(poll_dev), live_poll_seconds=int(poll_live),
                                                    max_age_hours=int(max_age),
                                                    safety_poll_minutes=int(safety)), actor_id=admin_id)
            session.flash("success", "Saved. The worker picks up the change on its next tick.")
            st.rerun()

    with st.expander("Recent auto-drafts and alerts"):
        from sqlalchemy import select

        with session_scope() as s:
            timers = [{"user": t.user_id, "thread": t.thread_id, "at": f"{t.action_at:%d %b %H:%M}", "status": t.status,
                       "result": t.result} for t in s.scalars(select(DraftTimer).order_by(DraftTimer.id.desc()).limit(20))]
            alerts = [{"user": n.user_id, "kind": n.kind, "channel": n.channel, "status": n.status,
                       "attempts": n.attempts, "error": n.error or ""}
                      for n in s.scalars(select(Notification).order_by(Notification.id.desc()).limit(20))]
        st.caption("Draft timers (UTC)")
        st.dataframe(timers, hide_index=True, width="stretch")
        st.caption("Alerts")
        st.dataframe(alerts, hide_index=True, width="stretch")
