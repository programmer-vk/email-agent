# Phase 3 — Classification: Run, Label, Tune

Each synced inbox thread whose latest message is new gets one decision:

| Step | What happens |
|------|--------------|
| You sent the latest message | **skip**, with no JEV call |
| No-reply sender + unsubscribe/bulk headers | **⚪ Do Not Respond** (rule, no JEV call) |
| Daily JEV limit reached (`DAILY_JEV_CAP`, default 300 per user) | **🟡 Today** + `review` flag |
| Otherwise | One JEV request (8 questions) → policy → **🔴 Now / 🟡 Today / ⚪ Do Not Respond** |
| JEV error | **🟡 Today** + `review` flag (never silently dropped) |

The policy rules (defaults; the admin can tune them):
- automated ≥ 0.7 → Do Not Respond
- sales pitch / newsletter intent ≥ 0.7 → Do Not Respond
- needs reply ≤ 0.3 → Do Not Respond
- needs reply between 0.3 and 0.7 → Do Not Respond + `review`
- **thank-you** emails always get a draft (Respond Today)
- P(most urgent level) ≥ 0.6 → **Respond Now**, otherwise Respond Today
- Flags: `sensitive` (≥ 0.7), `needs_attachment` (≥ 0.7), `review` (unclear intent)

## Run

```powershell
.\.venv\Scripts\python.exe -m agent.cli init-db        # adds the Phase 3 tables
.\.venv\Scripts\python.exe -m streamlit run ui/app.py
```
- **Dashboard → 🔄 Sync & classify.** The table shows List, Intent, Why and Flags, with counts per list.
- CLI: `python -m agent.cli classify --email you@gmail.com`

## Label ~50 emails (🏷️ Label page)

For each email, pick where it **should** go. The top of the page shows:
- how many are labelled, and how many the agent got right
- **Missed replies (critical)**: needed a reply, but the agent said Do Not Respond
- **Urgent shown as Today**
- a confusion matrix

Use **Disagreements** to see where you and the agent differ.

**Admin → 🛠️ Tune thresholds** re-runs the policy on the stored JEV answers (no new JEV calls). It finds thresholds with the fewest missed replies, then the fewest late urgents, then the fewest errors, and can **apply** them. CLI:

```powershell
.\.venv\Scripts\python.exe -m agent.cli eval                 # report
.\.venv\Scripts\python.exe -m agent.cli eval --tune          # suggest
.\.venv\Scripts\python.exe -m agent.cli eval --tune --apply  # save
```

## Getting a useful label set

You need emails from **real people** that need replies, not only newsletters:
- Sync further back: set `GMAIL_SYNC_DAYS=30` in `.env`. The next sync is still incremental, so to re-pull the window, delete the `sync_state` row or wait for a history expiry.
- Or, from your second test account, send ~15–20 varied emails: an urgent request ("need this in an hour"), questions, a meeting request, a thank-you, an FYI, an invoice.

## Settings (`.env`, optional)

```
DAILY_JEV_CAP=300           # JEV calls per user per day
CLASSIFY_BATCH_LIMIT=60     # threads per run
CLASSIFY_WORKERS=3          # parallel Gmail+JEV workers (more can hit Gmail's per-minute quota)
```
