# Phase 5 — Reply drafts

**Restart Streamlit after updating** (Ctrl+C, then run again).

```powershell
.\.venv\Scripts\python.exe -m agent.cli init-db      # adds gmail_drafts + new usage columns (data kept)
.\.venv\Scripts\python.exe -m streamlit run ui/app.py
```

## Using it

- **🔴 Now / 🟡 Today cards → ✍️ Draft.** The reply is written and saved in **Gmail Drafts, inside the same thread**. The card then shows **What** (a one-line summary) and "📝 draft ready in Gmail".
- **Open (thread view) → ✍️ Reply draft** shows the draft **as it is in Gmail right now**, with **🔁 Regenerate**.
- **Nothing is ever sent.** You review and send from Gmail.

## Rules the drafts follow

- Professional English, 2–6 sentences, greeting on its own line.
- **No sign-off, signature or name.** If the model adds one anyway, code removes it.
- Never invents facts. Placeholders like `[confirm date]` mark what you must fill in.
- Sensitive emails or emails needing an attachment get a neutral "I'll review and follow up" reply.
- Reply-all: the sender (or Reply-To) in To, other original recipients in Cc, never you.

## Safety

| Situation | What happens |
|-----------|--------------|
| You **edited** the draft in Gmail | Regenerate is blocked, so your edits are kept. Detected through Gmail's draft message id, without storing any text |
| You **deleted or sent** the draft | Detected; you can draft again |
| You sent the latest message | No draft ("nothing to reply to") |
| Do Not Respond list | No draft button. Move the thread first if it needs a reply |
| Daily limit (`DAILY_DRAFT_CAP`, default 100 per user) | Clear message; try tomorrow |

The app database stores only the Gmail draft id and the one-line "what". **Draft text is never stored**; it's read live from Gmail when you open the thread.

## Cost

`gpt-5-nano`, minimal reasoning: a few hundred tokens per draft, about $0.0002. Daily token use per user is recorded in `usage_daily`.
