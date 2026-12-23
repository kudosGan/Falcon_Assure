"""Email. Demo mode and missing SMTP settings never send anything real."""
import logging
import smtplib
from email.message import EmailMessage

from ..config import settings

log = logging.getLogger("falcon.mail")
LOCAL_CATCHERS = {"mailpit", "localhost", "127.0.0.1"}


def send(to: str, subject: str, body: str):
    if not settings.smtp_host or (settings.demo_mode and settings.smtp_host not in LOCAL_CATCHERS):
        log.info("mail not sent (no SMTP or demo mode): %s -> %s", subject, to)
        return
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = settings.mail_from, to, subject.replace("\n", " ")
    message.set_content(body)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=5) as smtp:
            smtp.send_message(message)
    except OSError as error:
        log.warning("mail failed: %s", error)
