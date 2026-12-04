"""Check SMTP for invite emails by sending one test email."""

import smtplib
from email.message import EmailMessage

from _common import env, main

NAME = "SMTP (invite emails)"


def check() -> str:
    host = env("SMTP_HOST")
    port = int(env("SMTP_PORT", required=False, default="587"))
    user = env("SMTP_USER")
    password = env("SMTP_PASSWORD")
    if host == "smtp.gmail.com":
        password = password.replace(" ", "")  # Gmail shows App Passwords with spaces
    sender = env("SMTP_FROM", required=False, default=user)
    to = env("TEST_EMAIL_TO", required=False, default=user)

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = "InboxPilot AI: Phase 0 SMTP test"
    msg.set_content("If you can read this, invite emails will work.")

    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=30)
    else:
        server = smtplib.SMTP(host, port, timeout=30)
        server.starttls()
    with server:
        server.login(user, password)
        server.send_message(msg)
    return f"sent test email from {sender} to {to}"


if __name__ == "__main__":
    main(check, NAME)
