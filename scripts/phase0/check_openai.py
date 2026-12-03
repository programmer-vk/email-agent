"""Check the OpenAI key and model: write one draft reply in the agreed style."""

from _common import env, main

NAME = "OpenAI (drafts)"

INSTRUCTIONS = (
    "You write email reply drafts for the user. Use professional English, concise and polite. "
    "Do not add a signature, sign-off name or closing name. "
    "Never invent facts, dates, prices or commitments; write a placeholder like [confirm date] "
    "where the user must decide."
)

SAMPLE_EMAIL = (
    "From: client@example.com\n"
    "Subject: Signed contract needed before 3pm today\n\n"
    "Hi, we need the signed contract back before 3pm today, otherwise the deal slips to "
    "next quarter. Can you confirm you will send it?"
)


def check() -> str:
    from openai import OpenAI

    from agent.tracing import wrap_openai

    client = wrap_openai(OpenAI(api_key=env("OPENAI_API_KEY")))  # traced in LangSmith when enabled
    model = env("OPENAI_MODEL", required=False, default="gpt-5-nano")
    effort = env("OPENAI_REASONING_EFFORT", required=False, default="")
    max_tokens = int(env("OPENAI_MAX_OUTPUT_TOKENS", required=False, default="800"))

    kwargs = dict(
        model=model,
        instructions=INSTRUCTIONS,
        input=f"Write a reply draft to this email:\n\n{SAMPLE_EMAIL}",
        max_output_tokens=max_tokens,
    )
    if effort:
        kwargs["reasoning"] = {"effort": effort}

    resp = client.responses.create(**kwargs)
    text = (resp.output_text or "").strip()
    if not text:
        raise RuntimeError(
            f"empty draft (status={resp.status}); raise OPENAI_MAX_OUTPUT_TOKENS "
            "or lower OPENAI_REASONING_EFFORT"
        )

    print("  --- draft ---")
    print("  " + text.replace("\n", "\n  "))
    print("  -------------")
    u = resp.usage
    return f"model={model}, tokens in={u.input_tokens} out={u.output_tokens}"


if __name__ == "__main__":
    main(check, NAME)
