"""Plain SMTP sender (admin account). Used for invite emails."""

import smtplib
from email.message import EmailMessage

from agent.config import get_settings


class MailerError(Exception):
    pass


def send_email(to: str, subject: str, text: str, html: str | None = None) -> None:
    cfg = get_settings()
    if not (cfg.smtp_host and cfg.smtp_user and cfg.smtp_password):
        raise MailerError("SMTP is not configured (SMTP_HOST / SMTP_USER / SMTP_PASSWORD).")

    password = cfg.smtp_password
    if cfg.smtp_host == "smtp.gmail.com":
        password = password.replace(" ", "")  # Gmail App Passwords are shown with spaces

    msg = EmailMessage()
    msg["From"] = cfg.smtp_from or cfg.smtp_user
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")

    try:
        if cfg.smtp_port == 465:
            server = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=30)
        else:
            server = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30)
            server.starttls()
        with server:
            server.login(cfg.smtp_user, password)
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailerError(f"{type(exc).__name__}: {exc}") from exc
