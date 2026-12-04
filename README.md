# 📬 InboxPilot AI: Agentic Gmail Triage and Reply Assistant

[![CI](https://github.com/programmer-vk/email-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/programmer-vk/email-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![Deploy](https://img.shields.io/badge/deploy-GCP%20e2--micro-4285F4)

**▶ Live demo: [vk-agent.duckdns.org](https://vk-agent.duckdns.org)**: click **Try the live demo**. You get a private, fictional inbox; no sign-up or Google account is needed.

A multi-user, invite-only AI assistant for Gmail. It reads your inbox, decides what needs your attention, writes reply **drafts** into Gmail and alerts you on **Telegram / WhatsApp** when something is urgent. **It never sends email on its own.**

- **Triage**: every thread lands in one of three lists:
  - 🔴 **Respond Now**: urgent. You get an instant alert.
  - 🟡 **Respond Today**: needs a reply. The agent shows *what* to reply and *why*.
  - ⚪ **Do Not Respond**: newsletters, notifications, FYI. Kept for your review.
- **Drafts**: professional English replies written into the Gmail thread as unsent drafts. They are regenerated on demand and never stored by the app.
- **Alerts**: urgent mail triggers Telegram and WhatsApp messages with sender, subject and reason. The email body is never included.
- **Live mode**: Gmail push through Google Cloud Pub/Sub. New mail is processed within seconds.
- **Measured, not guessed**:
  - an **Evaluation** page scores the agent against hand-labelled emails (precision, recall and F1 per list, a confusion matrix, missed replies) and against a plain one-prompt LLM baseline;
  - a **Usage & performance** page tracks cost per email and p50/p95 latency from email arrival to alert and to draft.
- **Public demo**: per-visitor fictional inbox with a "simulate a new email" button. Demo users never touch real APIs and are deleted after 2 h.

> Decisions are made by **JEV (TypeSafe System One)**: structured questions with probabilities. Text is written by **OpenAI `gpt-5-nano`**. A deterministic **policy engine** in between turns answers into actions, so every decision is explainable and auditable.

---

## Screenshots

| Inbox (Now / Today / Do Not Respond) | Thread + draft |
|---|---|
| ![Inbox](docs/screenshots/inbox.png) | ![Thread](docs/screenshots/thread-draft.png) |

| My Settings: Gmail + notifications | Admin: automation, invites, users |
|---|---|
| ![Settings](docs/screenshots/settings.png) | ![Admin](docs/screenshots/admin-automation.png) |

An urgent alert as it arrives on Telegram / WhatsApp (sender, subject and reason only, never the email body):

```text
🔴 Urgent email
From: Priya Sharma <priya@acme-example.com>
Subject: URGENT: Checkout API down, need go/no-go on rollback
Why: Approval needed (0.85); urgency: right now (P=0.90).
Reply draft in Gmail: now
Open: https://<your-domain>
```

<sub>Screenshots use a demo inbox with fictional people and companies.</sub>

---

## How it works

```mermaid
flowchart LR
    G[Gmail inbox] -- push (Pub/Sub) or poll --> S[Sync<br/>historyId incremental]
    S --> N[Normalize<br/>Thread State: text, attachments, quotes stripped]
    N --> P{Prescreen rules<br/>noreply, lists, bulk}
    P -- obvious newsletter --> DNR[⚪ Do Not Respond]
    P -- needs judgment --> J[JEV<br/>8 structured questions]
    J --> POL[Policy engine<br/>thresholds + safety fallbacks]
    POL --> NOW[🔴 Respond Now]
    POL --> TODAY[🟡 Respond Today]
    POL --> DNR
    NOW --> A[Alert: Telegram + WhatsApp]
    NOW --> T[Draft timer<br/>dev: +60 min · live: now]
    TODAY --> T
    T -- re-check: user acted? replied? new mail? --> D[OpenAI writes reply]
    D --> GD[Gmail draft in the thread<br/>never sent]
```

1. **Sync**: an incremental Gmail sync using `historyId`, with a full sync as fallback. Only metadata is stored; content stays in Gmail.
2. **Thread State**: messages are cleaned. HTML is converted to text, quoted replies and signatures are removed, and PDF/DOCX attachment text is extracted.
3. **Classify**: cheap prescreen rules first. Then JEV answers questions such as *needs reply?*, *urgency*, *intent*, *does it ask you personally to decide or pay?*. The policy engine maps the answers to a list, with a reason. When the agent is unsure, the thread falls back to *Today* and is flagged for review.
4. **Automate** (background worker):
   - Urgent threads alert immediately.
   - Reply-needed threads get a draft timer: dev mode waits 60 min, live mode drafts at once.
   - Before drafting, the worker re-checks the thread. If you replied, marked it done, a newer message arrived or a draft already exists, it skips.
5. **Review**: you review in the Inbox UI or in Gmail. Mark threads done, dismiss them, move them between lists, or regenerate a draft.

---

## Tech stack

| Area | Used | Why |
|---|---|---|
| Intent & decisions | [JEV / TypeSafe](https://docs.typesafe.ai) (`typesafe-sdk`) | Structured answers (choice / score / yes-no) with probabilities, so no free-text parsing |
| Reply text | OpenAI `gpt-5-nano` (Responses API, strict JSON schema) | Cheapest model that writes good short replies |
| Gmail | Gmail API, OAuth 2.0 web flow + PKCE, `historyId` sync, Drafts API, `users.watch` | Read, compose and modify scopes only. **No send scope** |
| Live push | Google Cloud Pub/Sub (pull subscription) | Instant new-mail events without a public webhook |
| UI | Streamlit | Inbox, labeling, settings and admin pages |
| Storage | SQLite (WAL) via SQLAlchemy 2.x | Postgres-ready via `DATABASE_URL` |
| Security | bcrypt, Fernet encryption at rest, SHA-256 token hashes | Passwords, Gmail refresh tokens, sessions and invites |
| Alerts | Telegram Bot API, Twilio WhatsApp (or CallMeBot) | Free or pay-per-message, no subscriptions |
| Invites | SMTP (e.g. Gmail App Password) + copy-link | Invite-only sign-up |
| Tracing | LangSmith (optional, content redacted by default) | Inspect sync, JEV and OpenAI calls, tokens and timing |
| Hosting | GCP e2-micro (free tier) + Caddy (auto HTTPS) + DuckDNS + systemd | 24/7 at ₹0 |
| Tests | pytest, Streamlit AppTest, in-memory Gmail/Pub/Sub fakes | Tests never call real services |

No agent framework (LangChain/LangGraph) is used. The pipeline is fixed and deterministic, and each step is a plain, testable Python function.

---

## Project structure

```
email-agent/
├── agent/                      # Core logic (no UI code)
│   ├── config.py               # Settings loaded from .env
│   ├── db.py                   # SQLAlchemy engine/session, init_db + additive column migrations
│   ├── models.py               # All tables: users, invites, Gmail tokens/threads, decisions, timers, alerts, audit…
│   ├── security.py             # Password hashing, token hashing, Fernet encrypt/decrypt, validation
│   ├── tracing.py              # LangSmith wrappers with content redaction
│   ├── automation.py           # Dev/live settings, draft timers, urgent alerts, Gmail-expiry reminders
│   ├── worker.py               # Background loop: push → sync → classify → timers → drafts → alerts
│   ├── cli.py                  # Admin CLI: init-db, create-admin, sync, classify, eval/tune/baseline/report
│   ├── metrics.py              # Cost per email, tokens, p50/p95 latency (email → alert / draft)
│   ├── demo/                   # Public demo: per-visitor fictional inbox, canned AI answers, auto-cleanup
│   │   └── fake_gmail.py       # In-memory Gmail API (used by the demo and the tests)
│   ├── gmail/
│   │   ├── client.py           # Gmail service builder, credential cache, retry/backoff for quotas
│   │   ├── sync.py             # Full + incremental (historyId) sync, per-user lease
│   │   ├── push.py             # Gmail watch + Pub/Sub pull (live mode)
│   │   ├── parse.py            # Message headers/metadata, drops Gmail's own DRAFT messages
│   │   └── normalize.py        # Thread State: HTML→text, quote/signature stripping, attachment text
│   ├── classify/
│   │   ├── questions.py        # The 8 JEV questions
│   │   ├── jev.py              # JEV call + answer parsing
│   │   ├── policy.py           # Thresholds, prescreen rules, answers → bucket + reason
│   │   ├── pipeline.py         # Classify a user's threads (parallel, daily caps)
│   │   ├── evaluate.py         # Precision/recall/F1, confusion matrix, severity, threshold tuning, report
│   │   └── baseline.py         # Plain one-prompt LLM classifier, for comparison
│   ├── drafts/
│   │   ├── writer.py           # OpenAI prompt + JSON schema for the reply
│   │   ├── compose.py          # Reply-all recipients, subject, RFC 2822 raw message
│   │   └── service.py          # Create/regenerate Gmail drafts, detect user edits, daily cap
│   ├── notify/
│   │   ├── channels.py         # Telegram + WhatsApp (Twilio / CallMeBot) senders
│   │   └── service.py          # Targets, Telegram linking, alert queue with dedupe + retry/backoff
│   └── services/
│       ├── auth.py             # Sign-in, sessions, lockout after failed attempts
│       ├── invites.py          # Invite create/email/regenerate/revoke
│       ├── gmail_oauth.py      # Connect/disconnect Gmail, token checks, expiry
│       ├── triage.py           # Inbox lists, move/done/dismiss
│       ├── labels.py           # Your labels for evaluation
│       ├── users.py · mailer.py · app_settings.py · audit.py
├── ui/                         # Streamlit app
│   ├── app.py                  # Entry point, navigation, OAuth callback + invite routing
│   ├── session.py              # Cookie session, current user, flash messages
│   └── views/                  # login, dashboard (Inbox), labeling, settings, admin, usage, evaluation, …
├── .github/workflows/ci.yml    # Lint + tests on 3.11/3.12; auto-deploy to the VM on main (docs/ci-cd.md)
├── deploy/                     # Production on a Debian/Ubuntu VM
│   ├── setup.sh                # One-shot install: swap, venv, systemd, Caddy HTTPS, DuckDNS, backups
│   ├── update.sh               # Deploy a new version (backup → unpack → migrate → restart)
│   ├── package.ps1             # Build email-agent.tgz on Windows (code only, no secrets/data)
│   ├── Caddyfile               # Reverse proxy + automatic HTTPS
│   ├── duckdns.sh · backup.sh  # IP updater, nightly SQLite backup
│   └── systemd/                # web, worker, DuckDNS timer, backup timer, journald limits
├── scripts/phase0/             # Connectivity checks for every external service (run_all.py)
├── tests/                      # pytest suite + fakes for Gmail, Pub/Sub, JEV, OpenAI, Telegram, WhatsApp
├── docs/                       # Step-by-step guides per phase, LangSmith, deployment, screenshots
├── ROADMAP.md                  # Full design, phases and decision log
├── requirements.txt
└── .env.example                # Every setting, documented
```

---

## Quick start (local)

**Requirements:**
- Python 3.11+
- A Google Cloud project with the Gmail API enabled and a *Web application* OAuth client
- API keys for TypeSafe (JEV) and OpenAI
- Optional: a Telegram bot, a Twilio account and SMTP for invite emails

```bash
git clone <this repo> && cd email-agent
python -m venv .venv
.venv\Scripts\activate            # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -r requirements.txt

cp .env.example .env              # fill in the keys (see docs/phase0-setup.md)
python scripts/phase0/gen_secret_key.py   # → APP_ENCRYPTION_KEY
python scripts/phase0/run_all.py          # checks every external service

python -m agent.cli init-db
python -m agent.cli create-admin --email you@example.com --name "Your Name"

streamlit run ui/app.py           # terminal 1: web app → http://localhost:8501
python -m agent.worker            # terminal 2: background automation
```

Then sign in, open **My Settings** and click **Connect Gmail**. Your inbox appears after the first sync.

## Deploy (free, 24/7)

[docs/phase7-deploy.md](docs/phase7-deploy.md) covers:
- a GCP **e2-micro** VM (free tier)
- a **DuckDNS** subdomain with **Caddy** for HTTPS
- **Pub/Sub** for Gmail push
- **systemd** services and nightly backups

After the first install, `deploy/update.sh` ships a new version.

## Tests & CI

```bash
ruff check .
python -m pytest -q
```
GitHub Actions runs both on Python 3.11 and 3.12 for every push. On `main` it then deploys to the VM over SSH and runs a health check ([docs/ci-cd.md](docs/ci-cd.md)).
The suite covers auth, invites, OAuth, sync, normalization, policy, drafts, automation, push and the UI. Real credentials are blanked in tests, so no test reaches Gmail, JEV, OpenAI, Telegram or Twilio.

---

## Security & privacy

- **Never sends email.** The `gmail.send` scope is not requested. Replies are drafts you review and send yourself.
- **Draft text is not stored** in the app database. It lives only in Gmail and is regenerated on demand.
- **Encryption and hashing:**
  - Gmail refresh tokens are encrypted at rest (Fernet).
  - Passwords are bcrypt-hashed.
  - Session and invite tokens are stored only as SHA-256 hashes.
- **Invite-only sign-up.** Account lockout after repeated failed logins. Admin audit log.
- **Alerts** contain sender, subject and reason only, never the email body.
- **LangSmith tracing** is off by default. When on, email content is redacted unless you explicitly disable redaction.
- **Shared keys:** the admin owns the JEV, OpenAI, Twilio, Telegram, SMTP and Google OAuth keys. Users only connect their own Gmail.

## Evaluation

Label emails on the **🏷️ Label** page, then open **🎯 Evaluation**, or run:
```bash
python -m agent.cli eval --baseline --report docs/evaluation.md
```
The report covers accuracy, macro-F1, per-list precision and recall, missed replies (reply needed but sorted as *Do Not Respond*) and late urgent emails, compared with a plain-LLM baseline on the same emails, including classification cost per email.

## Roadmap

Phases 0–6 are complete:
- setup
- users and invites
- Gmail sync
- classification
- inbox UI
- drafts
- automation and alerts

**Phase 7 (live mode and hardening)** is in progress. Gmail push and the deploy kit are done. Next: usage/cost and activity pages, and production WhatsApp.

**Phase 8:**
- Google verification, which removes the weekly Gmail reconnect
- opt-in auto-send for safe intents such as thank-you notes

Details are in [ROADMAP.md](ROADMAP.md).
