"""Check WhatsApp delivery with the configured provider (twilio | callmebot)."""

import time

import requests

from _common import env, main

NAME = "WhatsApp"
TEXT = "InboxPilot AI: Phase 0 WhatsApp test"


def _twilio(to: str) -> str:
    from twilio.rest import Client

    client = Client(env("TWILIO_ACCOUNT_SID"), env("TWILIO_AUTH_TOKEN"))
    sender = env("TWILIO_WHATSAPP_FROM", required=False, default="+14155238886")
    msg = client.messages.create(from_=f"whatsapp:{sender}", to=f"whatsapp:{to}", body=TEXT)
    print(f"  Queued: {msg.sid}")

    time.sleep(5)  # give Twilio a moment to report delivery
    msg = client.messages(msg.sid).fetch()
    if msg.status in ("failed", "undelivered"):
        hint = ""
        if msg.error_code == 63015:
            hint = " (your number hasn't joined the sandbox: send 'join <code>' to the sandbox number)"
        raise RuntimeError(f"status={msg.status}, error {msg.error_code}{hint}")
    return f"twilio status={msg.status} to {to}"


def _callmebot(to: str) -> str:
    r = requests.get(
        "https://api.callmebot.com/whatsapp.php",
        params={"phone": to, "text": TEXT, "apikey": env("CALLMEBOT_API_KEY")},
        timeout=30,
    )
    r.raise_for_status()
    body = " ".join(r.text.split())[:160]
    print(f"  Response: {body}")
    return f"callmebot request accepted for {to} (check your phone)"


def check() -> str:
    provider = env("WHATSAPP_PROVIDER", required=False, default="twilio").lower()
    to = env("TEST_WHATSAPP_TO")
    if provider == "twilio":
        return _twilio(to)
    if provider == "callmebot":
        return _callmebot(to)
    raise ValueError(f"unknown WHATSAPP_PROVIDER '{provider}' (use twilio or callmebot)")


if __name__ == "__main__":
    main(check, NAME)
