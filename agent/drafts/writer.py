"""Write a reply with OpenAI (cheapest model, structured JSON output)."""

import json
import os
from dataclasses import dataclass
from functools import lru_cache

from agent.gmail.normalize import ThreadState
from agent.tracing import wrap_openai

INSTRUCTIONS = """You write email reply drafts on behalf of the user ({user_name}).
Rules:
- Reply to `latest_message` only; earlier messages are context.
- Professional English, concise (usually 2-6 sentences), polite and natural.
- Start with a short greeting on its own line using the sender's first name when known (e.g. "Hi Ann,"), then a blank line.
- Do NOT add any sign-off, closing phrase (e.g. "Best regards"), signature, or the user's name at the end.
- Do NOT write a subject line.
- Never invent facts, dates, times, prices, numbers, attachments or commitments. Where the user must
  decide or supply something, write a placeholder in square brackets, e.g. [confirm date], [attach report].
- If flags include "sensitive" or "needs_attachment", stay neutral: acknowledge, say the user will review
  and follow up; do not agree to anything.
- For a thank-you or acknowledgement, a brief friendly reply is enough.
Return JSON: "what" = one line (max 15 words) saying what the reply does; "body" = the reply text."""

SCHEMA = {
    "type": "object",
    "properties": {"what": {"type": "string"}, "body": {"type": "string"}},
    "required": ["what", "body"],
    "additionalProperties": False,
}


class WriterError(Exception):
    pass


@dataclass
class DraftText:
    what: str
    body: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0


@lru_cache
def _client():
    from openai import OpenAI

    return wrap_openai(OpenAI(api_key=os.getenv("OPENAI_API_KEY", "").strip() or None, timeout=60))


def build_input(state: ThreadState, intent: str | None, flags: list[str]) -> str:
    d = state.to_state()
    payload = {
        "subject": d["subject"],
        "latest_message": d["latest_message"],
        "earlier_messages": d["earlier_messages"],
        "attachments": [
            {"filename": a["filename"], **({"text_excerpt": a["text_excerpt"]} if a.get("text_excerpt") else {})}
            for a in d["attachments"]
        ],
        "intent": intent,
        "flags": flags,
    }
    return json.dumps(payload, ensure_ascii=False)


def write_draft(state: ThreadState, intent: str | None = None, flags: list[str] | None = None) -> DraftText:
    model = os.getenv("OPENAI_MODEL", "gpt-5-nano").strip() or "gpt-5-nano"
    effort = os.getenv("OPENAI_REASONING_EFFORT", "minimal").strip()
    kwargs = dict(
        model=model,
        instructions=INSTRUCTIONS.format(user_name=state.user.get("name") or "the user"),
        input=build_input(state, intent, flags or []),
        max_output_tokens=int(os.getenv("OPENAI_MAX_OUTPUT_TOKENS", "800")),
        text={"format": {"type": "json_schema", "name": "reply_draft", "schema": SCHEMA, "strict": True}},
    )
    if effort:
        kwargs["reasoning"] = {"effort": effort}

    resp = _client().responses.create(**kwargs)
    raw = (resp.output_text or "").strip()
    if not raw:
        raise WriterError(f"The model returned no text (status {resp.status}). Try again.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise WriterError("The model returned malformed output. Try again.") from exc
    body = (data.get("body") or "").strip()
    if not body:
        raise WriterError("The model returned an empty draft. Try again.")
    usage = resp.usage
    return DraftText(
        what=(data.get("what") or "").strip()[:200],
        body=body,
        model=getattr(resp, "model", model) or model,
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
    )
