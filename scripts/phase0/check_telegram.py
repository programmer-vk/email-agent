"""Check the Telegram bot token, help find your chat id, and send a test message."""

import requests

from _common import env, main

NAME = "Telegram bot"


def _call(base: str, method: str, **params) -> dict:
    data = requests.post(f"{base}/{method}", json=params or None, timeout=15).json()
    if not data.get("ok"):
        raise RuntimeError(f"{method}: {data.get('description', data)}")
    return data["result"]


def check() -> str:
    base = f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}"
    bot = _call(base, "getMe")
    print(f"  Bot: @{bot['username']}")

    chat_id = env("TEST_TELEGRAM_CHAT_ID", required=False)
    if not chat_id:
        updates = _call(base, "getUpdates")
        chats = {}
        for u in updates:
            m = u.get("message") or {}
            chat = m.get("chat")
            if chat:
                chats[chat["id"]] = chat.get("username") or chat.get("first_name") or ""
        if not chats:
            return (
                f"token OK. Now open t.me/{bot['username']}, press Start, "
                "then run this check again to find your chat id"
            )
        for cid, who in chats.items():
            print(f"  Found chat: {cid} ({who})  -> put this in TEST_TELEGRAM_CHAT_ID")
        return "token OK; set TEST_TELEGRAM_CHAT_ID and run again to send a test message"

    _call(base, "sendMessage", chat_id=chat_id, text="✅ InboxPilot AI: Phase 0 Telegram test")
    return f"@{bot['username']} sent a test message to chat {chat_id}"


if __name__ == "__main__":
    main(check, NAME)
