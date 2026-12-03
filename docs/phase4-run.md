# Phase 4 — Inbox triage

**Restart Streamlit after updating** (Ctrl+C, then run again). Streamlit's auto-reload doesn't pick up changes in `agent/`.

```powershell
.\.venv\Scripts\python.exe -m agent.cli init-db      # adds the thread_triage table
.\.venv\Scripts\python.exe -m streamlit run ui/app.py
```

## The Inbox page

| Tab | Contains | Card actions |
|-----|----------|--------------|
| 🔴 Respond Now | Urgent threads | Open · ✔ Done · ✖ Dismiss · Move |
| 🟡 Respond Today | Needs a reply + not-yet-classified threads | Open · ✔ Done · ✖ Dismiss · Move |
| ⚪ Do Not Respond | Agent thinks no reply is needed | Open · 👁 Reviewed (agree) · ✖ Dismiss · Move |
| ✔ Handled | Done / dismissed / reviewed | Open · ↩ Reopen |

- **Open**: thread view with the cleaned messages, attachments (with text excerpts), images, JEV answers, the exact Thread State JEV saw, and **Open in Gmail**.
- **Move**: puts the thread in another list. It shows "✋ moved by you" and is **saved as a label**, so your corrections count in 🏷️ Label accuracy and threshold tuning.
- **👁 Reviewed**: agrees with "no reply needed" (also saved as a label).
- **New messages**: when someone replies to a thread you handled, it comes back as open, your override is cleared, and it shows "⏳ new message". **Sync & classify** puts it in the right list.
- Threads where you sent the last message don't appear (nothing to answer).

## Notes

- Triage actions only change the app's view. **Nothing is changed in Gmail** in this phase.
- Each list shows 20 cards at a time; use **Show more** for the rest.
