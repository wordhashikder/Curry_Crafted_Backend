"""Outgoing email over SMTP (password-reset links).

Configure with SMTP_HOST, SMTP_PORT (587 STARTTLS or 465 implicit TLS), SMTP_USERNAME, SMTP_PASSWORD and SMTP_FROM.
Sending never raises into a request: a failure is logged (without credentials or message content) and reported as False,
so account endpoints can keep their generic responses.
"""

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr

from app.core.config import get_settings

log = logging.getLogger("app.mailer")


def configured() -> bool:
    s = get_settings()
    return bool(s.smtp_host and s.smtp_from and parseaddr(s.smtp_from)[1])


def _send_sync(to: str, subject: str, text: str, html: str | None) -> None:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = s.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    context = ssl.create_default_context()
    password = s.smtp_password.get_secret_value() if s.smtp_password else None
    if s.smtp_port == 465:
        with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=context, timeout=15) as smtp:
            if s.smtp_username and password:
                smtp.login(s.smtp_username, password)
            smtp.send_message(msg)
        return
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=15) as smtp:
        smtp.starttls(context=context)
        if s.smtp_username and password:
            smtp.login(s.smtp_username, password)
        smtp.send_message(msg)


async def send_email(to: str, subject: str, text: str, html: str | None = None) -> bool:
    if not configured():
        log.error("email is not configured (set SMTP_HOST and SMTP_FROM): a message could not be sent")
        return False
    try:
        await asyncio.to_thread(_send_sync, to, subject, text, html)
        return True
    except Exception as err:  # noqa: BLE001  # network, TLS, authentication or a refused recipient: never break the request
        log.error("email could not be sent: %s", type(err).__name__)
        return False
