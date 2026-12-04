import streamlit as st

from agent.db import session_scope
from agent.security import ValidationError
from agent.services import invites
from ui import session


def _back_to_sign_in() -> None:
    if st.button("Go to sign in"):
        st.query_params.clear()
        st.rerun()


def render() -> None:
    token = st.query_params.get("invite", "")
    _, mid, _ = st.columns([1, 1.2, 1])
    with mid:
        st.title("📬 Join InboxPilot AI")

        with session_scope() as s:
            try:
                email = invites.get_valid_invite(s, token).email
            except invites.InviteError as exc:
                st.error(str(exc))
                _back_to_sign_in()
                return

        st.write(f"You've been invited as **{email}**. Choose your name and a password.")
        with st.form("accept_invite"):
            name = st.text_input("Your name")
            password = st.text_input("Password (min 8 characters)", type="password")
            confirm = st.text_input("Repeat password", type="password")
            submitted = st.form_submit_button("Create account", type="primary", width="stretch")

        if not submitted:
            return
        if password != confirm:
            st.error("Passwords don't match.")
            return

        error, user_id = None, None
        try:
            with session_scope() as s:
                user_id = invites.accept_invite(s, token, name, password).id
        except (invites.InviteError, ValidationError) as exc:
            error = str(exc)
        if error:
            st.error(error)
            return

        session.sign_in(user_id)
        session.flash("success", "Welcome! Next step: connect your Gmail below.")
        st.session_state["goto"] = "settings"
        st.query_params.clear()
        st.rerun()
