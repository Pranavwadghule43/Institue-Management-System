"""Outgoing email: today only the password-reset link (app/security.py). Gmail SMTP with an App Password.

Settings in app/config.py (SMTP_*). Nothing here logs a recipient's message, a link, a token or the SMTP password: a
failure is logged by its error type only, because SMTP error texts can echo the login.
"""
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from .config import settings

log = logging.getLogger("ims.mail")


def allowed(to: str) -> bool:
    """SMTP_ALLOWED_RECIPIENTS, when set, is the only list mail may go to (development and testing)."""
    allow = settings.mail_allowed_recipients
    return not allow or to.strip().lower() in allow


def send(to: str, subject: str, text_body: str, html_body: str | None = None) -> bool:
    """True when the SMTP server accepted the message."""
    if not settings.mail_enabled:
        log.warning("mail not sent: SMTP is not configured")
        return False
    if not allowed(to):
        log.warning("mail not sent: the recipient is not in SMTP_ALLOWED_RECIPIENTS")
        return False
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((settings.smtp_from_name, settings.smtp_from_email.strip()))
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain=settings.smtp_from_email.split("@")[-1].strip() or None)
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    host, port, timeout = settings.smtp_host.strip(), settings.smtp_port, settings.smtp_timeout
    user, password = settings.smtp_username.strip(), settings.smtp_password.get_secret_value()
    context = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=timeout, context=context) as smtp:
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=timeout) as smtp:
                smtp.ehlo()
                smtp.starttls(context=context)
                smtp.ehlo()
                if user:
                    smtp.login(user, password)
                smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        log.error("mail not sent: %s", type(e).__name__)
        return False
    log.info("mail sent: %s", subject)
    return True
