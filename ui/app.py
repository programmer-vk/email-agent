"""InboxPilot AI: Streamlit entry point.

    streamlit run ui/app.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from agent.db import init_db  # noqa: E402
from ui import session  # noqa: E402
from ui.views import (accept_invite, admin, dashboard, evaluation, labeling, login,  # noqa: E402
                      oauth_callback, settings, usage)

st.set_page_config(page_title="InboxPilot AI", page_icon="📬", layout="wide")


@st.cache_resource
def _setup() -> bool:
    init_db()
    return True


_setup()
session.apply_pending_cookie()

params = st.query_params

# 1) Google redirected back after "Connect Gmail" (?state=...&code=... or ?error=...)
if "state" in params and ("code" in params or "error" in params):
    oauth_callback.handle()  # stores the result, clears the URL, reruns

user = session.current_user()

# 2) Invite link (?invite=...) for someone who isn't signed in
if "invite" in params:
    if user is None:
        accept_invite.render()
        st.stop()
    params.clear()

# 3) Everyone else must sign in
if user is None:
    login.render()
    st.stop()

pages = {
    "dashboard": st.Page(dashboard.render, title="Dashboard", icon="📥", url_path="dashboard", default=True),
    "label": st.Page(labeling.render, title="Label", icon="🏷️", url_path="label"),
    "settings": st.Page(settings.render, title="My Settings", icon="⚙️", url_path="settings"),
}
if user.is_admin:
    pages["usage"] = st.Page(usage.render, title="Usage & performance", icon="📈", url_path="usage")
    pages["evaluation"] = st.Page(evaluation.render, title="Evaluation", icon="🎯", url_path="evaluation")
    pages["admin"] = st.Page(admin.render, title="Admin", icon="🛡️", url_path="admin")

with st.sidebar:
    st.markdown(f"**{user.name}**")
    if user.is_demo:
        st.caption("🧪 Demo account · fictional inbox · deleted after 2 h")
    else:
        st.caption(f"{user.email} · {user.role}")
    if st.button("Sign out", width="stretch"):
        session.sign_out()
        st.rerun()

nav = st.navigation(list(pages.values()))

goto = st.session_state.pop("goto", None)
if goto in pages:
    st.switch_page(pages[goto])

session.show_flash()
nav.run()
