# Phase 0 — Admin Setup Guide

Goal: create every account and key the agent needs, then prove each one works with a test script.
**Done when:** `python scripts/phase0/run_all.py` shows **OK** for every check.

All keys go into `email-agent/.env`. That file is git-ignored; never share or commit it.

---

## Step 1 — Python environment (5 min)

From the `email-agent` folder:

```powershell
uv venv .venv
.venv\Scripts\activate
uv pip install -r requirements.txt
copy .env.example .env
```

(Without `uv`: `python -m venv .venv`, then `pip install -r requirements.txt`.)

---

## Step 2 — Encryption key (1 min)

```powershell
python scripts/phase0/gen_secret_key.py
```
Paste the output into `.env` as `APP_ENCRYPTION_KEY=`.
⚠ Keep a backup of this key. If it is lost, stored Gmail tokens can't be decrypted and every user must reconnect.

---

## Step 3 — Google Cloud: Gmail API + OAuth app (15 min)

1. Open https://console.cloud.google.com → **New project** → name it e.g. `gmail-agent`.
2. **APIs & Services → Library** → search **Gmail API** → **Enable**.
3. **OAuth consent screen** (also called **Google Auth Platform**):
   - **Branding:** app name `Gmail Agent`, your support email.
   - **Audience:** user type **External**. Leave publishing status as **Testing**.
   - **Test users:** add **your own Gmail** and the 2 test Gmail accounts. Later, every invited user's email is added here; the limit is 100.
   - **Data access / Scopes:** add `gmail.readonly`, `gmail.compose`, `gmail.modify`.
4. **Clients / Credentials → Create OAuth client**:
   - Type: **Web application**
   - Name: `gmail-agent-web`
   - **Authorized redirect URIs**, add both:
     - `http://localhost:8080/` for the Phase 0 check script
     - `http://localhost:8501/` for the Streamlit app (Phase 1)
5. Copy the **Client ID** and **Client secret** into `.env`:
   ```
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   ```

Notes:
- While the app is in **Testing**, Google shows an "app not verified" warning. Click **Continue**. This is expected.
- Gmail access granted in Testing mode **expires after 7 days** (accepted in the roadmap).

---

## Step 4 — TypeSafe (JEV) key (5 min)

1. Sign in to the TypeSafe console (link on https://docs.typesafe.ai/introduction/quickstart).
2. Create an API key → `.env`:
   ```
   TYPESAFE_API_KEY=...
   JEV_MODEL=jev-latest
   ```

---

## Step 5 — OpenAI key (5 min)

1. https://platform.openai.com → **API keys** → **Create new secret key**.
2. **Billing:** add a small prepaid credit (e.g. $5 is plenty for testing at ~$0.0002 per draft).
3. Recommended: set a **monthly budget limit** on the project.
4. `.env`:
   ```
   OPENAI_API_KEY=sk-...
   OPENAI_MODEL=gpt-5-nano
   OPENAI_REASONING_EFFORT=minimal
   OPENAI_MAX_OUTPUT_TOKENS=800
   ```

---

## Step 6 — Telegram bot (5 min)

1. In Telegram, open **@BotFather** → `/newbot` → choose a name and a username (must end in `bot`).
2. Copy the token → `.env` as `TELEGRAM_BOT_TOKEN=`.
3. Open your new bot (`t.me/<username>`) and press **Start**.
4. Run `python scripts/phase0/check_telegram.py`. It prints your **chat id**.
5. Put the chat id in `.env` as `TEST_TELEGRAM_CHAT_ID=`, then run the check again. You should receive a test message.

---

## Step 7 — WhatsApp (10 min)

### Option A — Twilio Sandbox (recommended for dev)
1. Sign up at https://www.twilio.com (free trial credit; pay-as-you-go, no subscription).
2. Console → **Messaging → Try it out → Send a WhatsApp message**.
3. The page shows the **sandbox number** (usually `+1 415 523 8886`) and your **join code**.
4. From **your phone's WhatsApp**, send `join <your-code>` to the sandbox number.
5. `.env`:
   ```
   WHATSAPP_PROVIDER=twilio
   TWILIO_ACCOUNT_SID=AC...
   TWILIO_AUTH_TOKEN=...
   TWILIO_WHATSAPP_FROM=+14155238886
   TEST_WHATSAPP_TO=+91XXXXXXXXXX
   ```
⚠ The sandbox session **expires after 3 days**. When messages stop arriving, send `join <code>` again. Twilio error **63015** means the number hasn't joined.

### Option B — CallMeBot (free)
1. Follow the WhatsApp instructions at https://www.callmebot.com: add their number and send the activation message shown there.
2. You receive a personal **apikey** on WhatsApp.
3. `.env`:
   ```
   WHATSAPP_PROVIDER=callmebot
   CALLMEBOT_API_KEY=...
   TEST_WHATSAPP_TO=+91XXXXXXXXXX
   ```
Personal use only, text only, one key per phone number.

---

## Step 8 — SMTP for invite emails (5 min)

Using the admin Gmail with an **App Password**:
1. Turn on **2-Step Verification**: https://myaccount.google.com/security
2. Create an App Password at https://myaccount.google.com/apppasswords, named `gmail-agent`. Copy the 16 characters.
3. `.env`:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=you@gmail.com
   SMTP_PASSWORD=abcdefghijklmnop
   SMTP_FROM=you@gmail.com
   TEST_EMAIL_TO=you@gmail.com
   ```

---

## Step 9 — Run all checks

```powershell
python scripts/phase0/run_all.py
```

| Check | What it proves | Side effects |
|-------|----------------|--------------|
| `secret` | Encryption key is valid | none |
| `jev` | JEV key works; classifies a sample urgent email (expect high `needs_reply`, urgency near 3) | 1 JEV call |
| `openai` | Key + model work; prints a sample draft (professional, no signature) | 1 OpenAI call (~$0.0002) |
| `telegram` | Bot token works; test message arrives | 1 Telegram message |
| `whatsapp` | Provider works; test message arrives | 1 WhatsApp message (Twilio: billed per message) |
| `smtp` | Invite emails can be sent | 1 test email |
| `gmail` | OAuth app + Gmail API: reads the 3 latest INBOX threads, **creates a test draft and deletes it immediately** | Opens a browser for Google sign-in. No token is saved |

Run a single check: `python scripts/phase0/check_jev.py`
Skip some: `python scripts/phase0/run_all.py --skip whatsapp gmail`

Also run `check_gmail.py` once with **each test Gmail account** to confirm the test-user setup works for more than one user.

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| Gmail: `redirect_uri_mismatch` | Add `http://localhost:8080/` (with the trailing slash) to the OAuth client's redirect URIs |
| Gmail: `access_denied` / "app is in testing" | Add that Gmail address under **Test users** |
| Gmail: "Gmail API has not been used in project" | Enable the Gmail API (Step 3.2) and wait 1–2 minutes |
| OpenAI: empty draft | Raise `OPENAI_MAX_OUTPUT_TOKENS` or set `OPENAI_REASONING_EFFORT=minimal` |
| OpenAI: `reasoning` not supported | You picked a non-reasoning model (e.g. gpt-4o-mini); leave `OPENAI_REASONING_EFFORT` empty |
| Telegram: no chat found | Press **Start** in the bot chat (or send any message), then rerun |
| Twilio: error 63015 | Send `join <code>` to the sandbox number again |
| SMTP: `535 Username and Password not accepted` | Use an App Password, not your normal password; 2-Step Verification must be on |
