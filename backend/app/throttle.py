"""Durable request limits for the public sign-in endpoints (Gate 2).

Counts live in PostgreSQL (public.security_rate_limits), so every uvicorn worker, restart and host shares one limit. Each
call is counted and committed BEFORE any password hash is computed; a refused call costs one or two small statements.

  * fixed window, database clock, atomic upsert: parallel requests can't slip past the limit;
  * a refused call never extends the window;
  * keys (addresses, usernames) are stored only as SHA-256 digests;
  * the counters are separate from users.failed_attempts / login_attempts, so using up a password-reset limit can't
    make the account's owner wait at the normal sign-in.

If the table is missing or the database is down the request fails (fail closed): apply
backend/sql/2026-11-25_security_rate_limits.sql before starting this version.
"""
import hashlib
import ipaddress
import secrets
from datetime import timedelta
from typing import NamedTuple

from sqlalchemy import Interval, case, delete, func, literal
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .errors import AppError
from .models import SecurityRateLimit

KEEP = timedelta(days=1)


class Limit(NamedTuple):
    calls: int
    seconds: int


# Password reset by email (21 Dec 2026, replaced the recovery key). Requests are limited per address and per name or
# email typed, so nobody can flood an inbox; the worst an outsider can do is delay the owner's next email by 15 minutes.
# Reset tokens are 256 bits, so guessing them is not the threat; checking them is still limited per address.
LIMITS = {
    "reset_request_ip": Limit(10, 900),
    "reset_request_account": Limit(3, 900),
    "reset_token_ip": Limit(20, 900),
    "login_ip": Limit(60, 60),  # hashing cost only; the wait after wrong passwords is in security.py
    "confirm_password_user": Limit(10, 900),  # signed-in "confirm your password" checks (change password)
}


def client_network(ip: str | None) -> str:
    """Rate-limit identity of an address: IPv4 as is, IPv6 as its /64 (one customer holds a whole /64)."""
    try:
        addr = ipaddress.ip_address(ip or "")
    except ValueError:
        return ip or "unknown"
    if addr.version == 6:
        if addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network((addr.packed[:8] + bytes(8), 64)))
    return str(addr)


def _digest(*parts: object) -> str:
    return hashlib.sha256("\x00".join(str(p) for p in parts).encode()).hexdigest()


def hit(db: Session, bucket: str, *key: object) -> int:
    """Counts one call and commits. 0 = go ahead, otherwise seconds to wait."""
    limit, row = LIMITS[bucket], SecurityRateLimit
    t, window = func.clock_timestamp(), literal(timedelta(seconds=limit.seconds), Interval)
    over = row.window_start <= t - window
    stmt = insert(row).values(bucket=bucket, key_hash=_digest(bucket, *key), window_start=t, hits=1)
    stmt = stmt.on_conflict_do_update(index_elements=[row.bucket, row.key_hash], set_={
        "hits": case((over, 1), else_=func.least(row.hits + 1, limit.calls + 1)),
        "window_start": case((over, t), else_=row.window_start),
    }).returning(row.hits, func.ceil(func.extract("epoch", row.window_start + window - t)))
    hits, left = db.execute(stmt).one()
    if secrets.randbelow(200) == 0:  # housekeeping, now and then
        db.execute(delete(row).where(row.window_start < func.clock_timestamp() - literal(KEEP, Interval)))
    db.commit()
    return 0 if hits <= limit.calls else min(limit.seconds, max(1, int(left)))


def enforce(db: Session, bucket: str, *key: object) -> None:
    if wait := hit(db, bucket, *key):
        when = f"{wait} seconds" if wait < 90 else f"{-(-wait // 60)} minutes"
        raise AppError(429, "RATE_LIMITED", f"Too many attempts. Try again in {when}.", headers={"Retry-After": str(wait)})


def clear(db: Session, bucket: str, *key: object) -> None:
    """Part of the caller's transaction: a proven owner starts again from zero."""
    db.execute(delete(SecurityRateLimit).where(SecurityRateLimit.bucket == bucket, SecurityRateLimit.key_hash == _digest(bucket, *key)))
