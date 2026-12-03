"""Sign-in state for the Streamlit UI.

A random session token is stored server-side (hashed) and in a browser cookie, so a page
refresh or the round trip to Google's consent screen keeps the user signed in.
"""

from dataclasses import dataclass

import streamlit as st

from agent.config import get_settings
from agent.db import session_scope
from agent.services import auth

COOKIE = "ea_session"


@dataclass(frozen=True)
class CurrentUser:
    id: int
    email: str
    name: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_demo(self) -> bool:
        return self.role == "demo"


def _cookie_token() -> str | None:
    try:
        value = st.context.cookies.get(COOKIE)
    except Exception:  # no browser context (e.g. tests, bare mode)
        return None
    return value if isinstance(value, str) and value else None


def current_user() -> CurrentUser | None:
    token = st.session_state.get("session_token")
    if token is None and not st.session_state.get("signed_out"):
        token = _cookie_token()
    if not token:
        return None
    with session_scope() as s:
        user = auth.resolve_session(s, token)
        if user is None:  # expired, deleted, or user deactivated
            st.session_state.pop("session_token", None)
            st.session_state["signed_out"] = True  # ignore the stale cookie from now on
            st.session_state["pending_cookie"] = ("", 0)
            return None
        st.session_state["session_token"] = token
        return CurrentUser(user.id, user.email, user.name, user.role)


def require_user() -> CurrentUser:
    user = current_user()
    if user is None:
        st.stop()
    return user


def sign_in(user_id: int) -> None:
    with session_scope() as s:
        token = auth.create_session(s, user_id)
    st.session_state["session_token"] = token
    st.session_state["signed_out"] = False
    st.session_state["pending_cookie"] = (token, get_settings().session_ttl_days * 86400)


def sign_out() -> None:
    token = st.session_state.get("session_token")
    with session_scope() as s:
        auth.delete_session(s, token)
    st.session_state.clear()
    st.session_state["signed_out"] = True
    st.session_state["pending_cookie"] = ("", 0)


def apply_pending_cookie() -> None:
    """Write/clear the browser cookie. Must run on a normal (non-rerun) render so the JS executes."""
    pending = st.session_state.pop("pending_cookie", None)
    if pending is None:
        return
    value, max_age = pending  # token is URL-safe base64: no quoting needed
    st.html(
        f"<script>document.cookie = '{COOKIE}={value}; Path=/; Max-Age={max_age}; SameSite=Lax';</script>",
        unsafe_allow_javascript=True,
    )


# ---------- one-shot messages across reruns ----------

def flash(kind: str, message: str) -> None:
    st.session_state["flash"] = (kind, message)


def show_flash() -> None:
    item = st.session_state.pop("flash", None)
    if item:
        kind, message = item
        getattr(st, kind, st.info)(message)
