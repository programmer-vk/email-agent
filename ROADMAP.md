# InboxPilot AI — Workflow & Roadmap

> Status: design only (no code yet). Last updated: 2026-11-26
> - **Decision engine:** JEV (TypeSafe System One, https://docs.typesafe.ai) handles intent and decisions.
> - **Text generation:** OpenAI (cheapest suitable model).
> - **Users:** invite-only. **JEV, OpenAI, Twilio, Telegram bot and the Google OAuth app all belong to the owner (admin).** Each user only connects their **own Gmail** and says where to receive notifications.

---

## 1. Requirements

| # | Requirement | Decision |
|---|-------------|----------|
| R1 | Read Gmail: emails, inline images, attachments, full threads | Read the whole thread, not only the latest message |
| R2 | Agent state is maintained and persisted | Database, per user; survives restarts |
| R3 | The agent does not save draft text | Drafts can be regenerated any time. Only Gmail's Drafts folder holds them |
| R4 | Sort every thread into **3 lists** | Respond Now / Respond Today / Do Not Respond |
| R5 | Respond Now = urgent | UI **plus WhatsApp and Telegram** notification |
| R6 | Respond Today shows **what** to reply and **why** | |
| R7 | Do Not Respond: never reply; keep for user review | No draft |
| R8 | **Current phase: every reply-needed email becomes a Gmail draft** (urgent and thank-you alike). **Nothing is sent** | Auto-send is a later phase |
| R9 | Timing | **Dev:** 1-hour delay before the automatic draft. **Live:** draft as soon as the email is fetched |
| R10 | Draft style | **Professional English, no signature** |
| R11 | Text model | OpenAI, cheapest good model |
| R12 | **API keys** | JEV, OpenAI and Twilio come from the **owner's account** and are shared by all users |
| R13 | **Per-user configuration** | Only **Connect Gmail** (and notification destinations) |
| R14 | **Sign-in** | **Invite-only** |
| R15 | WhatsApp | Twilio or any third party **without a subscription** |
| R16 | Gmail token lifetime | **Weekly reconnect is acceptable** for now |
| R17 | UI | Streamlit |

---

## 2. Key facts behind the design

### JEV (TypeSafe)
| Fact | Impact |
|------|--------|
| JEV **does not generate text**; it returns typed answers with probabilities | JEV decides, OpenAI writes |
| One request = one `state` + many questions, run in parallel | One JEV call per thread |
| **Choice** (intent), **Score** (urgency), **Noul** (yes/no probability), **Box** (image location) | Choice, Score and Noul are used. Box is not needed in v1 |
| `state` accepts text, JSON and **images** | Inline images and image attachments go straight in |
| Noul thresholds: yes ≥ 0.7, no ≤ 0.3, between = review | Used in the policy engine |

### OpenAI model for drafts
From OpenAI's pricing page (checked 2026-11-26, per 1M tokens):

| Model | Input | Output | Role |
|-------|-------|--------|------|
| **gpt-5-nano** | $0.05 | $0.40 | **Default.** Cheapest |
| gpt-6-luna | $0.10 | $0.50 | Fallback if draft quality isn't enough |
| gpt-4o-mini | $0.15 | $0.60 | Alternative (no reasoning tokens) |

- `gpt-5-nano` is a reasoning model, and reasoning tokens are billed as output. Use the **lowest reasoning effort** and a `max_output_tokens` cap.
- The model name is a setting, not hard-coded. Re-check pricing before building.
- Rough cost: ≈ **$0.0002 per draft**.

---

## 3. Who owns what

| Item | Owner | Where it lives |
|------|-------|----------------|
| TypeSafe (JEV) API key | **Admin** | Server `.env` |
| OpenAI API key | **Admin** | Server `.env` |
| Twilio account (WhatsApp) | **Admin** | Server `.env` |
| Telegram bot token | **Admin** (one bot for everyone) | Server `.env` |
| Google OAuth client (Gmail API app) | **Admin** (one Google Cloud project) | Server `.env` |
| DB encryption master key | **Admin** | Server `.env` |
| SMTP account for invite emails | **Admin** | Server `.env` |
| Gmail access (refresh token) | **User** | DB, encrypted |
| WhatsApp number / opt-in | **User** | DB |
| Telegram chat link | **User** | DB |
| Agent preferences | **User** | DB |

**Why one shared Google OAuth client:**
- Users don't need a Google Cloud project; they just click **Connect Gmail**.
- It fits invite-only, because each invited email is added as a *test user* on the admin's Google app.
- Gmail **push** (Pub/Sub) becomes possible for live mode with a single topic.

> The admin pays all JEV, OpenAI and Twilio costs, so the app **tracks usage per user** and has **per-user daily caps** (section 13).

---

## 4. Architecture

```
 ┌──────────────────────────── Streamlit app ────────────────────────────┐
 │ Sign in (invite) ─▶ Dashboard (3 lists) │ Thread view │ My Settings   │
 │                                          │ Admin: invites, users, usage│
 └───────────────┬───────────────────────────────────────────────────────┘
                 │ read/write (scoped by user_id)
                 ▼
        ┌───────────────────────────────────────────────────────────┐
        │                Database (per-user rows)                   │
        │ users · invites · gmail_tokens(enc) · notify_targets ·    │
        │ threads · decisions · timers · gmail_drafts ·             │
        │ notifications · usage · actions_log                       │
        └───────────────────────────▲───────────────────────────────┘
                                    │
 ┌──────────────────────────────────┴──────────────────────────────┐
 │                      Worker (background)                        │
 │  shared clients (admin keys): JEV · OpenAI · Twilio · Telegram  │
 │  for each active user with Gmail connected:                     │
 │   1 Ingest ─▶ 2 Normalize ─▶ 3 JEV ─▶ 4 Policy ─▶ 5 Save         │
 │   ─▶ 6 Notify (urgent) ─▶ 7 Timer ─▶ 8 OpenAI draft              │
 │   ─▶ 9 Create Gmail draft                                       │
 └───┬────────────────┬───────────────┬───────────────┬────────────┘
     ▼                ▼               ▼               ▼
  Gmail API      TypeSafe JEV      OpenAI      WhatsApp (Twilio / free
 (user's token)   (admin key)    (admin key)   provider) + Telegram bot
```

- **Two processes:** the Streamlit UI and a background worker. The UI never runs timers.
- **Per-user isolation:** every table has `user_id`, and every query is filtered by the signed-in user.
- **JEV decides, code acts:** thresholds and actions are in plain, testable code.

---

## 5. Users: invite-only sign-in and settings

### 5.1 Roles
- **Admin:** created once from the command line (`create-admin`). Invites users, deactivates users, sees usage and costs. Is also a normal user with their own Gmail.
- **User:** invited only. Sees only their own data.

### 5.2 Invite flow
```
Admin → Admin page → "Invite" → enter email
   │     options: ☑ Send by email  (default on)
   ▼
App creates a single-use invite token (expires in 7 days)
   │
   ├─▶ [Send by email] → invite email sent automatically to that address
   │                     status shown: sent ✔ / failed ✘ (with Retry)
   ├─▶ [Copy link]     → copy-to-clipboard button, so the admin can share it
   │                     on WhatsApp, Slack, etc.
   ├─▶ checklist shown to admin:
   │     ☐ add this email as a Test User in the Google OAuth consent screen
   │       (Testing mode allows max 100 test users)
   ▼
User opens link → sets name + password → account created (invite marked used)
   ▼
User signs in → setup checklist → Connect Gmail → (optional) WhatsApp / Telegram
```

**Both delivery methods are always available.**
- The email is sent if the box is ticked.
- **Copy link** is always shown after the invite is created.

**Invite list (Admin page)** shows each invite's email, status (`pending / used / expired / revoked`), email delivery status, and expiry.

Actions per pending invite:
- **Resend email**
- **Copy link**
- **Regenerate link**: the old link stops working and a new one is created.
- **Revoke**

**Copy link after creation:**
- Only a hash of the token is stored, so the original link can't be rebuilt later.
- **Copy link** in the list therefore uses **Regenerate link** (new token, old one invalidated), then copies the new link.
- Right after creating the invite, the original link is shown and can be copied directly.

**Invite email (SMTP, admin account):**
- Sent through plain **SMTP** configured in `.env`. The default is the admin's Gmail with an **App Password** (needs 2-step verification on that Google account). Free, no subscription, and it does **not** need the `gmail.send` scope on the agent.
- Any other SMTP provider can be used by changing the `.env` values.
- Content:
  - subject "You're invited to InboxPilot AI"
  - who invited them
  - the invite link
  - expiry date
  - one line on what happens next ("sign in, then connect your Gmail")
- Plain text + simple HTML. No tracking.
- If sending fails, the invite still exists. The admin sees ✘ and can **Retry** or use **Copy link**.

**Other rules**
- No public sign-up page. A sign-in with no invite is rejected.
- Passwords are bcrypt hashed. Login attempts are rate-limited.
- Admin can **revoke** an unused invite and **deactivate** a user. Deactivating stops the worker for that user and revokes their Gmail token.

### 5.3 "My Settings" tab (per user)

| Section | What the user does | Check |
|---------|--------------------|-------|
| **Gmail** | **Connect Gmail** → Google consent. The screen first lists the permissions being granted: Read mail (`gmail.readonly`), Create drafts (`gmail.compose`), Labels (`gmail.modify`). **Send is not requested** in this phase | Shows the connected address, granted scopes, and **"expires in X days"**. Buttons: Reconnect / Disconnect |
| **WhatsApp** | Enter WhatsApp number → follow the opt-in step for the active provider (section 10) | **Send test message** |
| **Telegram** | Click **Link Telegram** → opens `t.me/<bot>?start=<one-time code>` → press Start | Shows "linked ✔". **Send test message** |
| **Preferences** | Mode (dev/live, admin can lock it), dev delay (default 60 min), first-sync window (days), notify for which buckets (default: Respond Now), quiet hours, Gmail labels on/off | — |

**Setup checklist:** Gmail connected ✔ · at least one notification channel ✔.
The worker processes a user only when Gmail is ✔.

### 5.4 Weekly Gmail reconnect (accepted for now)
- The Google app stays in **Testing** status, so Gmail refresh tokens **expire after 7 days**.
- The app stores `connected_at`, and the UI shows "expires in X days".
- **Day 6:** reminder in UI + Telegram/WhatsApp: *"Reconnect Gmail to keep the agent running."*
- **On expiry** (Gmail returns `invalid_grant`): mark Gmail ✘, pause that user, notify them. Nothing is lost; sync resumes from `historyId` after reconnecting.
- **Later:** submit the app for Google's restricted-scope verification to remove the weekly reconnect.

### 5.5 Secrets
- Admin keys live only in the server `.env`, never in the DB or the UI.
- User Gmail tokens are **encrypted** in the DB (Fernet, master key from `.env`).
- Never log tokens, email bodies or draft text.

---

## 6. End-to-end workflow (per user)

### Step 1 — Ingestion
1. Load the user's Gmail token. On `invalid_grant`, mark ✘ and notify (section 5.4).
2. **First run:** fetch INBOX threads from the last N days.
3. **Later runs:** incremental sync with `historyId`.
   - Dev: poll every 2–5 min.
   - Live: Gmail **push** (one Pub/Sub topic in the admin's project, `users.watch` per user, renewed daily), with a 5-min poll as a safety net.
4. For each thread, pull every message: headers, body, **inline images**, **attachments** (metadata plus attachmentId).
5. Skip the thread if the **latest message is from the user**.

### Step 2 — Normalize → Thread State
- Strip quoted replies and signatures.
- Extract PDF/DOCX/TXT text (truncated). Images → passed to JEV as images.
- Long threads: send the latest message in full and trim older ones.

### Step 3 — JEV call (one request per thread)
Question set in section 7.

### Step 4 — Policy engine → bucket
Section 8.

### Step 5 — Save state
Save the raw JEV answers, the decision, why/what, the timer, and the usage tokens. **No draft text.**

### Step 6 — Notify (Respond Now)
WhatsApp + Telegram, plus the UI (section 10).

### Step 7 — Timer
`action_at = now + delay`. Dev: 60 min. Live: 0.

### Step 8 — At `action_at`: re-check, then draft
- New message in the thread? → re-classify.
- User already replied, or made or edited a draft? → skip.
- Otherwise → OpenAI writes the draft (section 9).

### Step 9 — Create Gmail draft
Create a threaded draft (`threadId`, `In-Reply-To`, `References`) and add the label `agent/drafted`. Store only the draft ID. **Nothing is sent.**

---

## 7. JEV question set (one request)

| Question id | Type | Question / criteria | Used for |
|-------------|------|---------------------|----------|
| `needs_reply` | Noul | "Does the latest message expect a reply or action from the user?" | Do Not Respond screen |
| `is_automated` | Noul | "Is this an automated, bulk or marketing email (newsletter, notification, receipt, promo)?" | Do Not Respond screen |
| `intent` | Choice | `thank_you`, `acknowledgement`, `meeting_request`, `meeting_change`, `question`, `action_request`, `approval_needed`, `follow_up_reminder`, `complaint`, `invoice_payment`, `legal_contract`, `hr_personal`, `sales_pitch`, `newsletter_notification`, `other`, each with a distinguishing description | Why text, routing, future auto-send allowlist |
| `intent_fits` | Noul (companion) | "Does the email clearly fit one of these categories?" | Flags unclear emails for review |
| `urgency` | Score | 0 "no time pressure, informational" · 1 "reply expected in a few days" · 2 "reply expected today / deadline today" · 3 "sender is blocked or waiting now, deadline within hours, escalation" | Now vs. Today |
| `sensitive` | Noul | "Does the email involve money, contracts, legal, HR, credentials or personal data?" | UI flag; blocks future auto-send |
| `simple_reply_ok` | Noul | "Could a short polite reply be written without facts, decisions or commitments from the user?" | Future auto-send eligibility; draft hint |
| `needs_attachment` | Noul | "Does replying require reading or sending an attachment?" | UI flag; draft hint |

- **Why** (UI) is built in code from the top answers.
- **What** (UI) is a one-line summary returned by OpenAI together with the draft.

---

## 8. Policy engine (plain code)

Starting thresholds; tune them on real data.

```
1. Screen
   is_automated ≥ 0.7          → DO_NOT_RESPOND  (reason: automated)
   needs_reply ≤ 0.3           → DO_NOT_RESPOND  (reason: no reply expected)
   0.3 < needs_reply < 0.7     → DO_NOT_RESPOND  (reason: unsure, flagged "review")

2. Urgency
   P(urgency=3) ≥ 0.6          → RESPOND_NOW
   else                        → RESPOND_TODAY

3. Flags (UI only in this phase)
   intent_fits < 0.5 or low intent confidence → "review"
   sensitive ≥ 0.5                            → "sensitive"
   needs_attachment ≥ 0.7                     → "needs attachment"

4. Fallback
   JEV error / timeout / user over daily cap  → RESPOND_TODAY, flagged
```

**Action matrix (current phase: draft everything that needs a reply, send nothing)**

| Bucket | Notify | Automatic action (dev: +60 min, live: immediately) | Later phase (auto-send) |
|--------|--------|----------------------------------------------------|--------------------------|
| 🔴 Respond Now | UI + WhatsApp + Telegram | **Create Gmail draft** | Send if intent is allowlisted and checks pass; otherwise draft |
| 🟡 Respond Today | UI | **Create Gmail draft** | Same rule |
| ⚪ Do Not Respond | UI (review list) | **None** | None |

---

## 9. Draft generation (OpenAI, admin key)

- **Input:** trimmed Thread State, JEV intent and flags, the user's name.
- **Rules:**
  - Professional English, concise.
  - **No signature and no sign-off name.**
  - Never invent facts, dates, prices or commitments. Use placeholders like `[confirm date]` instead.
  - If `sensitive` or `needs_attachment` → keep it neutral.
- **Output (structured JSON):** `{ "what": "<one-line summary>", "body": "<reply>" }`.
- **Cost controls:**
  - lowest reasoning effort
  - `max_output_tokens` cap
  - thread trimming
  - one draft per new message
  - per-user daily cap
- **Regenerate** (UI): replaces the Gmail draft only if the user hasn't edited it.
- **Storage:** DB keeps only `gmail_draft_id`, never the text.

---

## 10. Notifications

### 10.1 Telegram (admin's single bot)
- One bot for all users. The token is in `.env`.
- **Linking:**
  1. The user clicks **Link Telegram** and the app creates a one-time code.
  2. This opens `t.me/<bot>?start=<code>`.
  3. The worker reads `/start <code>` (`getUpdates` polling) and saves the user's `chat_id`.
- Free, no subscription.

### 10.2 WhatsApp (no subscription)
A **provider interface** (`send_whatsapp(to, text)`), so the provider can be switched by a setting.

| Provider | Cost | Per-user setup | Limits | Use |
|----------|------|----------------|--------|-----|
| **Twilio Sandbox** | Pay per message from the admin's Twilio balance; no subscription | User sends `join <code>` to the sandbox number | **Users must re-join every 3 days**; 1 message / 3 s; testers only | **Dev** |
| **Twilio WhatsApp sender** (production) | Pay per message; no subscription | User opts in once | Needs a WhatsApp-enabled number + Meta business approval + **approved message template** for alerts | **Live** (when ready) |
| **CallMeBot** (free third party) | Free | User messages the CallMeBot contact once and pastes their personal API key into My Settings | Personal use only, one recipient per key, text only, no published SLA | **Free alternative** |

- **Recommendation:** use the **Twilio Sandbox in dev**. Then either move to a **Twilio WhatsApp sender** for live, or use **CallMeBot** if staying free matters more than reliability.
- **Avoid unofficial "WhatsApp Web" libraries.** They break WhatsApp's terms and risk the number being banned.

### 10.3 Message rules
- Content: *"🔴 Urgent email from <sender>: <subject>. Why: <reason>. Draft will be ready in Gmail at <time>."* plus a link to the thread in the UI.
- **No email body** in notifications (privacy).
- Log each notification (`sent/failed`) and retry with backoff. One channel failing does not block the other.
- One notification per thread per new message. Quiet hours queue them until morning.

---

## 11. Dev vs. Live mode

| Setting | Dev | Live |
|---------|-----|------|
| Fetch | Poll every 2–5 min | Gmail push (admin's Pub/Sub) + 5-min safety poll |
| Draft delay | 60 min (2 min for quick tests) | 0, draft immediately |
| Action | Create Gmail draft | Create Gmail draft |
| WhatsApp | Twilio Sandbox | Twilio sender or CallMeBot |
| Gmail accounts | Test accounts | Invited users' real inboxes |

---

## 12. State model (database)

SQLite with WAL mode for dev. Use SQLAlchemy so moving to Postgres is a config change.

| Table | Key fields |
|-------|------------|
| `users` | id, email, name, password_hash, role (`admin/user`), is_active, created_at |
| `invites` | id, email, token_hash, invited_by, expires_at, used_at, revoked_at, email_status (`not_sent/sent/failed`), email_sent_at, email_error |
| `gmail_tokens` | user_id, gmail_address, **encrypted_refresh_token**, scopes, connected_at, status (`ok/expired/revoked`) |
| `notify_targets` | user_id, channel (`whatsapp/telegram`), provider, address (number / chat_id), encrypted_provider_key (CallMeBot only), verified_at |
| `user_settings` | user_id, mode, dev_delay_min, sync_days, notify_buckets, quiet_hours, labels_enabled |
| `sync_state` | user_id, last_history_id, last_sync_at, watch_expiry |
| `threads` | user_id, thread_id, subject, last_message_id, last_sender, bucket, status (`open/drafted/done/dismissed`), flags |
| `jev_results` | user_id, thread_id, message_id, model_version, raw answers JSON |
| `decisions` | user_id, thread_id, bucket, intent, urgency, why, what |
| `timers` | user_id, thread_id, action_at, status (`pending/cancelled/fired/skipped`) |
| `gmail_drafts` | user_id, thread_id, gmail_draft_id, created_by, created_at, gmail_updated_at. **No text** |
| `notifications` | user_id, thread_id, channel, status, sent_at, error |
| `usage` | user_id, date, jev_input_tokens, jev_output_tokens, openai_input_tokens, openai_output_tokens, whatsapp_msgs, est_cost |
| `actions_log` | user_id, thread_id, actor (`user/agent/admin`), action, details, timestamp |

**Not saved:** draft text, raw attachment files, admin API keys (those stay in `.env`).

---

## 13. Worker and cost control

- One scheduler (e.g. APScheduler with a DB job store):
  - `sync_user(user_id)` per poll/push
  - `fire_timer(timer_id)`
  - `telegram_updates()`
  - `renew_gmail_watch()`
  - `gmail_expiry_reminders()`
- **Shared clients** for JEV, OpenAI, Twilio and Telegram, created once from `.env`.
- **Isolation:** one user's failure never stops others. Per-user sync concurrency is 1.
- **Global rate limits** on JEV and OpenAI calls (one admin account serves everyone).
- **Per-user daily caps** (settable by admin): max JEV calls, max drafts, max WhatsApp messages. When a user hits a cap: no new drafts, items stay in the list, and the admin sees it.
- **Usage page (admin):** tokens and estimated cost per user per day.

---

## 14. UI (Streamlit)

| Page | Who | Contents |
|------|-----|----------|
| **Sign in** | All | Email + password. No sign-up link |
| **Accept invite** | Invitee | Opened from the invite link: set name + password |
| **Dashboard** | User | 3 tabs: 🔴 Now (countdown in dev) · 🟡 Today (What / Why) · ⚪ Do Not Respond (reason, review) |
| **Thread view** | User | Full thread, attachments and images, JEV answers and flags, draft preview, **Regenerate**, **Open in Gmail**, Move bucket, Dismiss |
| **My Settings** | User | Section 5.3, setup checklist, Gmail expiry countdown |
| **Activity log** | User | Drafts created, notifications sent, errors |
| **Admin** | Admin | Invite (send by email + copy link), invite list (resend / regenerate / revoke), deactivate users; usage and costs; daily caps; mode (dev/live); system health (JEV / OpenAI / Twilio / Telegram / SMTP status) |

---

## 15. Roadmap

### Phase 0 — Admin setup
> Guide: [docs/phase0-setup.md](docs/phase0-setup.md) · Checks: `python scripts/phase0/run_all.py`

- [x] Google Cloud project: enable the Gmail API, OAuth consent screen (Testing), Web OAuth client, redirect URI
- [x] TypeSafe key; run the JEV quick start
- [x] OpenAI key; test `gpt-5-nano` on a sample email
- [x] Telegram bot (BotFather); Twilio account + WhatsApp Sandbox
- [x] SMTP for invite emails: Gmail App Password on the admin account (or another SMTP provider)
- [x] `.env` with all admin keys + encryption master key + SMTP settings
- [ ] 2 test Gmail accounts (to prove multi-user). 1 of 2 done; the second account will be checked in Phase 1
- **Done when:** every external API responds from a test script

> ✅ **Completed 2026-11-26.** All 7 checks passed in one full run (secret, JEV, OpenAI, Telegram, WhatsApp, SMTP, Gmail).
> Notes for later phases:
> - `gpt-5-nano` still adds "Best regards, [Your Name]" and a "Subject:" line. Phase 5 must use structured output (body only) and strip sign-offs.
> - JEV on the sample urgent email: needs_reply 0.98, automated 0.05, intent action_request (0.84), urgency 2.68/3. This sample would land in Respond Now.
> - Twilio Sandbox: rejoin every 3 days (`join <code>`).

### Phase 1 — Users, invites, sign-in, My Settings
> Run & test guide: [docs/phase1-run.md](docs/phase1-run.md)

- [x] DB schema (Phase 1 tables: users, invites, auth_sessions, gmail_tokens, oauth_states, audit_log), encryption helper, `create-admin` command
- [x] Invite flow, accept invite, sign in / out (cookie-backed session, 7 days), lockout after 5 failed attempts
- [x] Invite delivery: **send by email (SMTP)** with sent/failed status, and a **copy-to-clipboard** link
- [x] Admin page: invite list (email new link / copy new link / revoke), activate/deactivate users
- [x] My Settings: **Connect Gmail** (OAuth web flow + PKCE), expiry countdown, Test connection, Reconnect, Disconnect, change password
- [x] Automated tests: 38 passing (services + Streamlit AppTest)
- [ ] Manual end-to-end check with 2 real test accounts (checklist in the guide). Admin sign-in + real Gmail connect ✅ (2026-11-26); second invited user still to test
- **Done when:** the admin invites 2 test users, one by email and one by copied link. Each signs in and connects their own Gmail, and neither can see the other's data

### Phase 2 — Ingestion (read-only, per user)
> Run & test guide: [docs/phase2-run.md](docs/phase2-run.md)

- [x] Gmail fetch: threads, messages, inline images, attachments; full sync (last N days) then `historyId` incremental sync; 404 history → full sync; per-user lease (no double sync)
- [x] DB stores metadata only (`gmail_threads`, `gmail_messages`, `sync_state`); content is fetched live when needed
- [x] Normalizer → Thread State: HTML→text, quoted replies + signatures stripped, PDF/DOCX/TXT excerpts, images (bytes for JEV), automated-mail header signals, "you replied last" flag
- [x] `invalid_grant` detection → Gmail marked expired, sync refuses until reconnect
- [x] Retry with backoff on 403 rate-limit / 429 / 5xx; access token cached per user
- [x] Dashboard: Sync now, synced inbox table, "What JEV will see" inspector; CLI `sync` / `show-thread`
- [x] Tests: 67 passing
- [x] Real inbox check (2026-11-26): 44 threads full sync in 22s; incremental ≈1s; 47/47 threads normalized, 0 errors, 0 quoted text left
- [ ] Second user's inbox (pending the Phase 1 invite test)
- **Done when:** both inboxes sync independently into the DB

### Phase 3 — JEV classification + policy
> Run / label / tune guide: [docs/phase3-run.md](docs/phase3-run.md)

- [x] JEV adapter (one request, 8 questions) + raw answers stored (`jev_results`) + per-user daily usage (`usage_daily`) + daily cap
- [x] Policy engine: prescreen rule (no-reply + bulk headers, no JEV call), skip when user replied last, thank-you always drafted, fallback to Today+review on JEV error; unit tests on fixed JEV outputs
- [x] Pipeline: only new latest messages, 3 parallel workers, traced in LangSmith (`classify.user`)
- [x] Labelling page + evaluation (critical / late / safe errors) + offline threshold tuning (admin, no JEV calls); CLI `classify`, `eval --tune --apply`
- [x] Real inbox run (2026-11-27): 57 threads, 48 JEV calls, ~0.3 s median, ~2.4k in / 260 out tokens per call. Fixed: Gmail per-minute quota retries, "sensitive" question too broad (flag threshold 0.7)
- [ ] Label ~50 real emails (needs person-to-person emails; current inbox is mostly newsletters) and tune
- **Done when:** buckets match your labels on most emails, and mistakes go to the safer bucket

### Phase 4 — Dashboard
> Guide: [docs/phase4-run.md](docs/phase4-run.md)

- [x] Inbox page with 4 tabs (🔴 Now · 🟡 Today · ⚪ Do Not Respond · ✔ Handled) and counts; 20 per page + Show more
- [x] Cards: sender, time, why, flags, "moved by you", "new message: re-classify"; actions Done / Dismiss / Reviewed / Move / Reopen
- [x] Thread view (dialog): cleaned messages, attachments + excerpts, images, JEV answers, Thread State, Open in Gmail
- [x] Triage state per message (`thread_triage`): a new message reopens the thread and clears the override
- [x] Moves and "Reviewed" are saved as labels and feed Phase 3 evaluation/tuning
- [x] Tests: 99 passing; real inbox render check (56 threads, no errors, ~2 s)
- **Done when:** each user can triage their inbox in the UI

### Phase 5 — Drafts (OpenAI → Gmail Drafts)
> Guide: [docs/phase5-run.md](docs/phase5-run.md)

- [x] Draft writer: `gpt-5-nano`, minimal reasoning, strict JSON schema (`what` + `body`), rules from section 9; sign-off / subject / name stripped in code
- [x] Threaded Gmail draft: same threadId, `In-Reply-To` / `References`, "Re:" subject, reply-all (sender/Reply-To in To, others in Cc, never the user)
- [x] Regenerate updates the same Gmail draft; **user edits detected via Gmail's draft message id and never overwritten**; deleted/sent drafts detected
- [x] No draft text stored: `gmail_drafts` keeps ids + one-line "what"; usage (`drafts`, OpenAI tokens) + daily cap (100)
- [x] UI: ✍️ Draft on cards, "📝 draft ready", What line; thread view shows the draft live from Gmail + Regenerate
- [x] Fixed (found in real run): Gmail returns drafts inside threads (DRAFT label). Now ignored everywhere, otherwise drafted threads looked like "you replied last"
- [x] Additive DB migrations in `init-db` (new columns on existing tables)
- [x] Tests: 119 passing; real run: create 10.6 s, regenerate 4.7 s, threaded correctly, test draft removed
- **Done when:** drafts appear correctly threaded in Gmail, in professional English with no signature

### Phase 6 — Worker, timers, notifications
> Guide + end-to-end test: [docs/phase6-run.md](docs/phase6-run.md)

- [x] Worker `python -m agent.worker`: 30 s ticks, per-user sync/classify (dev 3 min, live 1 min), single-instance heartbeat, one user's failure never stops others
- [x] Persistent timers (`draft_timers`): dev +60 min / live immediate; only mail < 48 h; re-checks before drafting (done/dismissed/moved, replied, newer message, existing draft incl. the user's own Gmail draft); retries ×3
- [x] Telegram: admin's bot, one-time `t.me/<bot>?start=<code>` linking, alerts
- [x] WhatsApp: provider interface; Twilio (admin) + CallMeBot (user key); phone validation
- [x] Alert queue (`notifications`): dedupe per (kind, message, channel), backoff 1/2/5/15/30 min, daily WhatsApp cap, never the email body
- [x] Gmail day-6 reminder + expired alert (once per connection)
- [x] UI: My Settings → Notifications; Admin → Automation (mode, delay, worker status, recent timers/alerts); Inbox countdown "⏱ auto-draft at …"
- [x] Per-user daily caps: JEV 300 · drafts 100 · WhatsApp 30
- [x] Tests: 139 passing (tests can no longer reach real Telegram/Twilio/OpenAI/JEV); real `--once` tick on the inbox OK
- [x] End-to-end with real alerts (link Telegram/WhatsApp, send test emails from the 2nd account; see guide)
- **Done when:** an urgent email triggers WhatsApp + Telegram immediately and gets a Gmail draft after the delay. A Respond Today email gets a draft. A newsletter gets nothing

### Phase 7 — Live mode + hardening
Hosting decision: **GCP Compute Engine e2-micro (Always Free, US region)** + **DuckDNS** subdomain + Caddy (auto HTTPS). Guide: `docs/phase7-deploy.md`
- [x] Gmail push: `users.watch` → Pub/Sub topic → **pull** subscription read by the worker (no public endpoint); watch renewed daily, reset on reconnect, failures retried after 30 min
- [x] Worker: push → immediate sync; safety poll every 10 min (admin-configurable); 10 s ticks in live mode; SIGTERM-safe; takes over a crashed worker's lock on the same host
- [x] Admin → Automation: push on/off, per-user watch expiry / last push / errors, safety-poll setting
- [x] Deploy kit `deploy/`: `setup.sh` (swap, venv, systemd web + worker, Caddy HTTPS, DuckDNS timer, nightly SQLite backup, journald caps), `update.sh`, `package.ps1`
- [ ] Deploy on the VM and verify live mode end-to-end (urgent email → alert + draft within ~1 min)
- [ ] Production WhatsApp: Twilio sender + approved alert template, or CallMeBot
- [ ] Retries and error handling (Gmail quota, JEV/OpenAI, notifications)
- [ ] Admin usage/cost page; activity log page
- [ ] Postgres if users grow beyond a handful

### Showcase additions (portfolio)
- [x] Public demo: "Try the live demo" → private fictional inbox per visitor (in-memory Gmail, canned JEV/OpenAI), simulate-new-email, read-only settings, skipped by the worker, deleted after 2 h (max 30)
- [x] Evaluation: precision/recall/F1 per list, confusion matrix, missed/late counts, threshold tuning, plain-LLM baseline, Markdown report (Admin → 🎯 Evaluation, `cli eval --baseline --report`)
- [x] Usage & performance: cost per email (tokens × price), p50/p95 latency email → classified / alert / draft (Admin → 📈)
- [x] CI/CD: GitHub Actions ruff + pytest on 3.11/3.12; SSH deploy to the VM on main with health check (`docs/ci-cd.md`)
- [ ] Label ~100 real emails and publish `docs/evaluation.md`
- [ ] Enable auto-deploy (deploy user + GitHub secrets)

### Phase 8 — Later
- [ ] Google restricted-scope verification (removes the weekly reconnect)
- [ ] Auto-send for allowlisted intents (`thank_you`, `acknowledgement`), opt-in per user, `gmail.send` scope, full audit

---

## 16. Decisions log

| Topic | Decision |
|-------|----------|
| Invite delivery | **Both:** auto-send by email (SMTP) **and** a copy-to-clipboard link |
| Mode control | Admin sets dev/live **globally** for all users |
| Daily caps (per user, admin can change) | 300 JEV calls · 100 drafts · 30 WhatsApp alerts |
| Draft behaviour | Every reply-needed email → Gmail draft; nothing sent |
| Text model | OpenAI `gpt-5-nano` (configurable) |
| Draft style | Professional English, no signature |
| Shared keys | JEV, OpenAI, Twilio, Telegram bot, Google OAuth app, SMTP: all admin's |
| Per-user config | Connect Gmail + notification destinations + preferences |
| Sign-in | Invite-only |
| WhatsApp | Twilio Sandbox (dev) → Twilio sender or CallMeBot (live); no subscriptions |
| Gmail token expiry | Weekly reconnect accepted; day-6 reminder |

No open questions remain. Phase 0 is complete. Next step: **Phase 1 — Users, invites, sign-in, My Settings**.
