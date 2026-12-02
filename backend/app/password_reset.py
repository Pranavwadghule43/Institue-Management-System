"""Forgotten Admin password: reset link by email (2 Dec 2026). Replaces the one-time recovery keys.

Flow: the Admin types the registered email on the sign-in page -> POST /auth/forgot-password always answers the same
(202), whether or not the address belongs to the Admin, so nobody can test addresses. If it is the Admin's registered
email, a single-use link valid for PASSWORD_RESET_MINUTES (15) is emailed to THAT stored address (Gmail SMTP). The link
opens /#/reset-password; the token sits after '#', so browsers never send it to any server or log. The new password is
set with POST /auth/reset-password, which signs out every session.

Tokens: 256 random bits (secrets.token_urlsafe(32)); only their SHA-256 is stored. A new request, a used link or an
expired one leaves no usable token. Staff accounts can't reset by email: the Admin resets them (Staff Management).

Limits: 5 requests per address per 15 minutes (429 for any email, so it reveals nothing); at most 3 emails per hour per
account (extra requests still get the same 202 but send nothing); reset-link submissions 20 per address per 15 minutes.
"""
import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta
from html import escape

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from . import mailer
from .common import In, Str, audit, now
from .config import settings
from .db import get_db
from .errors import AppError
from .models import LoginAttempt, PasswordResetRequest, User
from .security import (CurrentUser, get_current_user, hash_password, password_problem, require_admin, revoke_sessions,
                       verify_password)

router = APIRouter(prefix="/auth", tags=["auth"])

REQUESTS_PER_ADDRESS = 5        # forgot-password requests per IP per window
ADDRESS_WINDOW_MINUTES = 15
EMAILS_PER_ACCOUNT_PER_HOUR = 3
RESET_TRIES_PER_ADDRESS = 20    # reset-link submissions per IP per window (tokens can't be guessed; this stops floods)
KEEP_DAYS = 30
GENERIC = ("If that email is registered to the IMS Admin, a password reset link has been sent to it. "
           "The link works once and expires in {m} minutes.")
INVALID_LINK = "This reset link is invalid, has already been used or has expired. Request a new one from the sign-in page."
EMAIL_PATTERN = r"[^@\s]+@[^@\s]+\.[^@\s]+"


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def normalise_email(value: str) -> str:
    return value.strip().lower()


class EmailIn(In):
    email: Str(255, 3)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        import re
        v = normalise_email(v)
        if not re.fullmatch(EMAIL_PATTERN, v):
            raise ValueError("Enter a valid email address")
        return v


# --------------------------------------------------------------------------- reset-link submissions: in-memory limit
_tries: dict[str, deque] = defaultdict(deque)
_tries_lock = threading.Lock()


def _too_many_tries(ip: str | None) -> int:
    t, window = time.monotonic(), ADDRESS_WINDOW_MINUTES * 60
    with _tries_lock:
        q = _tries[ip or "?"]
        while q and q[0] <= t - window:
            q.popleft()
        if len(q) >= RESET_TRIES_PER_ADDRESS:
            return max(1, int(q[0] + window - t) + 1)
        q.append(t)
        return 0


def reset_limits() -> None:  # tests
    with _tries_lock:
        _tries.clear()


# --------------------------------------------------------------------------- emails


def _reset_email(user: User, link: str) -> tuple[str, str, str]:
    m = settings.password_reset_minutes
    subject = "Reset your IMS password"
    text = (f"Hello {user.full_name},\n\n"
            f"Someone (hopefully you) asked to reset the password of the IMS Admin account \"{user.username}\".\n\n"
            f"Open this link to choose a new password. It works once and expires in {m} minutes:\n{link}\n\n"
            "If you didn't ask for this, ignore this email: your password stays the same.\n\n"
            "Updaate Computers IMS")
    html = (f"<p>Hello {escape(user.full_name)},</p>"
            f"<p>Someone (hopefully you) asked to reset the password of the IMS Admin account "
            f"<b>{escape(user.username)}</b>.</p>"
            f"<p><a href=\"{escape(link)}\" style=\"display:inline-block;padding:10px 18px;background:#1d4ed8;color:#fff;"
            f"text-decoration:none;border-radius:6px\">Choose a new password</a></p>"
            f"<p>The link works once and expires in {m} minutes. If the button doesn't work, copy this address into "
            f"your browser:<br><span style=\"word-break:break-all\">{escape(link)}</span></p>"
            "<p>If you didn't ask for this, ignore this email: your password stays the same.</p>"
            "<p>Updaate Computers IMS</p>")
    return subject, text, html


def _changed_email(user: User) -> tuple[str, str]:
    when = now().astimezone(settings.tz).strftime("%d %b %Y, %I:%M %p")
    return ("Your IMS password was changed",
            f"Hello {user.full_name},\n\nThe password of the IMS Admin account \"{user.username}\" was changed with a "
            f"reset link on {when}. Every device was signed out.\n\nIf this wasn't you, contact your IMS developer "
            "straight away.\n\nUpdaate Computers IMS")


# --------------------------------------------------------------------------- routes


@router.post("/forgot-password", status_code=202)
def forgot_password(body: EmailIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    ip, t = client_ip(request), now()
    db.execute(delete(PasswordResetRequest).where(PasswordResetRequest.requested_at < t - timedelta(days=KEEP_DAYS)))
    recent = db.scalar(select(func.count()).where(
        PasswordResetRequest.ip_address == ip, PasswordResetRequest.requested_at > t - timedelta(minutes=ADDRESS_WINDOW_MINUTES)))
    if ip and (recent or 0) >= REQUESTS_PER_ADDRESS:
        db.commit()
        wait = ADDRESS_WINDOW_MINUTES * 60
        raise AppError(429, "TOO_MANY_RESET_REQUESTS", "Too many reset requests from this device. Try again later.",
                       headers={"Retry-After": str(wait)})

    admin = db.scalars(select(User).where(func.lower(User.email) == body.email, User.role == "ADMIN",
                                          User.is_active.is_(True), User.deleted_at.is_(None)).with_for_update()).first()
    row = PasswordResetRequest(ip_address=ip)
    if admin is not None:
        sent_last_hour = db.scalar(select(func.count()).where(
            PasswordResetRequest.user_id == admin.id, PasswordResetRequest.token_hash.is_not(None),
            PasswordResetRequest.requested_at > t - timedelta(hours=1))) or 0
        if sent_last_hour < EMAILS_PER_ACCOUNT_PER_HOUR:
            token = secrets.token_urlsafe(32)
            # Only the newest link works: earlier unused ones are closed now.
            db.execute(update(PasswordResetRequest).where(
                PasswordResetRequest.user_id == admin.id, PasswordResetRequest.used_at.is_(None),
                PasswordResetRequest.token_hash.is_not(None)).values(used_at=t))
            row.user_id, row.token_hash = admin.id, token_digest(token)
            row.expires_at = t + timedelta(minutes=settings.password_reset_minutes)
            link = f"{settings.public_url}/#/reset-password?token={token}"
            subject, text, html = _reset_email(admin, link)
            # The stored address, never the typed one (they match case-insensitively).
            background.add_task(mailer.send_quietly, admin.email, subject, text, html, "password reset link")
            audit(db, None, "PASSWORD_RESET_REQUESTED", "Auth", admin.username,
                  f"Password reset link emailed to {mailer.mask(admin.email)} (valid {settings.password_reset_minutes} minutes)")
        else:
            audit(db, None, "PASSWORD_RESET_THROTTLED", "Auth", admin.username,
                  f"Reset request ignored: {EMAILS_PER_ACCOUNT_PER_HOUR} links already sent in the last hour")
    db.add(row)
    db.commit()
    return {"message": GENERIC.format(m=settings.password_reset_minutes)}


class TokenIn(In):
    token: Str(200, 20)


class ResetIn(TokenIn):
    new_password: Str(128, 8)


def _usable(db: Session, token: str, lock: bool = False) -> tuple[PasswordResetRequest, User] | None:
    q = (select(PasswordResetRequest, User).join(User, User.id == PasswordResetRequest.user_id)
         .where(PasswordResetRequest.token_hash == token_digest(token), PasswordResetRequest.used_at.is_(None),
                PasswordResetRequest.expires_at > now(), User.role == "ADMIN", User.is_active.is_(True),
                User.deleted_at.is_(None)))
    if lock:
        q = q.with_for_update()
    return db.execute(q).first()


@router.post("/reset-password/check")
def check_reset_link(body: TokenIn, request: Request, db: Session = Depends(get_db)):
    """Lets the reset page say 'expired' before the Admin types a new password. Changes nothing."""
    if wait := _too_many_tries(client_ip(request)):
        raise AppError(429, "TOO_MANY_ATTEMPTS", "Too many attempts. Try again later.", headers={"Retry-After": str(wait)})
    found = _usable(db, body.token)
    if not found:
        raise AppError(400, "RESET_LINK_INVALID", INVALID_LINK)
    req, user = found
    return {"valid": True, "username": user.username, "expires_at": req.expires_at}


@router.post("/reset-password", status_code=204)
def reset_password(body: ResetIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    ip = client_ip(request)
    if wait := _too_many_tries(ip):
        raise AppError(429, "TOO_MANY_ATTEMPTS", "Too many attempts. Try again later.", headers={"Retry-After": str(wait)})
    found = _usable(db, body.token, lock=True)
    if not found:
        raise AppError(400, "RESET_LINK_INVALID", INVALID_LINK)
    req, u = found
    if problem := password_problem(body.new_password, u.username):
        db.rollback()
        raise AppError(400, "PASSWORD_TOO_WEAK", problem, {"new_password": problem})
    t = now()
    u.password_hash = hash_password(body.new_password)
    u.must_change_password, u.failed_attempts, u.locked_until = False, 0, None
    req.used_at = t
    db.execute(update(PasswordResetRequest).where(PasswordResetRequest.user_id == u.id, PasswordResetRequest.used_at.is_(None))
               .values(used_at=t))  # any other open link stops working too
    revoke_sessions(db, u.id)
    db.add(LoginAttempt(username=u.username[:100], succeeded=True, ip_address=ip))  # proves the owner (lifts address limits)
    audit(db, u.id, "PASSWORD_RESET_BY_EMAIL", "Auth", u.username, "Password reset with an emailed link; all sessions signed out")
    db.commit()
    subject, text = _changed_email(u)
    background.add_task(mailer.send_quietly, u.email, subject, text, None, "password changed notice")


# --------------------------------------------------------------------------- the Admin's registered email


class RecoveryEmailIn(EmailIn):
    current_password: Str(200)


def _admin_row(db: Session, user: CurrentUser) -> User:
    return db.scalars(select(User).where(User.id == user.id).with_for_update()).one()


@router.get("/recovery-email")
def recovery_email(user: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.get(User, user.id)
    return {"email": u.email, "email_configured": mailer.configured(), "link_minutes": settings.password_reset_minutes}


@router.put("/recovery-email")
def set_recovery_email(body: RecoveryEmailIn, background: BackgroundTasks, user: CurrentUser = Depends(require_admin),
                       db: Session = Depends(get_db)):
    """Only the Admin, only after confirming the current password (a stolen session alone can't redirect reset links).
    Both the old and the new address are told about the change."""
    u = _admin_row(db, user)
    if not verify_password(body.current_password, u.password_hash):
        raise AppError(400, "INVALID_CURRENT_PASSWORD", "Current password is incorrect.", {"current_password": "Current password is incorrect."})
    old = u.email
    if old and old.lower() == body.email:
        return {"email": u.email}
    taken = db.scalar(select(func.count()).where(func.lower(User.email) == body.email, User.id != u.id, User.deleted_at.is_(None)))
    if taken:
        raise AppError(409, "EMAIL_IN_USE", "This email is already used by another account.", {"email": "Already used by another account."})
    u.email = body.email
    # Links sent to the old address stop working.
    db.execute(update(PasswordResetRequest).where(PasswordResetRequest.user_id == u.id, PasswordResetRequest.used_at.is_(None))
               .values(used_at=now()))
    audit(db, u.id, "RECOVERY_EMAIL_CHANGED", "Auth", u.username,
          f"Recovery email changed from {mailer.mask(old)} to {mailer.mask(u.email)}")
    db.commit()
    note = (f"Hello {u.full_name},\n\nThis address ({u.email}) is now the recovery email of the IMS Admin account "
            f"\"{u.username}\". Password reset links will be sent here.\n\nUpdaate Computers IMS")
    background.add_task(mailer.send_quietly, u.email, "IMS recovery email set", note, None, "recovery email notice")
    if old:
        background.add_task(mailer.send_quietly, old, "IMS recovery email changed",
                            f"Hello {u.full_name},\n\nThe recovery email of the IMS Admin account \"{u.username}\" was "
                            f"changed to {mailer.mask(u.email)}. If this wasn't you, contact your IMS developer straight "
                            "away.\n\nUpdaate Computers IMS", None, "recovery email changed notice")
    return {"email": u.email}


@router.post("/recovery-email/test")
def test_recovery_email(user: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    """Sends a test message now and reports the result, so the Admin knows reset links will arrive."""
    u = _admin_row(db, user)
    if not u.email:
        raise AppError(400, "NO_RECOVERY_EMAIL", "Set a recovery email first.")
    try:
        mailer.send(u.email, "IMS test email", f"Hello {u.full_name},\n\nThis is a test from Updaate Computers IMS. "
                    "Password reset emails will arrive at this address.\n\nUpdaate Computers IMS", kind="test email")
    except mailer.MailError as e:
        db.rollback()
        raise AppError(502, "EMAIL_NOT_SENT", f"The test email was not sent: {e}.")
    audit(db, u.id, "RECOVERY_EMAIL_TESTED", "Auth", u.username, f"Test email sent to {mailer.mask(u.email)}")
    db.commit()
    return {"sent_to": u.email}
