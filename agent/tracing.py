"""Optional LangSmith tracing for requests and results.

Enable in .env:
    LANGSMITH_TRACING=true
    LANGSMITH_API_KEY=lsv2_...
    LANGSMITH_PROJECT=gmail-agent
    LANGSMITH_HIDE_CONTENT=true    # true: email text / drafts are redacted before leaving this machine

When disabled (default) every decorator here is a no-op.
"""

import os
from functools import lru_cache
from typing import Any, Callable

import agent.config  # noqa: F401  (loads .env)

# Keys whose string values are email content (or LLM prompts/outputs that contain it).
CONTENT_KEYS = {
    "text", "snippet", "subject", "text_excerpt", "body", "what", "from", "to", "cc",
    "participants", "name", "email", "instructions", "input", "content", "output_text",
    "arguments", "state", "draft",
}


def enabled() -> bool:
    flag = os.getenv("LANGSMITH_TRACING", "").strip().lower() in ("1", "true", "yes")
    return flag and bool(os.getenv("LANGSMITH_API_KEY", "").strip())


def hide_content() -> bool:
    return os.getenv("LANGSMITH_HIDE_CONTENT", "true").strip().lower() not in ("0", "false", "no")


def redact(value: Any, key: str | None = None) -> Any:
    """Replace content strings with a length marker; keep structure, numbers, ids, scores."""
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, key) for v in value]
    if isinstance(value, str) and key in CONTENT_KEYS:
        return f"[redacted {len(value)} chars]"
    if isinstance(value, bytes):
        return f"[{len(value)} bytes]"
    return value


@lru_cache
def client():
    """The shared LangSmith client (None when tracing is off)."""
    if not enabled():
        return None
    from langsmith import Client

    hide = redact if hide_content() else None
    return Client(hide_inputs=hide, hide_outputs=hide)


def traceable(*, name: str, run_type: str = "chain", tags: list[str] | None = None,
              process_inputs: Callable[[dict], dict] | None = None,
              process_outputs: Callable[[Any], dict] | None = None):
    """langsmith.traceable bound to our client; identity decorator when tracing is off."""
    if not enabled():
        return lambda fn: fn
    from langsmith import traceable as ls_traceable

    return ls_traceable(
        name=name, run_type=run_type, tags=tags or [], client=client(),
        process_inputs=process_inputs, process_outputs=process_outputs,
    )


def wrap_openai(openai_client):
    """Trace every OpenAI call (prompt, response, token usage)."""
    if not enabled():
        return openai_client
    from langsmith.wrappers import wrap_openai as ls_wrap

    return ls_wrap(openai_client, tracing_extra={"client": client()})


def flush() -> None:
    """Send pending traces. Call at the end of short-lived scripts / CLI commands."""
    c = client()
    if c is not None:
        c.flush()


# ---------- JEV ----------

def _jev_inputs(inputs: dict) -> dict:
    questions = inputs.get("questions") or {}
    return {
        "state": inputs.get("state"),
        "questions": {
            qid: {
                "type": type(q).__name__.lower(),
                "instructions": getattr(q, "instructions", None),
                "criteria": getattr(q, "criteria", None),
            }
            for qid, q in questions.items()
        },
        "model": inputs.get("model"),
    }


def _jev_outputs(response: Any) -> dict:
    if not hasattr(response, "model_dump"):
        return {"output": str(response)}
    out = response.model_dump(mode="json")
    usage = out.get("usage") or {}
    if usage:  # LangSmith shows token counts from usage_metadata
        i, o = usage.get("input_tokens") or 0, usage.get("output_tokens") or 0
        out["usage_metadata"] = {"input_tokens": i, "output_tokens": o, "total_tokens": i + o}
    return out


def jev_system_one(jev_client, state, questions: dict, **kwargs):
    """Call JEV (TypeSafe system_one) with tracing of the questions and the typed answers."""
    model = kwargs.pop("model", None)

    @traceable(name="jev.system_one", run_type="llm", tags=["jev"],
               process_inputs=_jev_inputs, process_outputs=_jev_outputs)
    def _call(state, questions, model=None):
        extra = {"model": model} if model else {}
        return jev_client.system_one(state, questions, **extra, **kwargs)

    return _call(state, questions, model=model)
