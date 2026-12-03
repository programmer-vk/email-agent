# Phase 1 — Run & Test Guide

Phase 1 adds: invite-only sign-in, the Admin page (invites + users), and **Connect Gmail** in *My Settings*.

## 1. One-time setup

From the `email-agent` folder, with the venv active (`.venv\Scripts\activate`):

```powershell
uv pip install -r requirements.txt
python -m agent.cli init-db
python -m agent.cli create-admin --email you@gmail.com --name "Your Name"
```
`create-admin` asks for a password (min 8 characters). The database is `data/email_agent.db` (git-ignored).

## 2. Start the app

```powershell
streamlit run ui/app.py
```
Open http://localhost:8501 and sign in with the admin account.

## 3. Manual test checklist (Phase 1 "done when")

| # | Step | Expected |
|---|------|----------|
| 1 | Sign in as admin | Dashboard opens with "Gmail not connected" |
| 2 | Refresh the page (F5) | You're **still signed in** |
| 3 | **My Settings → Connect Gmail → Continue to Google sign-in** | A Google tab opens. Pick your Gmail, click Continue, tick every permission |
| 4 | Google returns to the app | "Gmail connected: …", with the address and "Access expires in ~7 days" |
| 5 | **Test connection** | "Gmail connection works." |
| 6 | **Admin → Invite a user**: enter test account #2, keep "Send invite by email" ticked | "Invite email sent", the link with a copy icon, and a reminder to add the email as a Google test user |
| 7 | Add that email as a **Test user** in the Google console (link shown on screen) | — |
| 8 | Open the invite link in a **private/incognito window** | "You've been invited as …". Set name + password |
| 9 | In the incognito window: Connect Gmail with test account #2 | Connected. Admin → Users shows both users, each with their own Gmail |
| 10 | Try connecting the **same** Gmail to the second user | Error: "already connected to another account" |
| 11 | Admin → Invites: **Copy new link** on an unused invite | A new link is shown; the old link now says "not valid" |
| 12 | Admin → Users → **Deactivate** test user #2 | Their incognito session is signed out on the next click; their Gmail is disconnected |
| 13 | Sign out, then enter a wrong password 5 times | "Too many failed attempts…" (locked for 15 minutes) |

## 4. Automated tests

```powershell
python -m pytest -q
```
These use a temporary database and fake email/Google calls. Nothing real is sent.

## Notes

- **Sign-in cookie.** Sign-in is kept in a browser cookie (`ea_session`, 7 days) backed by a server-side session. Signing out or being deactivated ends it immediately.
- **Gmail expiry.** Gmail access expires after 7 days while the Google app is in Testing. *My Settings* shows the countdown; use **Reconnect** to renew it.
- **Invite links.** Only a hash of each invite token is stored. That's why an old link can't be shown again, and **Copy new link** creates a fresh one.
