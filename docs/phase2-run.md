# Phase 2 — Run & Test Guide

Phase 2 reads each user's Gmail (**read-only**: nothing is changed in Gmail), indexes inbox threads, and builds the cleaned **Thread State** that JEV will classify in Phase 3.

## Update

```powershell
cd D:\practice-projects\email-agent
.\.venv\Scripts\python.exe -m pip install -r requirements.txt   # or: uv pip install -r requirements.txt
.\.venv\Scripts\python.exe -m agent.cli init-db                 # adds the new tables; existing data is kept
```

Optional settings in `.env` (defaults shown):
```
GMAIL_SYNC_DAYS=3            # first sync: inbox threads from the last 3 days
GMAIL_SYNC_MAX_THREADS=200   # cap per full sync
```

## In the app

```powershell
.\.venv\Scripts\python.exe -m streamlit run ui/app.py
```
**Dashboard**
1. **🔄 Sync now**. The first run takes ~20–30 s for ~50 threads; later runs take ~1 s, because only changes are fetched.
2. **Inbox (synced)** table: time, sender, subject, message count, 📎 attachments, "You replied last", unread.
3. **🔍 What JEV will see**: pick a thread → **Show Thread State**. Check that:
   - the latest message text has no quoted history ("On … wrote:", "> …") and no signature
   - PDF / DOCX / TXT attachments show a `text_excerpt`
   - inline images appear below the JSON
   - threads where you sent the last message show "the agent will skip it"

## From the command line

```powershell
.\.venv\Scripts\python.exe -m agent.cli sync --email you@example.com    # one user (app account email)
.\.venv\Scripts\python.exe -m agent.cli sync --all                            # every connected user
.\.venv\Scripts\python.exe -m agent.cli show-thread --email you@example.com --latest 3
```

## What is stored

| Stored in the DB | Not stored |
|------------------|------------|
| Thread/message IDs, sender, recipients, subject, Gmail snippet, dates, labels, attachment names/types/sizes | Email bodies, attachment files, images. These are fetched live from Gmail when needed |

## Behaviour

- **First sync / old cursor.** If Gmail's change history is too old, the app does a full sync of the last N days.
- **Archived or deleted threads.** Archived threads are marked not-in-inbox; deleted threads are removed from the index.
- **Expired access.** If Google rejects the token, Gmail is marked expired. Sync stops with "Reconnect Gmail" until you reconnect in *My Settings*.
- **Rate limits.** Gmail rate limits and server errors are retried with backoff.
- **Overlapping syncs.** Two syncs for the same user can't overlap (a 10-minute lease).

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```
