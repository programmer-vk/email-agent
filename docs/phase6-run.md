# Phase 6 — Automation: worker, auto-drafts, alerts

## Run (two terminals)

```powershell
cd D:\practice-projects\email-agent
.\.venv\Scripts\python.exe -m agent.cli init-db          # new tables: timers, alerts, notify targets
# Terminal 1: the app
.\.venv\Scripts\python.exe -m streamlit run ui/app.py
# Terminal 2: the background worker (Ctrl+C to stop)
.\.venv\Scripts\python.exe -m agent.worker
```

Only one worker can run at a time; a second one refuses to start. If a worker crashes, its lock expires after 3 minutes.

## What the worker does (every 30 s)

For every active user with Gmail connected:
1. **Sync + classify** every 3 min in dev, every 1 min in live.
2. **🔴 Now / 🟡 Today**: sets an **auto-draft timer**. Dev: **+60 min**. Live: **immediately**.
3. **🔴 Now** (judged urgent by the agent): **WhatsApp + Telegram alert right away**. It contains sender, subject, reason and when the draft will be ready, **never the email body**.
4. **When the timer fires**, it checks first and skips if:
   - you marked it done or dismissed it, or moved it to Do Not Respond
   - you replied, or a newer message arrived
   - a draft already exists, yours in Gmail or the agent's

   Otherwise it writes the draft into Gmail. **Nothing is ever sent.**
5. **Gmail access**: reminder when less than 1 day is left (day 6), and an alert if it expires. Each is sent once per connection.

Only emails newer than **48 h** are automated, so starting the worker doesn't draft or alert on old mail.

## Admin → ⚙️ Automation

- **Mode**: dev / live (global), dev delay (default 60 min), sync intervals, max email age.
- **Worker status**: running / stopped / not running, with the last tick summary.
- **Recent auto-drafts and alerts**: each timer's outcome (fired / skipped + why) and each alert's status.

## My Settings → Notifications (each user)

- **Telegram**:
  1. Click **Link Telegram**, then **Open Telegram and press Start**.
  2. Back in the app, click **I pressed Start: check**.
  3. The bot replies "✅ Linked".
- **WhatsApp (Twilio sandbox)**:
  1. From your phone, send `join <code>` to the sandbox number (repeat every 3 days).
  2. Save your number (+countrycode…), then **Send test**.
- **WhatsApp (CallMeBot)**: paste your personal key; set `WHATSAPP_PROVIDER=callmebot` on the server.
- Per channel: **Alerts on/off**, **Send test**, **Remove**.

Alerts that fail are retried after 1, 2, 5, 15 and 30 minutes, then marked failed. WhatsApp is capped at `DAILY_WHATSAPP_CAP` (30) per user per day.

## Inbox

- Cards show **⏱ auto-draft at 14:32 unless you act first** while a timer is pending, then **📝 draft ready in Gmail**.
- The page header shows whether the background worker is running and the current mode.

## End-to-end test (the Phase 6 "done when")

1. Link Telegram and WhatsApp for your account. Start the worker in **dev** mode; for a quick test, set the dev delay to 2 min.
2. From your second Gmail, send yourself:
   - *"URGENT: production is down, need your decision in the next hour"*
   - *"Can you share the Q3 report by Friday?"*
3. Wait for the next sync (≤ 3 min):
   - the urgent email → 🔴 Now, with a **Telegram + WhatsApp alert immediately**
   - the second → 🟡 Today, no alert
4. After the delay: **both have drafts in Gmail** (in their threads, unsent).
5. A newsletter → ⚪ Do Not Respond: no alert, no draft.
6. Repeat, but click **✔ Done** on one before the delay: no draft (Admin → Automation shows "skipped: you marked it done").
