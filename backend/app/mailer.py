"""Outgoing email (2 Dec 2026): Admin password reset links and security notices, sent through Gmail SMTP.

Connection: SMTP_HOST:SMTP_PORT (smtp.gmail.com:587), upgraded with STARTTLS (certificate checked) BEFORE logging in
with SMTP_USERNAME and the Gmail App Password in SMTP_PASSWORD. A server that does not offer STARTTLS is refused, so the
password is never sent in clear text.

Logging: only what kind of email was sent and the outcome. Never the SMTP password, a reset link or token, a
password, or the full recipient address (it is masked).
"""
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from .config import settings

log = logging.getLogger("ims.mail")


class MailError(Exception):
    """Sending failed. The message is safe to log (no secrets)."""


def mask(address: str | None) -> str:
    if not address or "@" not in address:
        return "(none)"
    name, _, domain = address.partition("@")
    return f"{name[:1]}***@{domain}"


def configured() -> bool:
    return settings.smtp_configured


def _sender() -> str:
    return settings.smtp_from_email or settings.smtp_username


def build(to: str, subject: str, text: str, html: str | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((settings.smtp_from_name, _sender()))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=_sender().partition("@")[2] or None)
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def _deliver(msg: EmailMessage) -> None:
    """One SMTP conversation: EHLO, STARTTLS (required), EHLO, AUTH, send. Tests replace this function."""
    context = ssl.create_default_context()
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds) as smtp:
        smtp.ehlo()
        if not smtp.has_extn("starttls"):
            raise MailError("the mail server does not offer STARTTLS; not sending the password in clear text")
        smtp.starttls(context=context)
        smtp.ehlo()
        smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        smtp.send_message(msg)


def send(to: str, subject: str, text: str, html: str | None = None, kind: str = "email") -> None:
    """Send now. Raises MailError (safe message) on any failure."""
    if not configured():
        raise MailError("email is not set up (SMTP_USERNAME / SMTP_PASSWORD missing)")
    try:
        _deliver(build(to, subject, text, html))
    except MailError:
        raise
    except smtplib.SMTPAuthenticationError as e:
        raise MailError("the mail server refused the login (check SMTP_USERNAME and the Gmail App Password)") from e
    except (smtplib.SMTPException, OSError, ssl.SSLError) as e:
        raise MailError(f"could not send ({type(e).__name__})") from e
    log.info("Sent %s to %s", kind, mask(to))


def send_quietly(to: str, subject: str, text: str, html: str | None = None, kind: str = "email") -> bool:
    """For background sends after the response: never raises, logs the outcome without secrets."""
    try:
        send(to, subject, text, html, kind)
        return True
    except MailError as e:
        log.warning("Could not send %s to %s: %s", kind, mask(to), e)
        return False
