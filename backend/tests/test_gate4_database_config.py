"""Gate 4: database pool, connection recovery and TLS settings (no network beyond 127.0.0.1, synthetic values only)."""
import socket
import threading
import time

import psycopg
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.config import Settings, database_tls_problems, production_problems
from app.db import SessionLocal, engine, engine_options
from conftest import TEST_DATABASE_URL

REMOTE = "postgresql+psycopg://ims_api.example:synthetic@db.example.invalid:5432/postgres"


def make(url=TEST_DATABASE_URL, **kw):
    return Settings(database_url=url, _env_file=None, **kw)


def test_defaults_are_a_small_pool_with_pre_ping():
    s = make()
    assert (s.db_pool_size, s.db_max_overflow, s.db_pool_timeout, s.db_pool_recycle, s.db_pool_pre_ping, s.db_connect_timeout) == (2, 1, 30, 300, True, 10)
    p = engine.pool
    assert (p.size(), p._max_overflow, p._timeout, p._recycle, p._pre_ping) == (2, 1, 30, 300, True)


@pytest.mark.parametrize("bad", [{"db_pool_size": 0}, {"db_pool_size": 50}, {"db_max_overflow": -1}, {"db_pool_timeout": 0},
                                 {"db_connect_timeout": 0}, {"db_connect_timeout": 1}, {"db_pool_recycle": 5}, {"db_pool_size": "two"},
                                 {"db_pool_pre_ping": "maybe"}])
def test_invalid_pool_settings_stop_the_start(bad):
    with pytest.raises(ValidationError):
        make(**bad)


def test_env_names_match_the_documented_variables(monkeypatch):
    for k, v in {"DB_POOL_SIZE": "3", "DB_MAX_OVERFLOW": "0", "DB_POOL_PRE_PING": "false", "DB_POOL_TIMEOUT": "15", "DB_CONNECT_TIMEOUT": "5"}.items():
        monkeypatch.setenv(k, v)
    s = make()
    assert (s.db_pool_size, s.db_max_overflow, s.db_pool_pre_ping, s.db_pool_timeout, s.db_connect_timeout) == (3, 0, False, 15, 5)
    assert engine_options(s)["connect_args"] == {"connect_timeout": 5}  # local database: no TLS forced


# ----------------------------------------------------------------- TLS


@pytest.fixture
def ca(tmp_path):
    f = tmp_path / "supabase-ca.crt"
    f.write_text("-----BEGIN CERTIFICATE-----\nsynthetic\n-----END CERTIFICATE-----\n")
    return str(f)


@pytest.mark.parametrize("query, finding", [
    ("", "sslmode=verify-full"), ("?sslmode=require", "sslmode=verify-full"), ("?sslmode=prefer", "sslmode=verify-full"),
    ("?sslmode=disable", "sslmode=verify-full"), ("?sslmode=verify-ca&sslrootcert={ca}", "sslmode=verify-full"),
    ("?sslmode=verify-full", "CA file"), ("?sslmode=verify-full&sslrootcert=system", "not 'system'"),
    ("?sslmode=verify-full&sslrootcert=certs/ca.crt", "absolute"), ("?sslmode=verify-full&sslrootcert={missing}", "does not exist"),
])
def test_weak_or_incomplete_tls_is_refused(ca, tmp_path, query, finding):
    s = make(REMOTE + query.format(ca=ca, missing=str(tmp_path / "nope.crt")))
    assert any(finding in p for p in database_tls_problems(s)), database_tls_problems(s)
    assert any(finding in p for p in production_problems(s))


def test_verify_full_with_a_readable_ca_passes_and_is_forced_on_libpq(ca, monkeypatch):
    monkeypatch.setenv("PGSSLMODE", "verify-full")
    for s in (make(REMOTE + f"?sslmode=verify-full&sslrootcert={ca}"), make(REMOTE + "?sslmode=verify-full", db_sslrootcert=ca)):
        assert database_tls_problems(s) == []
        assert engine_options(s)["connect_args"] == {"connect_timeout": 10, "sslmode": "verify-full", "sslrootcert": ca}


def test_production_forces_verify_full_even_if_the_url_says_otherwise(ca):
    s = make(REMOTE + f"?sslmode=require&sslrootcert={ca}", app_env="production")
    assert engine_options(s)["connect_args"]["sslmode"] == "verify-full" and production_problems(s)


def test_a_weaker_pgsslmode_in_the_environment_is_reported(ca, monkeypatch):
    monkeypatch.setenv("PGSSLMODE", "disable")
    s = make(REMOTE + f"?sslmode=verify-full&sslrootcert={ca}")
    assert any("PGSSLMODE" in p for p in database_tls_problems(s))


def test_mismatched_ca_settings_are_refused(ca, tmp_path):
    other = tmp_path / "other.crt"
    other.write_text("x")
    s = make(REMOTE + f"?sslmode=verify-full&sslrootcert={ca}", db_sslrootcert=str(other))
    assert any("differ" in p for p in database_tls_problems(s))


def test_libpq_obeys_the_explicit_sslmode_over_a_weaker_environment(ca, monkeypatch):
    """The real driver: verify-full from connect_args wins over PGSSLMODE=disable, so a server without TLS is refused."""
    monkeypatch.setenv("PGSSLMODE", "disable")
    args = engine_options(make(REMOTE + f"?sslmode=verify-full&sslrootcert={ca}"))["connect_args"]
    u = make_url(TEST_DATABASE_URL)
    with pytest.raises(psycopg.OperationalError, match="(?i)ssl|certificate"):
        psycopg.connect(host=u.host, port=u.port, user=u.username, dbname=u.database, **args)
    psycopg.connect(host=u.host, port=u.port, user=u.username, dbname=u.database, connect_timeout=5).close()  # control: plain works


# ----------------------------------------------------------------- timeouts and recovery


def test_connect_timeout_is_honoured_by_the_driver():
    """A server that accepts TCP and then says nothing (a firewall that drops, a hung pooler)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    held = []
    threading.Thread(target=lambda: held.append(srv.accept()), daemon=True).start()
    s = make(f"postgresql+psycopg://u@127.0.0.1:{srv.getsockname()[1]}/x", db_connect_timeout=2)
    eng = create_engine(s.database_url, **engine_options(s))
    start = time.monotonic()
    with pytest.raises(OperationalError):
        eng.connect()
    assert time.monotonic() - start < 8
    eng.dispose()
    srv.close()


def test_a_dropped_connection_is_replaced_transparently():
    eng = create_engine(TEST_DATABASE_URL, **engine_options(make()))
    with eng.connect() as c:
        pid = c.execute(text("SELECT pg_backend_pid()")).scalar()
    with engine.connect() as admin:  # what the pooler does to an idle client
        admin.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})
        admin.commit()
    with eng.connect() as c:
        assert c.execute(text("SELECT pg_backend_pid()")).scalar() != pid
    assert eng.pool.checkedout() == 0
    eng.dispose()


def test_a_failed_transaction_is_rolled_back_and_the_connection_reused():
    with SessionLocal() as db:
        with pytest.raises(ProgrammingError):
            db.execute(text("SELECT * FROM no_such_table"))
    assert engine.pool.checkedout() == 0
    with SessionLocal() as db:
        assert db.execute(text("SELECT 1")).scalar() == 1


def test_the_pool_never_exceeds_size_plus_overflow():
    s = make(db_pool_timeout=1)
    eng = create_engine(TEST_DATABASE_URL, **engine_options(s))
    conns = [eng.connect() for _ in range(3)]  # 2 + 1
    with pytest.raises(Exception, match="(?i)timeout|limit"):
        eng.connect()
    for c in conns:
        c.close()
    eng.dispose()
