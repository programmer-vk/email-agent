import streamlit as st

from agent.db import session_scope
from agent.services import auth
from ui import session


def render() -> None:
    _, mid, _ = st.columns([1, 1.2, 1])
    with mid:
        st.title("📬 Gmail Agent")
        st.caption("Invite-only. Ask your admin for an invite link.")
        session.show_flash()

        with st.form("login"):
            email = st.text_input("Email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign in", type="primary", width="stretch")

        if submitted:
            error, user_id = None, None
            with session_scope() as s:  # commit even on failure: failed-attempt counter
                try:
                    user_id = auth.authenticate(s, email, password).id
                except auth.AuthError as exc:
                    error = str(exc)
            if error:
                st.error(error)
            else:
                session.sign_in(user_id)
                st.rerun()
