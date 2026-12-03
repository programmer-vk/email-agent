"""Handles Google's redirect after the user approves (or cancels) Gmail access."""

import streamlit as st

from agent.db import session_scope
from agent.services import gmail_oauth
from ui import session


def handle() -> None:
    params = st.query_params
    state, code, error = params.get("state"), params.get("code"), params.get("error")

    ok, message = False, ""
    # Commit even on failure, so the one-time state is marked used.
    with session_scope() as s:
        try:
            result = gmail_oauth.finish_connect(s, state, code, error)
            ok, message = True, f"Gmail connected: {result.gmail_address}"
        except gmail_oauth.GmailConnectError as exc:
            message = str(exc)
        except Exception as exc:  # network etc.; don't leave the user on a stack trace
            message = f"Couldn't connect Gmail ({type(exc).__name__}). Please try again."

    session.flash("success" if ok else "error", message)
    st.session_state["goto"] = "settings"
    st.session_state.pop("oauth_url", None)
    params.clear()  # the code is single-use; remove it from the address bar
    st.rerun()
