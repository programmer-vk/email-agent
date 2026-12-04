import streamlit as st

from agent.db import session_scope
from agent.services import auth
from ui import session


def render() -> None:
    _, mid, _ = st.columns([1, 1.2, 1])
    with mid:
        st.title("📬 InboxPilot AI")
        st.caption("Invite-only. Ask your admin for an invite link.")
        session.show_flash()

        from agent import demo

        if demo.enabled():
            with st.container(border=True):
                st.markdown("**👀 Just looking?** Try it with a fictional inbox. No sign-up, no Google account. "
                            "Your demo account is deleted after 2 hours.")
                if st.button("Try the live demo", type="primary", width="stretch"):
                    with st.spinner("Preparing your demo inbox…"):
                        user_id = demo.create_demo_user()
                    session.sign_in(user_id)
                    st.rerun()
            st.caption("Have an account? Sign in:")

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
