"""Compare the ORM models with the shared database schema (Gate 5A T3).

* Offline (default, part of the suite): the Gate 3 copy of the live "public" schema (structure only, no data; found in
  <ims-ui>/_local/logs/gate3-live-schema-public-*.sql, or IMS_SCHEMA_SNAPSHOT=<file>) is loaded into a throwaway
  database on the suite's local PostgreSQL, the release migrations are applied in runbook order, and the result must
  match the models. Nothing remote is contacted.
* Live: NEVER from the test suite. A configured IMS_LIVE_DATABASE_URL authorizes nothing: the suite refuses it before any
  connection (conftest also removes IMS_LIVE_DB_AUTHORIZED). Live inspection is a separate, owner-run, read-only command:
      python tests/test_schema_drift.py --live
  with IMS_LIVE_DATABASE_URL and IMS_LIVE_DB_AUTHORIZED=OWNER-APPROVED:<reference> set by the owner after explicit approval.
"""
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if __name__ == "__main__":  # owner-run live mode: import the models without the API settings or engine
    sys.path.insert(0, str(BACKEND))

from sqlalchemy import MetaData, create_engine  # noqa: E402

from app import db_target  # noqa: E402
from app.models import Base  # noqa: E402

# What the later, separate migrations add: Module 08 (2026-12-24_communication_module_08.sql) and the Module 09 password
# reset (2026-12-21_password_reset_email.sql). A module's migration test stops before them and ignores exactly these.
LATER_M08 = ("whatsapp_open_events", "user_notifications", "message_templates: columns differ ['category']",
             "institute_settings: columns differ ['whatsapp_footer_en', 'whatsapp_footer_mr']", "fee_reminder_events: columns differ ['dedupe_key']")
LATER_PWRESET = ("password_reset_tokens", "users: columns differ ['email']")


def without(problems: list[str], *later: tuple[str, ...]) -> list[str]:
    return [p for p in problems if not any(k in p for group in later for k in group)]

LIVE_VAR = "IMS_LIVE_DATABASE_URL"
RELEASE_MIGRATIONS = ("2026-11-23_security_patches.sql", "2026-11-25_security_rate_limits.sql",
                      "2026-11-26_aadhaar_final_removal.sql", "2026-11-26_service_bill_adjustments.sql",
                      "2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql",
                      "2026-12-16_admission_module_03.sql", "2026-12-17_academics_module_04.sql",
                      "2026-12-21_password_reset_email.sql",
                      "2026-12-22_student_lifecycle_module_06.sql",
                      "2026-12-23_finance_module_07.sql")


def _norm(t, dialect) -> str:
    return str(t.compile(dialect=dialect)).upper().replace("CHARACTER VARYING", "VARCHAR")


def drift(engine) -> list[str]:
    real_md = MetaData()
    real_md.reflect(engine, schema="public")
    real_tables = {t.name: t for t in real_md.tables.values()}
    problems = []
    if set(Base.metadata.tables) != set(real_tables):
        problems.append(f"tables differ: {sorted(set(Base.metadata.tables) ^ set(real_tables))}")
    for name, model in Base.metadata.tables.items():
        real = real_tables.get(name)
        if real is None:
            continue
        if set(model.c.keys()) != set(real.c.keys()):
            problems.append(f"{name}: columns differ {sorted(set(model.c.keys()) ^ set(real.c.keys()))}")
            continue
        for col in model.c:
            rc = real.c[col.name]
            if col.nullable != rc.nullable:
                problems.append(f"{name}.{col.name}: nullable model={col.nullable} database={rc.nullable}")
            mt, lt = _norm(col.type, engine.dialect), _norm(rc.type, engine.dialect)
            if mt != lt:
                problems.append(f"{name}.{col.name}: type model={mt} database={lt}")
    return problems


def snapshot_file() -> Path | None:
    if os.environ.get("IMS_SCHEMA_SNAPSHOT"):
        return Path(os.environ["IMS_SCHEMA_SNAPSHOT"])
    local = next((p for p in BACKEND.parents if p.name == "_local"), BACKEND.parent / "_local")
    found = sorted((local / "logs").glob("gate3-live-schema-public-*.sql"))
    return found[-1] if found else None


def psql_binary() -> str | None:
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    if pg_bin and (Path(pg_bin) / ("psql.exe" if os.name == "nt" else "psql")).exists():
        return str(Path(pg_bin) / ("psql.exe" if os.name == "nt" else "psql"))
    return shutil.which("psql")


# ---------------------------------------------------------------- pytest

if __name__ != "__main__":
    import psycopg
    import pytest
    from sqlalchemy.engine import make_url

    from conftest import TEST_DATABASE_URL

    def test_a_configured_live_url_is_refused_without_any_connection(monkeypatch):
        """A live URL left in the environment (e.g. copied from .env) must not be used: refused before connecting."""
        live = "postgresql://postgres.ref:synthetic@aws-0-ap-southeast-2.pooler.supabase.com:5432/postgres"
        monkeypatch.setenv(LIVE_VAR, live)
        attempts = []

        def no_network(*a, **k):
            attempts.append(a)
            raise AssertionError("a network connection was attempted")

        monkeypatch.setattr("socket.create_connection", no_network)
        monkeypatch.setattr(psycopg, "connect", no_network)
        with pytest.raises(db_target.RemoteTargetRefused, match="refused remote database"):
            db_target.require_target(os.environ[LIVE_VAR], "schema drift", allow_remote=True)
        monkeypatch.setenv("IMS_LIVE_DB_AUTHORIZED", "OWNER-APPROVED:CHG-0001")
        with pytest.raises(db_target.RemoteTargetRefused, match="local-only"):
            db_target.require_target(os.environ[LIVE_VAR], "schema drift (test suite)")  # the suite never allows remote
        assert attempts == []

    def test_the_suite_never_runs_the_live_comparison():
        if os.environ.get(LIVE_VAR):
            with pytest.raises(db_target.RemoteTargetRefused):
                db_target.require_target(os.environ[LIVE_VAR], "schema drift (test suite)")
        assert "IMS_LIVE_DB_AUTHORIZED" not in os.environ  # removed by conftest

    def test_models_match_the_migrated_gate3_schema_copy(tmp_path):
        snap, psql = snapshot_file(), psql_binary()
        if not snap or not snap.is_file():
            pytest.skip("no Gate 3 schema copy (_local/logs/gate3-live-schema-public-*.sql or IMS_SCHEMA_SNAPSHOT)")
        if not psql:
            pytest.skip("psql not found (set IMS_TEST_PG_BIN to the PostgreSQL 17 bin folder)")
        admin = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
        db_target.require_target(admin, "offline schema drift")
        name = f"ims_drift_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        target = make_url(admin).set(database=name).render_as_string(hide_password=False)
        db_target.require_target(target, "offline schema drift")
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
        try:
            # Structure only. Statements about roles that only exist on Supabase fail harmlessly here.
            subprocess.run([psql, "-X", "-q", "-v", "ON_ERROR_STOP=0", "-d", target, "-f", str(snap)], env=env,
                           capture_output=True, text=True, timeout=300)
            sql = BACKEND / "sql"
            for m in RELEASE_MIGRATIONS:
                args = [psql, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target]
                if "aadhaar_final_removal" in m:
                    args += ["-c", "SET ims.aadhaar_deletion_approval = 'OFFLINE-DRIFT-TEST'"]
                r = subprocess.run(args + ["-f", str(sql / m)], env=env, capture_output=True, text=True, timeout=300)
                assert r.returncode == 0, f"{m}: {r.stderr[-600:]}"
            eng = create_engine(target.replace("postgresql://", "postgresql+psycopg://", 1))
            try:
                problems = drift(eng)
            finally:
                eng.dispose()
            assert not problems, "\n".join(problems)
        finally:
            with psycopg.connect(admin, autocommit=True) as c:
                c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


# ---------------------------------------------------------------- owner-run live inspection (read-only)

if __name__ == "__main__":
    if sys.argv[1:] != ["--live"]:
        sys.exit("usage: python tests/test_schema_drift.py --live   (owner only; read-only; see the module docstring)")
    url = os.environ.get(LIVE_VAR)
    try:
        db_target.require_target(url, "live schema drift (owner-run, read-only)", allow_remote=True)
    except db_target.RemoteTargetRefused as e:
        sys.exit(f"REFUSED: {e}")
    if db_target.remote_hosts(url) and "sslmode=verify-full" not in url:
        sys.exit("REFUSED: the live address must use sslmode=verify-full with the Supabase CA file")
    eng = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1), hide_parameters=True,
                        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=60000",
                                      "connect_timeout": 10})
    try:
        found = drift(eng)
    finally:
        eng.dispose()
    print("Schema matches the models." if not found else "DRIFT:\n- " + "\n- ".join(found))
    sys.exit(1 if found else 0)
