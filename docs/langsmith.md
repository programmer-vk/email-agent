# LangSmith tracing

Every request the agent makes, and its result, can be traced to LangSmith: inputs, outputs, timing, errors and token usage.

## What is traced

| Trace name | What you see |
|------------|--------------|
| `gmail.sync_user` | One sync run: mode (full/incremental), counts, errors |
| ↳ `gmail.full_sync` / `gmail.incremental_sync` | Which threads changed, new history id |
| ↳ `gmail.sync_thread` | Each thread fetched and its outcome (new / updated / unchanged / removed) |
| `gmail.thread_state` | The cleaned Thread State: exactly what JEV will see |
| `jev.system_one` | JEV questions (type, instructions, criteria) → typed answers, probabilities, confidence, tokens |
| `ChatOpenAI` / `OpenAI` | Draft prompts, responses, token usage, cost |

The JEV and OpenAI traces currently come from the Phase 0 checks. Phase 3 (classification) and Phase 5 (drafts) use the same helpers (`agent.tracing.jev_system_one`, `agent.tracing.wrap_openai`).

## Enable

1. Create an API key at https://smith.langchain.com → **Settings → API Keys**.
2. In `.env`:
   ```
   LANGSMITH_TRACING=true
   LANGSMITH_API_KEY=lsv2_...
   LANGSMITH_PROJECT=gmail-agent
   LANGSMITH_ENDPOINT=https://api.smith.langchain.com
   LANGSMITH_HIDE_CONTENT=true
   LANGSMITH_WORKSPACE_ID=...   # required for organization-level service keys (lsv2_sk_...)
   ```
   Without the workspace ID, a service key gets **403 Forbidden** on every upload. Find the ID under **Settings → Workspaces**.
3. Restart the app or CLI, then run, for example:
   ```powershell
   .\.venv\Scripts\python.exe scripts/phase0/check_jev.py
   .\.venv\Scripts\python.exe scripts/phase0/check_openai.py
   .\.venv\Scripts\python.exe -m agent.cli sync --email you@example.com
   ```
4. Open the `gmail-agent` project in LangSmith.

## Privacy: `LANGSMITH_HIDE_CONTENT`

| Value | Sent to LangSmith |
|-------|-------------------|
| `true` (default) | Structure, IDs, counts, flags, JEV scores/probabilities, timing, tokens. Email text, subjects, names, addresses, prompts and drafts are replaced with `[redacted N chars]` |
| `false` | Everything, including full email content of **every user** and the draft text |

Use `false` only for debugging on test inboxes. Invited users' emails would be stored in LangSmith.

Never traced in either mode: Gmail tokens, API keys, passwords, raw attachment or image bytes.

## Turning it off

Set `LANGSMITH_TRACING=false` (the default). All tracing code becomes a no-op. The tests always run with tracing off.
