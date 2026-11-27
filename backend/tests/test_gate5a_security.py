"""Gate 5A security corrections T1/T2 (26-27 Nov 2026). Local only: throwaway PostgreSQL on 127.0.0.1, synthetic settings,
no live database, no network. Remote-looking addresses use the reserved .invalid domain and are never contacted.

T1: settings come from one explicitly named file (IMS_ENV_FILE) - never from a .env in the working directory - and a remote
    database outside production is refused before the engine exists.
T2: production serves requests only over connections whose EFFECTIVE identity is the restricted ims_api role.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url

from app import db_target
from app.config import ConfigurationError, Settings, database_target_problems, load_settings, resolve_env_file
from app.db_identity import DatabaseIdentityError, check_connection, connection_tls, identity_problems
from conftest import PASSWORD, TEST_DATABASE_URL

BACKEND = Path(__file__).resolve().parents[1]
SECRET = "Synthetic-Secret-77"  # must never appear in any message
REMOTE = f"postgresql+psycopg://postgres.abcdefgh:{SECRET}@pooler.example.invalid:5432/postgres?sslmode=verify-full"
CLEAN_PREFIXES = ("PG", "DATABASE", "APP_ENV", "IMS_ENV_FILE", "IMS_LIVE", "FRONTEND", "DATA_ENC", "PASSWORD_HASH",
                  "WHATSAPP", "IMS_DATA_ROOT", "AADHAAR")


def clean_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(CLEAN_PREFIXES)}
    env["PYTHONPATH"] = str(BACKEND)
    return env | extra


def import_config(cwd: Path, env: dict, code: str = "import app.config as c; print('LOCAL' if c.settings.database_is_local else 'REMOTE')"):
    return subprocess.run([sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, timeout=120)


def no_secret(*texts):
    for t in texts:
        assert SECRET not in t and "postgres.abcdefgh:" not in t


# ---------------------------------------------------------------- T1: settings file resolution and remote refusal


def test_a_dotenv_in_the_working_directory_is_never_read(tmp_path):
    """The Gate 3 incident path: started from a folder whose .env holds a live URL. That file must have no effect."""
    trap = tmp_path / "folder-with-live-env"
    trap.mkdir()
    (trap / ".env").write_text(f"DATABASE_URL={REMOTE}\nAPP_ENV=development\n")
    assert not (BACKEND / ".env").exists()  # worktree: no implicit backend/.env either
    r = import_config(trap, clean_env())
    assert r.returncode != 0 and "configuration missing or invalid: DATABASE_URL" in r.stderr
    assert "pooler.example.invalid" not in r.stderr  # the cwd file was not read at all
    no_secret(r.stdout, r.stderr)


@pytest.mark.parametrize("where", ["a", "b"])
def test_an_explicit_settings_file_gives_the_same_result_from_any_folder(tmp_path, where):
    cfg = tmp_path / "ims-local.env"
    local = make_url(TEST_DATABASE_URL).render_as_string(hide_password=False)
    cfg.write_text(f"DATABASE_URL={local}\nAPP_ENV=development\n")
    other = tmp_path / where
    other.mkdir()
    (other / ".env").write_text(f"DATABASE_URL={REMOTE}\n")  # decoy in the working directory
    r = import_config(other, clean_env(IMS_ENV_FILE=str(cfg)))
    assert r.returncode == 0 and r.stdout.strip() == "LOCAL", r.stderr[-600:]


@pytest.mark.parametrize("value, message", [
    ("relative/ims.env", "must be an absolute path"),
    ("__missing__", "does not exist or is not a file"),
])
def test_a_bad_settings_file_name_fails_safely(tmp_path, value, message):
    value = str(tmp_path / "nope.env") if value == "__missing__" else value
    with pytest.raises(ConfigurationError, match=message):
        resolve_env_file({"IMS_ENV_FILE": value})


def test_none_means_environment_only_and_unset_means_backend_env_only(tmp_path):
    assert resolve_env_file({"IMS_ENV_FILE": "none"}) == (None, True)
    path, explicit = resolve_env_file({})
    assert explicit is False and (path is None or path == BACKEND / ".env")


def test_conflicting_database_url_in_file_and_environment_is_refused(tmp_path):
    cfg = tmp_path / "a.env"
    cfg.write_text("DATABASE_URL=postgresql+psycopg://u@127.0.0.1:1/one\n")
    env = {"IMS_ENV_FILE": str(cfg), "DATABASE_URL": "postgresql+psycopg://u@127.0.0.1:1/two"}
    with pytest.raises(ConfigurationError, match="set both in the environment and in"):
        load_settings(env)


def test_missing_settings_name_fields_only_never_values(tmp_path):
    cfg = tmp_path / "partial.env"
    cfg.write_text(f"WHATSAPP_ACCESS_TOKEN={SECRET}\nDB_POOL_SIZE=99\n")
    r = import_config(tmp_path, clean_env(IMS_ENV_FILE=str(cfg)))
    assert r.returncode != 0 and "DATABASE_URL" in r.stderr and "DB_POOL_SIZE" in r.stderr
    no_secret(r.stdout, r.stderr)


def test_a_remote_database_outside_production_is_refused_before_any_connection(tmp_path):
    cfg = tmp_path / "dev.env"
    cfg.write_text(f"DATABASE_URL={REMOTE}\nAPP_ENV=development\n")
    r = import_config(tmp_path, clean_env(IMS_ENV_FILE=str(cfg)), code="import app.db")
    assert r.returncode != 0 and "Start refused" in r.stderr and "pooler.example.invalid" in r.stderr
    assert "IMS_LIVE_DB_AUTHORIZED" in r.stderr
    no_secret(r.stdout, r.stderr)


def test_a_remote_database_needs_the_owner_authorization_value_not_just_any_value():
    s = Settings(_env_file=None, database_url=REMOTE)
    assert database_target_problems(s, {})
    assert database_target_problems(s, {"IMS_LIVE_DB_AUTHORIZED": "yes"})
    assert database_target_problems(s, {"IMS_LIVE_DB_AUTHORIZED": "OWNER-APPROVED:"})
    assert not database_target_problems(s, {"IMS_LIVE_DB_AUTHORIZED": "OWNER-APPROVED:CHG-2026-0001"})


@pytest.mark.parametrize("url, env, local", [
    ("postgresql+psycopg://u@127.0.0.1:5/x", {}, True),
    ("postgresql://u@[::1]:5/x", {}, True),
    ("postgresql://u@localhost/x", {}, True),
    ("postgresql:///x?host=/var/run/postgresql", {}, True),
    ("postgresql://u@/x", {}, True),
    ("postgresql://u@/x", {"PGHOST": "db.example.invalid"}, False),          # libpq falls back to PGHOST
    ("postgresql://u@/x", {"PGSERVICE": "prod"}, False),
    ("postgresql://u@127.0.0.1/x?host=db.example.invalid", {}, False),
    ("postgresql://u@127.0.0.1/x?hostaddr=203.0.113.7", {}, False),
    ("postgresql://u@127.0.0.1:1,db.example.invalid:2/x", {}, False),
    ("postgresql://u@127.0.0.1/x?service=prod", {}, False),
    ("postgresql://postgres.ref@aws-0-ap-southeast-2.pooler.supabase.com:5432/postgres", {}, False),
    ("host=127.0.0.1 dbname=x", {}, True),
    ("host=db.example.invalid dbname=x", {}, False),
])
def test_target_classification(url, env, local):
    assert db_target.is_local(url, env) is local


def test_tls_rules_now_apply_to_every_remote_host_form(tmp_path):
    """database_is_local used to look at the first host only: a query host= would have skipped the TLS requirement."""
    s = Settings(_env_file=None, app_env="production", database_url="postgresql+psycopg://u:p@127.0.0.1/x?host=db.example.invalid")
    assert not s.database_is_local
    from app.config import database_tls_problems
    assert any("verify-full" in p for p in database_tls_problems(s))


def test_production_needs_an_explicit_private_settings_file(tmp_path, monkeypatch):
    cfg = tmp_path / "prod.env"
    url = "postgresql+psycopg://ims_api@127.0.0.1:1/x"
    cfg.write_text(f"APP_ENV=production\nDATABASE_URL={url}\n")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("IMS_ENV_FILE", "none")  # environment only: not accepted in production
    with pytest.raises(ConfigurationError, match="production needs IMS_ENV_FILE"):
        load_settings()
    monkeypatch.setenv("IMS_ENV_FILE", str(cfg))
    if os.name == "posix":
        cfg.chmod(0o644)
        with pytest.raises(ConfigurationError, match="chmod 600"):
            load_settings()
        cfg.chmod(0o600)
    assert load_settings().production


# ---------------------------------------------------------------- T2: effective database identity

ROLES = ("ims_t_owner", "ims_t_other", "ims_t_group")


@pytest.fixture(scope="module")
def probe():
    """A separate database owned by a NON-superuser owner role, plus the roles to test against. Synthetic only."""
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "identity probe")
    name = f"ims_identity_probe_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        for r in ROLES:
            c.execute(f"DROP ROLE IF EXISTS {r}")
        c.execute("CREATE ROLE ims_t_owner LOGIN NOSUPERUSER")
        c.execute("CREATE ROLE ims_t_other LOGIN NOSUPERUSER")
        c.execute("CREATE ROLE ims_t_group NOLOGIN")
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'ims_api'").fetchone():
            c.execute("CREATE ROLE ims_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT")
        was_login = c.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'ims_api'").fetchone()[0]
        c.execute("ALTER ROLE ims_api LOGIN")
        c.execute(f"CREATE DATABASE {name} OWNER ims_t_owner")
    url = lambda user, db=name: make_url(admin_url).set(username=user, database=db).render_as_string(hide_password=False)  # noqa: E731
    with psycopg.connect(url("ims_t_owner"), autocommit=True) as c:
        c.execute("CREATE TABLE public.probe_t (id int)")
    yield {"url": url, "admin": admin_url, "db": name, "was_login": was_login}
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        if not was_login:
            c.execute("ALTER ROLE ims_api NOLOGIN")
        for r in ROLES:
            c.execute(f"DROP ROLE IF EXISTS {r}")


def check_as(url):
    with psycopg.connect(url) as conn:
        check_connection(conn)


def test_restricted_ims_api_login_is_accepted(probe):
    check_as(probe["url"]("ims_api"))
    with psycopg.connect(probe["url"]("ims_api")) as conn:
        assert connection_tls(conn)["remote"] is False  # loopback: TLS not required


@pytest.mark.parametrize("user, finding", [
    ("ims_t_owner", "not the approved runtime role"),    # database owner
    ("postgres", "superuser"),                           # superuser (the test server's bootstrap role)
    ("ims_t_other", "not the approved runtime role"),    # an unexpected, otherwise harmless role
])
def test_other_identities_are_refused(probe, user, finding):
    with pytest.raises(DatabaseIdentityError, match=finding):
        check_as(probe["url"](user))


def test_set_role_to_ims_api_from_a_privileged_session_is_refused(probe):
    with psycopg.connect(probe["url"]("postgres")) as conn:
        conn.execute("SET ROLE ims_api")
        with pytest.raises(DatabaseIdentityError, match="session_user is 'postgres'"):
            check_connection(conn)


@pytest.mark.parametrize("grant, revoke, finding", [
    ("ALTER ROLE ims_api SUPERUSER", "ALTER ROLE ims_api NOSUPERUSER", "superuser"),
    ("ALTER ROLE ims_api BYPASSRLS", "ALTER ROLE ims_api NOBYPASSRLS", "BYPASSRLS"),
    ("ALTER ROLE ims_api CREATEDB", "ALTER ROLE ims_api NOCREATEDB", "CREATEDB"),
    ("ALTER ROLE ims_api CREATEROLE", "ALTER ROLE ims_api NOCREATEROLE", "CREATEROLE"),
    ("GRANT ims_t_group TO ims_api", "REVOKE ims_t_group FROM ims_api", "member of other roles"),
    ("GRANT ims_t_owner TO ims_api", "REVOKE ims_t_owner FROM ims_api", "owns 1 object"),
])
def test_privileged_attributes_of_ims_api_itself_are_refused(probe, grant, revoke, finding):
    with psycopg.connect(probe["admin"], autocommit=True) as c:
        c.execute(grant)
    try:
        with pytest.raises(DatabaseIdentityError, match=finding):
            check_as(probe["url"]("ims_api"))
    finally:
        with psycopg.connect(probe["admin"], autocommit=True) as c:
            c.execute(revoke)
    check_as(probe["url"]("ims_api"))


def test_ownership_of_a_table_is_refused(probe):
    with psycopg.connect(probe["url"]("postgres"), autocommit=True) as c:  # superuser, in the probe database
        c.execute("ALTER TABLE public.probe_t OWNER TO ims_api")
    try:
        with pytest.raises(DatabaseIdentityError, match="owns 1 object"):
            check_as(probe["url"]("ims_api"))
    finally:
        with psycopg.connect(probe["url"]("postgres"), autocommit=True) as c:  # superuser, in the probe database
            c.execute("ALTER TABLE public.probe_t OWNER TO ims_t_owner")
    check_as(probe["url"]("ims_api"))


def test_missing_tls_on_a_remote_connection_is_refused():
    row = {"current_user": "ims_api", "session_user": "ims_api", "rolsuper": False, "rolbypassrls": False, "rolcreatedb": False,
           "rolcreaterole": False, "rolreplication": False, "member_of": [], "owned_objects": 0, "owns_database": False,
           "owns_public_schema": False}
    good = {"remote": True, "ssl_in_use": True, "sslmode": "verify-full", "sslrootcert": "/home/knowit/ims_data/certs/supabase-ca.crt"}
    assert identity_problems(row, good) == []
    assert identity_problems(row, good | {"ssl_in_use": False}) == ["TLS is not in use on this connection"]
    assert "not verify-full" in identity_problems(row, good | {"sslmode": "require"})[0]
    assert "no CA file" in identity_problems(row, good | {"sslrootcert": None})[0]
    assert identity_problems(None, good) == ["the effective database role could not be determined"]


def test_every_new_pooled_connection_is_rechecked_and_a_refused_one_is_never_pooled(probe):
    eng = create_engine(probe["url"]("ims_api").replace("postgresql://", "postgresql+psycopg://", 1), pool_size=1, max_overflow=0)
    calls = []
    event.listen(eng, "connect", lambda c, r: (calls.append(1), check_connection(c)))
    try:
        with eng.connect():
            pass
        with eng.connect():  # reused: no second check
            pass
        assert len(calls) == 1
        with psycopg.connect(probe["admin"], autocommit=True) as c:
            c.execute("ALTER ROLE ims_api CREATEDB")
        eng.dispose()
        with pytest.raises(DatabaseIdentityError, match="CREATEDB"):
            with eng.connect():
                pass
        assert eng.pool.checkedin() == 0 and len(calls) == 2
    finally:
        with psycopg.connect(probe["admin"], autocommit=True) as c:
            c.execute("ALTER ROLE ims_api NOCREATEDB")
        eng.dispose()


# ---------------------------------------------------------------- T7: the Aadhaar inventory changes nothing

INVENTORY = BACKEND / "sql" / "2026-11-25_aadhaar_inventory_READ_ONLY.sql"


def test_aadhaar_inventory_has_no_write_or_destructive_statement():
    """Why it can't run READ ONLY: its one CREATE (a pg_temp helper) is a catalog write, which a read-only transaction
    forbids even for temporary objects. Everything else must be SELECT; no persistent object, no data change."""
    import re
    sql = "\n".join(line.split("--", 1)[0] for line in INVENTORY.read_text(encoding="utf-8").splitlines())
    creates = re.findall(r"\bCREATE\b[^;]*?FUNCTION\s+([\w.]+)", sql, re.I)
    assert creates == ["pg_temp.ims_aadhaar_count"]
    assert len(re.findall(r"\bCREATE\b", sql, re.I)) == 1
    for word in ("INSERT", "UPDATE", "DELETE", "MERGE", "DROP", "ALTER", "TRUNCATE", "GRANT", "REVOKE", "COPY", "COMMENT",
                 "VACUUM", "REINDEX", "CLUSTER", "SECURITY DEFINER", "SET ROLE", "DO", "CALL", "LOCK", "NOTIFY", "COMMIT"):
        assert not re.search(rf"\b{word}\b", sql, re.I), word
    assert re.findall(r"\bEXECUTE\b\s+format\('SELECT", sql, re.I)  # its only dynamic SQL is a SELECT count(*)


def test_aadhaar_inventory_inside_begin_rollback_leaves_nothing_behind():
    """The authorized procedure: BEGIN; <inventory>; ROLLBACK; in one session. Run here on the local test database."""
    admin = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin, "inventory rehearsal")
    count_sql = "SELECT count(*) FROM pg_proc WHERE proname = 'ims_aadhaar_count'"
    with psycopg.connect(admin) as c:
        before = c.execute("SELECT (SELECT count(*) FROM pg_proc), (SELECT count(*) FROM pg_class)").fetchone()
        cur = c.execute(INVENTORY.read_text(encoding="utf-8"))  # psycopg opened the transaction (BEGIN)
        rows = []
        while True:  # one result per statement: CREATE FUNCTION, then the inventory rows
            if cur.pgresult is not None and cur.description:
                rows += cur.fetchall()
            if not cur.nextset():
                break
        assert any(r[0].startswith("2 ") for r in rows)  # the counts came back
        c.rollback()                                       # ROLLBACK
        assert c.execute(count_sql).fetchone()[0] == 0
        c.rollback()
    with psycopg.connect(admin) as c:
        after = c.execute("SELECT (SELECT count(*) FROM pg_proc), (SELECT count(*) FROM pg_class)").fetchone()
        assert c.execute(count_sql).fetchone()[0] == 0
    assert before == after


# ---------------------------------------------------------------- T2 through the real Passenger entry point (production)

RUNNER = textwrap.dedent(r'''
    import io, json, os, sys
    sys.path.insert(0, sys.argv[1])
    import passenger_wsgi
    from app import db as appdb
    calls = []
    _orig = appdb.check_connection
    def _counting(c, *a, **k):
        calls.append(1)
        return _orig(c, *a, **k)
    appdb.check_connection = _counting

    def call(method, path, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else b""
        env = {"REQUEST_METHOD": method, "PATH_INFO": path, "QUERY_STRING": "", "SERVER_NAME": "api-ims.test",
               "SERVER_PORT": "443", "SERVER_PROTOCOL": "HTTP/1.1", "wsgi.url_scheme": "https", "wsgi.input": io.BytesIO(data),
               "wsgi.errors": sys.stderr, "wsgi.version": (1, 0), "wsgi.multithread": False, "wsgi.multiprocess": True,
               "wsgi.run_once": False, "CONTENT_LENGTH": str(len(data)), "CONTENT_TYPE": "application/json",
               "REMOTE_ADDR": "127.0.0.1"}
        if token:
            env["HTTP_AUTHORIZATION"] = "Bearer " + token
        st = {}
        def start_response(status, headers, exc_info=None):
            st["status"] = int(status.split()[0])
        body = b"".join(passenger_wsgi.application(env, start_response))
        return st["status"], body

    out = {"health": [], "codes": []}
    for path in ("/api/v1/health", "/api/v1/health/db", "/api/v1/health", "/api/v1/health/db"):
        s, b = call("GET", path)
        out["health"].append(s)
        try:
            out["codes"].append(json.loads(b).get("error", {}).get("code"))
        except Exception:
            out["codes"].append(None)
    if sys.argv[2] == "smoke":
        s, b = call("POST", "/api/v1/auth/login", {"username": "admin", "password": sys.argv[3]})
        out["login"] = s
        tok = json.loads(b).get("token") if s == 200 else None
        out["students"] = call("GET", "/api/v1/students", token=tok)[0]
        out["validation"] = call("POST", "/api/v1/enquiries", {"student_name": "S", "mobile": "12"}, token=tok)[0]
        out["dashboard"] = call("GET", "/api/v1/dashboard/admin", token=tok)[0]
        out["logout"] = call("POST", "/api/v1/auth/logout", token=tok)[0]
    out["identity_checks"] = len(calls)
    print("RESULT " + json.dumps(out))
''')


def run_passenger(tmp_path, database_url, mode="health", extra_env=None):
    root = tmp_path / f"app-{uuid.uuid4().hex[:6]}"
    root.mkdir()
    shutil.copy(BACKEND / "deploy" / "passenger_wsgi.py", root / "passenger_wsgi.py")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "current"), str(BACKEND)], check=True, capture_output=True)
    else:
        (root / "current").symlink_to(BACKEND, target_is_directory=True)
    files = tmp_path / "files"
    files.mkdir(exist_ok=True)
    (root / ".env").write_text("APP_ENV=production\nFRONTEND_ORIGIN=https://ims.example.invalid\nEXPOSE_DOCS=false\n"
                               f"PASSWORD_HASH_N=131072\nDATA_ENC_KEY={os.environ['DATA_ENC_KEY']}\nFILE_STORAGE_ROOT={files}\n"
                               f"DATABASE_URL={database_url}\n")
    if os.name == "posix":
        (root / ".env").chmod(0o600)
    data = tmp_path / "data"
    (data / "tmp").mkdir(parents=True, exist_ok=True)
    script = tmp_path / "runner.py"
    script.write_text(RUNNER)
    env = clean_env(IMS_DATA_ROOT=str(data)) | (extra_env or {})
    env.pop("PYTHONPATH")
    try:
        r = subprocess.run([sys.executable, str(script), str(root), mode, PASSWORD], cwd=tmp_path, env=env,
                           capture_output=True, text=True, timeout=300)
    finally:
        os.rmdir(root / "current") if os.name == "nt" else (root / "current").unlink()
    line = next((x for x in r.stdout.splitlines() if x.startswith("RESULT ")), None)
    assert line, f"runner failed: {r.stderr[-1500:]}"
    return json.loads(line[7:]), r


def sa(url):
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


def test_passenger_production_serves_with_ims_api_and_checks_once_per_connection(probe, tmp_path):
    out, r = run_passenger(tmp_path, sa(probe["url"]("ims_api")))
    assert out["health"] == [200, 200, 200, 200], r.stderr[-800:]
    assert out["identity_checks"] == 1  # one physical connection, one check; nothing per request


@pytest.mark.parametrize("user", ["ims_t_owner", "postgres", "ims_t_other"])
def test_passenger_production_refuses_to_serve_with_any_other_identity(probe, tmp_path, user):
    out, r = run_passenger(tmp_path, sa(probe["url"](user)))
    assert out["health"] == [503, 503, 503, 503]
    assert out["codes"][0] == "DATABASE_IDENTITY_NOT_VERIFIED"
    assert "database identity refused" in r.stderr  # logged for the operator, without the address


def test_passenger_production_with_an_unavailable_database_fails_safely(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again: nothing listens there
    out, r = run_passenger(tmp_path, f"postgresql+psycopg://ims_api:{SECRET}@127.0.0.1:{port}/postgres")
    assert out["health"] == [503, 503, 503, 503] and out["codes"][0] == "DATABASE_IDENTITY_NOT_VERIFIED"
    no_secret(r.stdout, r.stderr)


def test_restricted_role_smoke_through_passenger(probe, tmp_path):
    """The real app on the suite's database, in production mode, as ims_api (needs the lock_down grants: IMS_TEST_API_ROLE=1)."""
    with psycopg.connect(probe["admin"]) as c:
        granted = c.execute("SELECT has_table_privilege('ims_api', 'public.users', 'SELECT')").fetchone()[0]
    if not granted:
        pytest.skip("run with IMS_TEST_API_ROLE=1 (lock_down grants for ims_api)")
    url = make_url(TEST_DATABASE_URL).set(username="ims_api").render_as_string(hide_password=False)
    out, r = run_passenger(tmp_path, url, mode="smoke")
    assert out["health"] == [200, 200, 200, 200], r.stderr[-800:]
    assert (out["login"], out["students"], out["validation"], out["dashboard"]) == (200, 200, 422, 200), out
    assert out["logout"] in (200, 204), out
    assert out["identity_checks"] >= 1
