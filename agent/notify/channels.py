"""Low-level senders. Admin credentials come from .env; user-specific data from NotifyTarget."""

import os
import re
from functools import lru_cache

import requests

from agent.security import decrypt

PHONE_RE = re.compile(r"^\+[1-9]\d{7,14}$")


class ChannelError(Exception):
    """Delivery failed; message is safe to show in the UI."""


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


# ---------- Telegram ----------

def telegram_configured() -> bool:
    return bool(_env("TELEGRAM_BOT_TOKEN"))


def telegram_api(method: str, **params):
    token = _env("TELEGRAM_BOT_TOKEN")
    if not token:
        raise ChannelError("Telegram bot is not configured on the server.")
    try:
        data = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params or None, timeout=20).json()
    except (requests.RequestException, ValueError) as exc:
        raise ChannelError(f"Telegram unreachable: {type(exc).__name__}") from exc
    if not data.get("ok"):
        raise ChannelError(f"Telegram: {data.get('description', 'error')}")
    return data["result"]


@lru_cache
def telegram_bot_username() -> str:
    return telegram_api("getMe")["username"]


def send_telegram(chat_id: str, text: str) -> None:
    telegram_api("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview=True)


# ---------- WhatsApp ----------

def whatsapp_provider() -> str:
    return _env("WHATSAPP_PROVIDER", "twilio").lower()


def normalize_phone(phone: str) -> str:
    phone = re.sub(r"[\s\-()]", "", phone or "")
    if phone and not phone.startswith("+"):
        phone = "+" + phone
    if not PHONE_RE.match(phone):
        raise ChannelError("Enter the number in international format, e.g. +919876543210.")
    return phone


def send_whatsapp(phone: str, text: str, encrypted_key: str | None = None) -> None:
    provider = whatsapp_provider()
    if provider == "twilio":
        _send_twilio(phone, text)
    elif provider == "callmebot":
        if not encrypted_key:
            raise ChannelError("CallMeBot API key missing. Add it in My Settings.")
        _send_callmebot(phone, text, decrypt(encrypted_key))
    else:
        raise ChannelError(f"Unknown WHATSAPP_PROVIDER '{provider}'.")


def _send_twilio(phone: str, text: str) -> None:
    sid, token = _env("TWILIO_ACCOUNT_SID"), _env("TWILIO_AUTH_TOKEN")
    if not (sid and token):
        raise ChannelError("Twilio is not configured on the server.")
    from twilio.base.exceptions import TwilioRestException
    from twilio.rest import Client

    sender = _env("TWILIO_WHATSAPP_FROM", "+14155238886")
    try:
        msg = Client(sid, token).messages.create(from_=f"whatsapp:{sender}", to=f"whatsapp:{phone}", body=text)
    except TwilioRestException as exc:
        hint = " (join the Twilio sandbox first)" if exc.code == 63015 else ""
        raise ChannelError(f"Twilio error {exc.code}{hint}: {exc.msg}") from exc
    if msg.status in ("failed", "undelivered"):
        raise ChannelError(f"Twilio status {msg.status} (error {msg.error_code})")


def _send_callmebot(phone: str, text: str, apikey: str) -> None:
    try:
        r = requests.get("https://api.callmebot.com/whatsapp.php",
                         params={"phone": phone.lstrip("+"), "text": text, "apikey": apikey}, timeout=30)
    except requests.RequestException as exc:
        raise ChannelError(f"CallMeBot unreachable: {type(exc).__name__}") from exc
    body = r.text.lower()
    if r.status_code != 200 or "apikey is invalid" in body or "error" in body[:200]:
        raise ChannelError(f"CallMeBot rejected the message (HTTP {r.status_code}).")
