"""Gate 5A T2: the production API runs only as the restricted ims_api database role.

The address can't be trusted for this: through the Supabase session pooler the user name in DATABASE_URL is
"ims_api.<project-ref>", and the pooler decides which database role the session gets. So every NEW physical connection
(not every request) is checked AFTER it is opened, against the effective identity the server reports:

* current_user and session_user are exactly ims_api (no SET ROLE / SET SESSION AUTHORIZATION tricks);
* not superuser, no BYPASSRLS, cannot create databases or roles, no replication;
* member of no role at all (lock_down_data_api.sql grants it none), so it can't inherit or SET ROLE to anything;
* owns nothing in "public", not the database, not the "public" schema (a table owner bypasses its RLS and can alter it);
* remote database: TLS really in use, sslmode verify-full with a CA file (as libpq reports it for this connection).

A connection that fails is closed and never pooled. The API answers 503 until a connection passed (main.py), so a
privileged or unverifiable login can never serve requests and there is no fallback to other credentials. Migration,
backup and maintenance scripts use their own connections and roles and are not affected.
"""
from __future__ import annotations

import logging

from . import db_target

RUNTIME_ROLE = "ims_api"
log = logging.getLogger("ims.db_identity")

IDENTITY_SQL = """
SELECT current_user::text AS current_user, session_user::text AS session_user,
       r.rolsuper, r.rolbypassrls, r.rolcreatedb, r.rolcreaterole, r.rolreplication,
       ARRAY(SELECT g.rolname::text FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid
              WHERE m.member = r.oid ORDER BY 1) AS member_of,
       (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public' AND pg_has_role(r.oid, c.relowner, 'MEMBER')) AS owned_objects,
       (SELECT pg_has_role(r.oid, d.datdba, 'MEMBER') FROM pg_database d WHERE d.datname = current_database()) AS owns_database,
       (SELECT pg_has_role(r.oid, n.nspowner, 'MEMBER') FROM pg_namespace n WHERE n.nspname = 'public') AS owns_public_schema
  FROM pg_roles r WHERE r.rolname = current_user
"""
_FIELDS = ("current_user", "session_user", "rolsuper", "rolbypassrls", "rolcreatedb", "rolcreaterole", "rolreplication",
           "member_of", "owned_objects", "owns_database", "owns_public_schema")


class DatabaseIdentityError(RuntimeError):
    """The connection is not the approved restricted runtime role (or that could not be established)."""


def identity_problems(row: dict | None, tls: dict, expected: str = RUNTIME_ROLE) -> list[str]:
    """Pure evaluation. row: IDENTITY_SQL result (None = the role was not found); tls: connection_tls()."""
    if row is None:
        return ["the effective database role could not be determined"]
    p = []
    for key in ("current_user", "session_user"):
        if row[key] != expected:
            p.append(f"{key} is {row[key]!r}, not the approved runtime role {expected!r}")
    for flag, what in (("rolsuper", "superuser"), ("rolbypassrls", "BYPASSRLS"), ("rolcreatedb", "CREATEDB"),
                       ("rolcreaterole", "CREATEROLE"), ("rolreplication", "REPLICATION")):
        if row[flag]:
            p.append(f"the role has {what}")
    if row["member_of"]:
        p.append(f"the role is a member of other roles ({', '.join(row['member_of'])})")
    if row["owned_objects"]:
        p.append(f"the role owns {row['owned_objects']} object(s) in schema public (database owner)")
    if row["owns_database"]:
        p.append("the role owns the database")
    if row["owns_public_schema"]:
        p.append("the role owns schema public")
    if tls["remote"]:
        if not tls["ssl_in_use"]:
            p.append("TLS is not in use on this connection")
        if tls["sslmode"] != "verify-full":
            p.append(f"sslmode is {tls['sslmode'] or 'unset'}, not verify-full")
        if not tls["sslrootcert"]:
            p.append("no CA file (sslrootcert) is in effect")
    return p


def connection_tls(dbapi_connection) -> dict:
    """What libpq actually uses for this connection (host connected to, TLS in use, sslmode, CA file). No secrets."""
    pgconn = dbapi_connection.pgconn
    opts = {o.keyword.decode(): (o.val.decode() if o.val is not None else None) for o in pgconn.info}
    host = dbapi_connection.info.host or ""
    return {"remote": not db_target.host_is_local(host), "ssl_in_use": bool(pgconn.ssl_in_use),
            "sslmode": opts.get("sslmode"), "sslrootcert": opts.get("sslrootcert")}


def check_connection(dbapi_connection, expected: str = RUNTIME_ROLE) -> None:
    """Run on a freshly opened psycopg connection. Raises DatabaseIdentityError; leaves no transaction open."""
    try:
        with dbapi_connection.cursor() as cur:
            cur.execute(IDENTITY_SQL)
            got = cur.fetchone()
        row = dict(zip(_FIELDS, got)) if got else None
        tls = connection_tls(dbapi_connection)
    except DatabaseIdentityError:
        raise
    except Exception as e:  # noqa: BLE001 - any failure means "not verified"
        raise DatabaseIdentityError(f"database identity check could not be completed ({type(e).__name__})") from None
    finally:
        try:
            dbapi_connection.rollback()
        except Exception:  # noqa: BLE001
            pass
    if problems := identity_problems(row, tls, expected):
        raise DatabaseIdentityError("database identity refused: " + "; ".join(problems))
