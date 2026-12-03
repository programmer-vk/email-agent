"""Check the Google OAuth client and Gmail API.

Opens a browser for Google sign-in, then:
  - reads the profile and the 3 latest INBOX threads (gmail.readonly)
  - creates a test draft to yourself and deletes it right away (gmail.compose)
The token is kept in memory only; nothing is written to disk.
"""

import base64
import os
from email.message import EmailMessage

from _common import env, main

NAME = "Gmail (Google OAuth)"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
]


def check() -> str:
    # Google may return scopes in a different form than requested; don't treat that as an error.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    port = int(env("GMAIL_TEST_PORT", required=False, default="8080"))
    client_config = {
        "web": {
            "client_id": env("GOOGLE_CLIENT_ID"),
            "client_secret": env("GOOGLE_CLIENT_SECRET"),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [f"http://localhost:{port}/"],
        }
    }

    print(f"  Opening browser for Google sign-in (redirect http://localhost:{port}/) ...")
    flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
    creds = flow.run_local_server(port=port, access_type="offline", prompt="consent")

    gmail = build("gmail", "v1", credentials=creds, cache_discovery=False)
    me = gmail.users().getProfile(userId="me").execute()
    address = me["emailAddress"]
    print(f"  Connected: {address} ({me.get('messagesTotal')} messages)")
    print(f"  Refresh token received: {bool(creds.refresh_token)}")

    threads = (
        gmail.users()
        .threads()
        .list(userId="me", labelIds=["INBOX"], maxResults=3)
        .execute()
        .get("threads", [])
    )
    for t in threads:
        full = (
            gmail.users()
            .threads()
            .get(userId="me", id=t["id"], format="metadata", metadataHeaders=["Subject", "From"])
            .execute()
        )
        msgs = full.get("messages", [])
        headers = {h["name"]: h["value"] for h in msgs[-1]["payload"].get("headers", [])}
        print(f"  - [{len(msgs)} msg] {headers.get('From', '?')} | {headers.get('Subject', '(no subject)')}")

    # Draft round-trip: proves gmail.compose works; deleted immediately.
    msg = EmailMessage()
    msg["To"] = address
    msg["Subject"] = "[email-agent] Phase 0 draft test"
    msg.set_content("Created by the Phase 0 check and deleted right away.")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    draft = gmail.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
    gmail.users().drafts().delete(userId="me", id=draft["id"]).execute()
    print("  Draft create + delete: OK")

    return f"{address}, read + draft OK"


if __name__ == "__main__":
    main(check, NAME)
