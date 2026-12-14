"""Database target validation (Gate 5A T1/T3). Pure functions: nothing here connects to anything.

The same rule as the project's local guard (_local/tmp/db_target_guard.py): local work may only reach a loopback or
Unix-socket PostgreSQL. A remote database is accepted outside production only when the project owner has authorized it
explicitly for that run with IMS_LIVE_DB_AUTHORIZED=OWNER-APPROVED:<reference>. Messages name hosts only, never a user,
password or complete connection string.
"""
from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from urllib.parse import parse_qs, unquote, urlsplit

AUTH_VAR = "IMS_LIVE_DB_AUTHORIZED"
_AUTH_VALUE = re.compile(r"OWNER-APPROVED:[A-Za-z0-9._/-]{4,}")
LOOPBACK = {"127.0.0.1", "::1", "[::1]", "localhost"}
# Anything mentioning these is remote, whatever the host field says.
REMOTE_MARKERS = ("supabase.co", "supabase.com", "pooler.")


def hosts_of(url: str, environ: Mapping[str, str] | None = None) -> list[str]:
    """Every host a libpq URL (or key=value string) would contact. '' = libpq default (Unix socket / localhost);
    'service:<name>' = a pg_service.conf entry, which may point anywhere. With no host in the URL, libpq falls back to
    PGHOST / PGHOSTADDR / PGSERVICE, so those count too."""
    env = os.environ if environ is None else environ
    t = (url or "").strip()
    hosts: list[str] = []
    if re.match(r"^[a-z][a-z0-9+.-]*://", t, re.I):
        parts = urlsplit(re.sub(r"^[a-z0-9+.-]+://", "postgresql://", t, flags=re.I))
        netloc = parts.netloc.rsplit("@", 1)[-1]
        for h in netloc.split(","):
            h = unquote(h)
            hosts.append(h.split("]")[0] + "]" if h.startswith("[") else h.rsplit(":", 1)[0])
        q = parse_qs(parts.query)
        for key in ("host", "hostaddr"):
            for v in q.get(key, []):
                hosts += v.split(",")
        hosts += ["service:" + v for v in q.get("service", [])]
    else:
        kv = dict(re.findall(r"(\w+)\s*=\s*('(?:[^'\\]|\\.)*'|\S+)", t))
        for key in ("host", "hostaddr"):
            hosts += kv.get(key, "").strip("'").split(",")
        if "service" in kv:
            hosts.append("service:" + kv["service"].strip("'"))
    named = [h for h in hosts if h.strip()]
    if not named:  # libpq would use the environment
        named = [h for k in ("PGHOST", "PGHOSTADDR") for h in env.get(k, "").split(",") if h.strip()]
        if env.get("PGSERVICE"):
            named.append("service:" + env["PGSERVICE"])
    return named or [""]


def host_is_local(host: str) -> bool:
    h = host.strip().lower()
    if h == "" or h.startswith("/") or h in LOOPBACK:
        return True
    try:  # the whole loopback range, e.g. 127.0.0.200 where cPanel's PostgreSQL listens; never leaves this machine
        return ipaddress.ip_address(h.strip("[]")).is_loopback
    except ValueError:
        return False


def remote_hosts(url: str, environ: Mapping[str, str] | None = None) -> list[str]:
    """The non-local hosts of a target ([] = local only)."""
    low = (url or "").lower()
    out = [h for h in hosts_of(url, environ) if h.startswith("service:") or not host_is_local(h)]
    if not out and any(m in low for m in REMOTE_MARKERS):
        out = ["(remote marker in the address)"]
    return sorted(set(out))


def is_local(url: str, environ: Mapping[str, str] | None = None) -> bool:
    return not remote_hosts(url, environ)


def remote_authorized(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return bool(_AUTH_VALUE.fullmatch(env.get(AUTH_VAR, "")))


class RemoteTargetRefused(RuntimeError):
    pass


def require_target(url: str | None, what: str, *, allow_remote: bool = False,
                   environ: Mapping[str, str] | None = None) -> None:
    """Call BEFORE connecting. Local targets pass. A remote target passes only when the caller allows remote use AND the
    owner's authorization variable is set; otherwise RemoteTargetRefused (no connection was attempted)."""
    if not url:
        raise RemoteTargetRefused(f"{what}: no database address given")
    remote = remote_hosts(url, environ)
    if not remote:
        return
    if not allow_remote:
        raise RemoteTargetRefused(f"{what}: refused remote database {', '.join(remote)} (local-only operation)")
    if not remote_authorized(environ):
        raise RemoteTargetRefused(f"{what}: refused remote database {', '.join(remote)}; it needs the project owner's "
                                  f"explicit approval and {AUTH_VAR}=OWNER-APPROVED:<reference> set for this run")
