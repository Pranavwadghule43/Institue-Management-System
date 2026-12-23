"""SECURITY INTEGRATION SEAM - owned by the security developer (Dhruvank).

Business routes only use: get_current_user, require(perm), require_admin, CurrentUser.can().
This module is a working implementation on the approved users / user_sessions / login_attempts
tables so the API is usable today; the security developer can replace the internals (hashing,
token lifecycle, lockout policy) without touching business code.
"""
import base64
import hashlib
import hmac
import os
import secrets
import threading
from dataclasses import dataclass, field
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from . import mailer, throttle
from .common import In, Str, audit, audit_values, now
from .config import settings
from .db import SessionLocal, get_db
from .errors import AppError
from .models import AuditLog, LoginAttempt, PasswordResetToken, Permission, User, UserPermission, UserSession
from .timing import timed_operation
from .whatsapp_cloud import enabled as whatsapp_delivery_enabled

# (code, description) grouped as in the React Permissions page.
PERMISSIONS: list[tuple[str, str]] = [
    ("students.view", "View students and enquiries"), ("students.create", "Create enquiries and admissions"),
    ("students.edit", "Edit students"), ("students.delete", "Archive students"),
    ("enquiries.edit", "Edit enquiries"), ("enquiries.delete", "Delete enquiries"),
    ("templates.manage", "Manage WhatsApp message templates"),
    ("courses.manage", "Manage courses"), ("batches.manage", "Manage batches"),
    ("fees.view", "View fees"), ("fees.collect", "Collect fees"), ("payments.delete_or_reverse", "Reverse payments"),
    ("receipts.view_print", "Print receipts"), ("reminders.view", "Fee reminders"),
    ("customers.view", "View customers"), ("customers.manage", "Manage customers"),
    ("service_jobs.view", "View jobs"), ("service_jobs.create", "Create jobs"), ("service_jobs.update", "Update jobs"),
    ("service_jobs.assign", "Assign staff"), ("service_jobs.status", "Change job status"),
    ("service_documents.upload", "Upload documents"), ("service_documents.view_sensitive", "View sensitive documents"),
    ("service_documents.delete", "Delete documents"), ("service_bill.create", "Create service bills"),
    ("expenses.view", "View expenses"), ("expenses.create", "Add expenses"), ("expenses.edit_delete", "Edit / delete expenses"),
    ("reports.view", "View reports"), ("audit.view", "View audit log"),
    ("service_master.manage", "Service master"), ("service_bill.rate_override", "Override bill rate"),
    ("service_bill.edit_after_payment", "Edit paid bills"), ("service_bill.cancel", "Cancel bills"),
    ("staff.manage", "Manage staff"), ("permissions.manage", "Manage permissions"),
    ("backup.create", "Create backup"), ("backup.restore", "Restore backup"), ("settings.manage", "Settings"),
]
# Admin-only per the UI catalog, plus payment reversal (Admin-only per the DB handoff, section 4).
ADMIN_ONLY = frozenset({
    "service_master.manage", "service_bill.rate_override", "service_bill.edit_after_payment", "service_bill.cancel",
    "staff.manage", "permissions.manage", "backup.create", "backup.restore", "settings.manage", "payments.delete_or_reverse",
    "enquiries.delete",  # Module 01: soft delete of enquiries is an Admin-only correction
    "templates.manage",  # Module 02: promotional texts and pictures are Admin-controlled
})
ALL_CODES = frozenset(c for c, _ in PERMISSIONS)


@dataclass(frozen=True)
class CurrentUser:
    id: int
    username: str
    full_name: str
    role: str  # ADMIN | STAFF
    designation: str | None = None
    permissions: frozenset[str] = field(default_factory=frozenset)
    session_id: int | None = None
    must_change_password: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "ADMIN"

    def can(self, perm: str) -> bool:
        return self.is_admin or (perm not in ADMIN_ONLY and perm in self.permissions)


def role_label(role: str) -> str:
    return "Admin" if role == "ADMIN" else "Staff"


# SEC-12: scrypt at the OWASP cost (N=2^17 -> 128 MiB per hash). Only a few hashes run at once, so a flood of
# sign-in requests queues instead of exhausting the server's memory. Older hashes (N=2^14) still verify and are
# upgraded the next time that user signs in.
_hash_slots = threading.BoundedSemaphore(max(1, settings.password_hash_parallel))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _hash_slots:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=128 * r * n * p + 1024 * 1024 * 4)


def hash_password(password: str) -> str:
    salt, n = os.urandom(16), settings.password_hash_n
    dk = _scrypt(password, salt, n, 8, 1)
    return f"scrypt${n}$8$1$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str | None) -> bool:
    try:
        algo, n, r, p, salt, dk = (stored or "").split("$")
        if algo != "scrypt" or int(n) > 2**20 or int(r) > 16 or int(p) > 4:
            return False
        got = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except ValueError:
        return False


def needs_rehash(stored: str | None) -> bool:
    try:
        return int((stored or "").split("$")[1]) < settings.password_hash_n
    except (IndexError, ValueError):
        return False


# Verified against when the username doesn't exist, so unknown and real usernames take the same time (QA-17).
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))

# Password policy (QA-16): length + variety + not common + not the username. No forced expiry or symbol rules.
MIN_PASSWORD_LENGTH = 10
COMMON_PASSWORDS = frozenset({
    "password", "password1", "password12", "password123", "password@123", "passw0rd", "p@ssw0rd", "p@ssword123", "123456789",
    "1234567890", "12345678910", "0123456789", "9876543210", "qwertyuiop", "qwerty123", "qwerty1234", "1q2w3e4r5t", "1qaz2wsx3edc",
    "asdfghjkl", "zxcvbnm123", "iloveyou12", "welcome123", "welcome@123", "admin12345", "admin@123", "admin@1234", "administrator",
    "letmein123", "changeme123", "india@123", "india12345", "updaate123", "updaate@123", "update@123", "computer123", "abc1234567",
})


def password_problem(password: str, username: str | None = None) -> str | None:
    """Why a new password is too weak, or None when it is acceptable."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Use at least {MIN_PASSWORD_LENGTH} characters."
    if len(set(password)) < 4:
        return "Use a mix of different characters."
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS:
        return "This password is too common. Choose another."
    if username and len(username) >= 3 and username.lower() in lowered:
        return "Don't include your username in the password."
    return None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_bearer = HTTPBearer(auto_error=False)


# While an account must first change its temporary password (SEC-05), only these endpoints answer; everything else
# returns 403 PASSWORD_CHANGE_REQUIRED so the app can show the Change password screen.
RESTRICTED_ALLOWED = ("/auth/me", "/auth/logout", "/auth/change-password")


def get_current_user(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
                     db: Session = Depends(get_db)) -> CurrentUser:
    if cred is None:
        raise AppError(401, "UNAUTHENTICATED", "Sign in to continue.")
    # Session, user and permission codes in ONE round trip (performance): one row per permission, or a single row
    # with code NULL when the user has none. Same conditions and same result as the former two separate queries.
    rows = db.execute(
        select(UserSession, User, Permission.code).join(User, User.id == UserSession.user_id)
        .outerjoin(UserPermission, UserPermission.user_id == User.id).outerjoin(Permission, Permission.id == UserPermission.permission_id)
        .where(UserSession.token_hash == token_hash(cred.credentials), UserSession.revoked_at.is_(None),
               UserSession.expires_at > now(), User.is_active.is_(True), User.deleted_at.is_(None))
    ).all()
    if not rows:
        raise AppError(401, "SESSION_INVALID", "Your session has expired. Please sign in again.")
    s, u, _ = rows[0]
    perms = frozenset(code for *_, code in rows if code is not None)
    t = now()
    if s.last_activity_at and t - s.last_activity_at > timedelta(minutes=settings.session_idle_minutes):
        s.revoked_at = t
        db.commit()
        raise AppError(401, "SESSION_EXPIRED", "You were signed out after a period of inactivity.")
    if s.last_activity_at is None or t - s.last_activity_at > timedelta(seconds=60):  # at most one write per minute per session
        s.last_activity_at = t
        db.commit()
    if u.must_change_password and request.url.path.removeprefix(settings.api_v1_prefix) not in RESTRICTED_ALLOWED:
        raise AppError(403, "PASSWORD_CHANGE_REQUIRED", "Change your temporary password to continue.")
    return CurrentUser(u.id, u.username, u.full_name, u.role, u.designation, perms, s.id, bool(u.must_change_password))


def require(perm: str):
    def dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not user.can(perm):
            raise AppError(403, "FORBIDDEN", "You do not have permission for this action.")
        return user
    return dep


def require_any(*perms: str):
    def dep(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if not any(user.can(p) for p in perms):
            raise AppError(403, "FORBIDDEN", "You do not have permission for this action.")
        return user
    return dep


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_admin:
        raise AppError(403, "ADMIN_ONLY", "Only the Admin can perform this action.")
    return user


def revoke_sessions(db: Session, user_id: int) -> None:
    for s in db.scalars(select(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))):
        s.revoked_at = now()


def revoke_reset_links(db: Session, user_id: int) -> None:
    """Unused emailed reset links of the account stop working (new link, password changed or reset by the Admin)."""
    db.execute(update(PasswordResetToken).where(PasswordResetToken.user_id == user_id, PasswordResetToken.used_at.is_(None),
                                                PasswordResetToken.revoked_at.is_(None)).values(revoked_at=now()))


def me_payload(u: CurrentUser) -> dict:
    out = {"id": u.id, "username": u.username, "full_name": u.full_name, "role": role_label(u.role),
           "designation": u.designation, "permissions": sorted(ALL_CODES if u.is_admin else u.permissions - ADMIN_ONLY),
           "whatsapp_document_delivery": whatsapp_delivery_enabled(), "must_change_password": u.must_change_password}
    return out


# ----------------------------------------------------------------- auth routes

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginIn(In):
    username: Str(100)
    password: Str(200)


class PasswordIn(In):
    current_password: Str(200)
    new_password: Str(128, 8)


IP_FAILURE_LIMIT = 20  # failed sign-ins per IP per lock window, across all usernames


def wait_seconds(failures: int) -> int:
    """SEC-03: no hard lock. From the 5th wrong password on, each new try must wait longer:
    30 s, 1 min, 2 min, 4 min, 8 min, then 15 min at most (LOGIN_WAIT_SECONDS / LOGIN_LOCK_MINUTES)."""
    extra = max(0, failures - settings.login_max_attempts)
    return min(settings.login_wait_seconds * 2 ** min(extra, 20), settings.login_lock_minutes * 60)


def _wait_message(seconds: int) -> str:
    when = f"{seconds} seconds" if seconds < 90 else f"{round(seconds / 60)} minutes"
    return f"Too many wrong attempts. Try again in {when}."


def _address_blocked(db: Session, ip: str | None, username: str, since) -> bool:
    """SEC-03: after 20 failures from one address, only the names that already failed from it are stopped, so wrong
    tries on other names can't keep the Admin (or anyone else on the same network) out."""
    if not ip:
        return False
    failures = select(func.count()).where(LoginAttempt.ip_address == ip, LoginAttempt.succeeded.is_(False), LoginAttempt.attempted_at > since)
    if (db.scalar(failures) or 0) < IP_FAILURE_LIMIT:
        return False
    # A successful sign-in or emailed password reset proves the owner: only failures after it count against the name.
    last_ok = db.scalar(select(func.max(LoginAttempt.attempted_at)).where(
        LoginAttempt.ip_address == ip, LoginAttempt.username == username[:100], LoginAttempt.succeeded.is_(True)))
    after = max(since, last_ok) if last_ok else since
    return bool(db.scalar(failures.where(LoginAttempt.username == username[:100], LoginAttempt.attempted_at > after)))


@router.post("/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    username = body.username.lower()
    ip = request.client.host if request.client else None
    # Counted before the row lock and the password hash, whatever the name: unknown names cost a hash too.
    throttle.enforce(db, "login_ip", throttle.client_network(ip))
    # Row lock (QA-04): parallel sign-ins for one account run one at a time, so every wrong password is counted
    # and the wait can't be bypassed by sending guesses simultaneously. Released at commit/rollback.
    u = db.scalars(select(User).where(User.username == username, User.deleted_at.is_(None)).with_for_update()).first()
    t = now()

    def fail(status=401, code="INVALID_CREDENTIALS", msg="Incorrect username or password.", headers=None):
        db.add(LoginAttempt(username=username[:100], succeeded=False, ip_address=ip))
        db.commit()
        raise AppError(status, code, msg, headers=headers)

    if _address_blocked(db, ip, username, t - timedelta(minutes=settings.login_lock_minutes)):
        raise AppError(429, "TOO_MANY_ATTEMPTS", "Too many failed sign-ins from this device. Try again later.",
                       headers={"Retry-After": str(settings.login_lock_minutes * 60)})
    active = u is not None and u.is_active
    if active and u.locked_until and u.locked_until > t:
        # During the wait nothing is checked, so the wait can't be used to test passwords.
        seconds = max(1, int((u.locked_until - t).total_seconds()))
        fail(429, "LOGIN_LOCKED", _wait_message(seconds), headers={"Retry-After": str(seconds)})
    with timed_operation("password_verify"):
        valid = verify_password(body.password, u.password_hash if active else DUMMY_HASH)
    if not active:
        fail()
    if not valid:
        u.failed_attempts += 1
        if u.failed_attempts >= settings.login_max_attempts:
            seconds = wait_seconds(u.failed_attempts)
            u.locked_until = t + timedelta(seconds=seconds)
            audit(db, u.id, "LOGIN_LOCKED", "Auth", u.username, f"{u.failed_attempts} failed attempts, next try in {seconds} s")
        fail()
    if needs_rehash(u.password_hash):
        u.password_hash = hash_password(body.password)  # SEC-12: upgrade older, cheaper hashes on sign-in
    token = secrets.token_urlsafe(32)
    signed_in_at = t
    expires = signed_in_at + timedelta(hours=settings.session_hours)
    # The user row remains locked from the initial lookup. Group disjoint writes and
    # the permission lookup in one round trip. A failure rolls back the whole login.
    db.flush()
    updates = update(User.__table__).where(User.id == u.id).values(failed_attempts=0, locked_until=None, last_login_at=signed_in_at)
    session = insert(UserSession.__table__).values(user_id=u.id, token_hash=token_hash(token), expires_at=expires, last_activity_at=signed_in_at)
    attempt = insert(LoginAttempt.__table__).values(username=username, succeeded=True, ip_address=ip)
    entry = insert(AuditLog.__table__).values(**audit_values(u.id, "LOGIN_SUCCESS", "Auth", u.username, "Signed in"))
    permissions = select(Permission.code).join(UserPermission).where(UserPermission.user_id == u.id).add_cte(
        updates.cte("user_login"), session.cte("new_session"), attempt.cte("successful_attempt"), entry.cte("audit_login"))
    cu = CurrentUser(u.id, u.username, u.full_name, u.role, u.designation, frozenset(db.scalars(permissions)), None,
                     bool(u.must_change_password))
    db.commit()
    return {"token": token, "token_type": "bearer", "expires_at": expires, "user": me_payload(cu)}


# ----------------------------------------------------------------- forgotten password: emailed reset link

# 21 Dec 2026: replaces the one-time recovery key. Anyone (Admin or Staff) asks for a link with their username or the email
# registered on their account; the link goes only to that registered address, so a request can never reset somebody
# else's password. The token is 256 bits, stored only as SHA-256, works once and expires after
# PASSWORD_RESET_TOKEN_MINUTES. The answer to a request is the same whether or not the account exists, and the email is
# sent after the answer (so the timing reveals nothing either). Setting the password ends every session of the account.
# Without an email address on the account: the Admin resets a Staff password (Staff page); the server console any account.
RESET_SENT = {"message": "If an account matches and has an email address, we've sent a link to reset the password. "
                         "Check your inbox and spam folder. The link works once and expires soon."}
RESET_LINK_INVALID = "This reset link is invalid, already used or expired. Ask for a new one."


class ResetRequestIn(In):
    identifier: Str(255)  # username or registered email


class ResetTokenIn(In):
    token: Str(200)


class ResetConfirmIn(In):
    token: Str(200)
    new_password: Str(128, 8)
    confirm_password: Str(128, 8)


def _client(request: Request) -> tuple[str | None, str | None]:
    ip = request.client.host if request.client else None
    return ip, (request.headers.get("user-agent") or "")[:300] or None


def reset_link(token: str) -> str:
    base = (settings.password_reset_base_url.strip() or (settings.origins[0] if settings.origins else "")).split("#", 1)[0]
    return f"{base.rstrip('/')}/#/reset-password?token={token}"


def _reset_mail(name: str, link: str, minutes: int) -> tuple[str, str, str]:
    from html import escape
    subject = "Reset your IMS password"
    text = (f"Hello {name},\n\nSomeone (hopefully you) asked to reset the password of your IMS account.\n\n"
            f"Open this link to choose a new password. It works once and expires in {minutes} minutes:\n{link}\n\n"
            "If you did not ask for this, ignore this email: your password stays the same.\n")
    html = (f"<p>Hello {escape(name)},</p><p>Someone (hopefully you) asked to reset the password of your IMS account.</p>"
            f'<p><a href="{escape(link, quote=True)}">Choose a new password</a></p>'
            f"<p>The link works once and expires in {minutes} minutes. If you did not ask for this, ignore this email: your "
            "password stays the same.</p>")
    return subject, text, html


def _send_reset_mail(user_id: int, to: str, name: str, link: str, minutes: int) -> None:
    """Runs after the answer was sent. A failure is audited (without the link) so the Admin can see it."""
    subject, text, html = _reset_mail(name, link, minutes)
    if mailer.send(to, subject, text, html):
        return
    with SessionLocal() as db:
        audit(db, None, "PASSWORD_RESET_EMAIL_FAILED", "Auth", str(user_id), "The password reset email could not be sent")
        db.commit()


@router.post("/password-reset/request", status_code=202)
def request_password_reset(body: ResetRequestIn, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    ident = " ".join(body.identifier.split()).lower()
    ip, agent = _client(request)
    throttle.enforce(db, "reset_request_ip", throttle.client_network(ip))
    throttle.enforce(db, "reset_request_account", ident)
    # Usernames have no "@", so a typed address can only match an email and a name only a username.
    match = func.lower(User.email) == ident if "@" in ident else User.username == ident
    u = db.scalars(select(User).where(match, User.deleted_at.is_(None), User.is_active.is_(True)).with_for_update()).first()
    if u is None:
        return RESET_SENT
    if not u.email:
        audit(db, None, "PASSWORD_RESET_NO_EMAIL", "Auth", u.username, "Password reset asked for an account without an email address")
        db.commit()
        return RESET_SENT
    token, t = secrets.token_urlsafe(32), now()
    minutes = settings.password_reset_token_minutes
    revoke_reset_links(db, u.id)  # only the newest link works
    db.add(PasswordResetToken(user_id=u.id, token_hash=token_hash(token), created_at=t, expires_at=t + timedelta(minutes=minutes),
                              request_ip=ip, user_agent=agent))
    audit(db, None, "PASSWORD_RESET_REQUESTED", "Auth", u.username, f"Password reset link emailed (valid {minutes} minutes)")
    db.commit()
    background.add_task(_send_reset_mail, u.id, u.email, u.full_name, reset_link(token), minutes)
    return RESET_SENT


def _usable_link(db: Session, token: str, lock: bool = False):
    stmt = (select(PasswordResetToken, User).join(User, User.id == PasswordResetToken.user_id)
            .where(PasswordResetToken.token_hash == token_hash(token), PasswordResetToken.used_at.is_(None),
                   PasswordResetToken.revoked_at.is_(None), PasswordResetToken.expires_at > now(),
                   User.deleted_at.is_(None), User.is_active.is_(True)))
    return db.execute(stmt.with_for_update() if lock else stmt).first()


@router.post("/password-reset/check")
def check_password_reset(body: ResetTokenIn, request: Request, db: Session = Depends(get_db)):
    """Lets the page say at once that a link is no longer valid. Reveals nothing about the account."""
    throttle.enforce(db, "reset_token_ip", throttle.client_network(_client(request)[0]))
    if _usable_link(db, body.token) is None:
        raise AppError(400, "RESET_LINK_INVALID", RESET_LINK_INVALID)
    return {"valid": True}


@router.post("/password-reset/confirm", status_code=204)
def confirm_password_reset(body: ResetConfirmIn, request: Request, db: Session = Depends(get_db)):
    """Sets the password of the account the link was made for, only that one: no session, name or id is taken from the
    request. The link is single use: under the row lock it must still be unused, so of two parallel tries only one wins."""
    ip, _ = _client(request)
    throttle.enforce(db, "reset_token_ip", throttle.client_network(ip))
    if body.new_password != body.confirm_password:
        raise AppError(400, "PASSWORD_MISMATCH", "The two passwords don't match.", {"confirm_password": "The two passwords don't match."})
    found = _usable_link(db, body.token)
    if found is None:
        raise AppError(400, "RESET_LINK_INVALID", RESET_LINK_INVALID)
    link, u = found
    if problem := password_problem(body.new_password, u.username):
        raise AppError(400, "PASSWORD_TOO_WEAK", problem, {"new_password": problem})  # the link still works
    link_id, user_id = link.id, u.id
    db.rollback()  # no row lock is held while hashing
    new_hash = hash_password(body.new_password)
    found = _usable_link(db, body.token, lock=True)
    if found is None or found[0].id != link_id or found[1].id != user_id:
        db.rollback()
        raise AppError(400, "RESET_LINK_INVALID", RESET_LINK_INVALID)
    link, u = found
    link.used_at = now()
    revoke_reset_links(db, u.id)
    u.password_hash, u.must_change_password, u.failed_attempts, u.locked_until = new_hash, False, 0, None
    revoke_sessions(db, u.id)
    db.add(LoginAttempt(username=u.username, succeeded=True, ip_address=ip))
    audit(db, u.id, "PASSWORD_RESET_COMPLETED", "Auth", u.username, "Password reset with an emailed link; all sessions signed out")
    db.commit()


def reset_password_console(db: Session, username: str, password: str) -> User:
    """Last resort on the server: python -m app.cli reset-password USERNAME (password prompted, never echoed)."""
    u = db.scalars(select(User).where(User.username == username.lower(), User.deleted_at.is_(None))).first()
    if u is None:
        raise SystemExit(f"No account named {username}.")
    if problem := password_problem(password, u.username):
        raise SystemExit(problem)
    u.password_hash, u.failed_attempts, u.locked_until, u.must_change_password = hash_password(password), 0, None, False
    revoke_sessions(db, u.id)
    revoke_reset_links(db, u.id)
    audit(db, u.id, "PASSWORD_RESET_CONSOLE", "Auth", u.username, "Password reset from the server console; all sessions signed out")
    db.commit()
    return u


@router.post("/logout", status_code=204)
def logout(cred: HTTPAuthorizationCredentials | None = Depends(_bearer), db: Session = Depends(get_db)):
    """Module 09: idempotent. Ends the session of the token sent, if it is still open; a second sign-out, an expired or an
    unknown token answers the same 204 (nothing to end, nothing revealed). Works also before a temporary password is
    changed and after an idle timeout."""
    if cred is None:
        return
    s = db.scalars(select(UserSession).where(UserSession.token_hash == token_hash(cred.credentials), UserSession.revoked_at.is_(None))
                   .with_for_update()).first()
    if s is None:
        return
    s.revoked_at = now()
    u = db.get(User, s.user_id)
    audit(db, s.user_id, "LOGOUT", "Auth", u.username if u else str(s.user_id), "Signed out")
    db.commit()


@router.get("/me")
def me(user: CurrentUser = Depends(get_current_user)):
    return me_payload(user)


@router.post("/change-password", status_code=204)
def change_password(body: PasswordIn, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    throttle.enforce(db, "confirm_password_user", user.id)
    u = db.get(User, user.id)
    if not verify_password(body.current_password, u.password_hash):
        raise AppError(400, "INVALID_CURRENT_PASSWORD", "Current password is incorrect.", {"current_password": "Current password is incorrect."})
    if body.new_password == body.current_password:
        raise AppError(400, "PASSWORD_UNCHANGED", "Choose a different password.", {"new_password": "Choose a different password."})
    if problem := password_problem(body.new_password, u.username):
        raise AppError(400, "PASSWORD_TOO_WEAK", problem, {"new_password": problem})
    u.password_hash = hash_password(body.new_password)
    u.must_change_password = False
    revoke_reset_links(db, u.id)
    for s in db.scalars(select(UserSession).where(UserSession.user_id == u.id, UserSession.revoked_at.is_(None), UserSession.id != user.session_id)):
        s.revoked_at = now()  # other devices are signed out; this one stays
    throttle.clear(db, "confirm_password_user", user.id)
    audit(db, u.id, "PASSWORD_CHANGED", "Auth", u.username, "Password changed")
    db.commit()
