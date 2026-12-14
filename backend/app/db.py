import logging
import os
import time
from collections.abc import Iterator

from sqlalchemy import create_engine, event, exc
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings, settings
from .db_identity import DatabaseIdentityError, check_connection
from .timing import current_timing


def engine_options(s: Settings) -> dict:
    """Pool and connection settings (Gate 4). Small, validated, per process; see config.py for the connection budget.

    For a remote database the TLS settings are passed to libpq explicitly (connect_args win over the URL and over PG*
    environment variables), so a .env that pydantic reads - but never exports - cannot leave libpq without them.
    Production refuses to start unless they are verify-full + a readable CA file (config.database_tls_problems)."""
    connect_args: dict = {"connect_timeout": s.db_connect_timeout}
    if not s.database_is_local:
        tls = s.database_tls()
        if tls.get("sslmode") == "verify-full" or s.production:
            connect_args |= {"sslmode": "verify-full"} | ({"sslrootcert": tls["sslrootcert"]} if tls.get("sslrootcert") else {})
    return {"pool_size": s.db_pool_size, "max_overflow": s.db_max_overflow, "pool_timeout": s.db_pool_timeout,
            "pool_recycle": s.db_pool_recycle, "pool_pre_ping": s.db_pool_pre_ping, "hide_parameters": True,
            "connect_args": connect_args}


engine = create_engine(settings.database_url, **engine_options(settings))
SessionLocal = sessionmaker(engine, expire_on_commit=False)

# Gate 5A T2: production verifies the effective database identity on every NEW physical connection (one small catalog
# query when the pool opens or replaces a connection; nothing per request). A refused connection is closed, never pooled.
ENFORCE_IDENTITY = settings.production
_identity = {"verified": False, "next_attempt": 0.0, "problem": "not checked yet"}
IDENTITY_RETRY_SECONDS = 5.0
log = logging.getLogger("ims.db")


if ENFORCE_IDENTITY:
    @event.listens_for(engine, "connect")
    def _verify_identity(dbapi_connection, record) -> None:
        try:
            check_connection(dbapi_connection, settings.db_runtime_role)
        except DatabaseIdentityError as e:
            _identity.update(verified=False, problem=str(e))  # stop serving until a connection passes again
            log.error("%s", e)
            raise
        _identity.update(verified=True, problem=None)


def identity_verified() -> bool:
    return (not ENFORCE_IDENTITY) or _identity["verified"]


def ensure_identity() -> bool:
    """Per process: True once a connection passed the identity check. Otherwise opens one (at most every few seconds,
    so an unreachable database is not hammered) and returns whether it passed. Never raises."""
    if identity_verified():
        return True
    now = time.monotonic()
    if now < _identity["next_attempt"]:
        return False
    _identity["next_attempt"] = now + IDENTITY_RETRY_SECONDS
    try:
        with engine.connect():
            pass
    except DatabaseIdentityError:
        return False
    except Exception as e:  # noqa: BLE001 - unreachable database, bad credentials, TLS failure: not verified
        _identity.update(verified=False, problem=f"database unavailable ({type(e).__name__})")
        log.error("database identity check could not be completed: %s", type(e).__name__)
        return False
    if not _identity["verified"]:
        # a pooled connection existed from before; force a fresh, checked one next time
        engine.dispose()
    return _identity["verified"]

# A process forked after connections were opened must never reuse the parent's sockets (Passenger, gunicorn --preload).
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=lambda: engine.dispose(close=False))

# Liveness check only for connections that sat idle (performance): pool_pre_ping pinged on EVERY request, costing one
# extra database round trip each time (~50-300 ms to a remote Supabase). A connection used moments ago is alive; one
# idle longer than this is pinged first, and a dead one is replaced transparently, exactly as pre_ping did.
IDLE_PING_SECONDS = 15


@event.listens_for(engine, "checkin")
def _mark_idle(dbapi_connection, record) -> None:
    record.info["idle_since"] = time.monotonic()


@event.listens_for(engine, "checkout")
def _ping_if_idle(dbapi_connection, record, proxy) -> None:
    if settings.db_pool_pre_ping:
        return  # SQLAlchemy already pinged this connection
    since = record.info.get("idle_since")
    if since is None or time.monotonic() - since < IDLE_PING_SECONDS:
        return  # brand-new connection, or one that was in use seconds ago
    try:
        alive = engine.dialect.do_ping(dbapi_connection)
    except Exception as e:  # dropped by the server/pooler while idle: the pool discards it and opens a fresh one
        raise exc.DisconnectionError() from e
    if not alive:
        raise exc.DisconnectionError()


@event.listens_for(engine, "before_cursor_execute")
def _start_query(conn, cursor, statement, parameters, context, executemany):
    if timing := current_timing.get():
        timing.query_count += 1
        context.ims_query_start = time.perf_counter()


def _finish_query(context):
    if context is not None and (start := getattr(context, "ims_query_start", None)) is not None:
        if timing := current_timing.get():
            timing.query_ms += (time.perf_counter() - start) * 1000


@event.listens_for(engine, "after_cursor_execute")
def _succeeded(conn, cursor, statement, parameters, context, executemany):
    _finish_query(context)


@event.listens_for(engine, "handle_error")
def _failed(exception_context):
    _finish_query(exception_context.execution_context)


def get_db() -> Iterator[Session]:
    # Services commit explicitly; anything uncommitted is rolled back on close.
    with SessionLocal() as db:
        yield db
