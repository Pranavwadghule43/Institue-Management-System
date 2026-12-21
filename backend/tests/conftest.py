"""Tests run against a throwaway local PostgreSQL (pgserver), never the shared Supabase database.

The schema is built from app.models plus the account-limit trigger copied from the live DB.
IMS_TEST_API_ROLE=1 runs every API request as the limited ims_api role of sql/2026-11-23_lock_down_data_api.sql, so the
whole suite proves that role has the rights the API needs.
IMS_TEST_PG_BIN=<folder with initdb, pg_ctl, pg_dump> (Gate 3) runs the throwaway servers with THOSE binaries instead of the
PostgreSQL 16 that ships with pgserver, e.g. PostgreSQL 17 like Supabase. The folder goes first on PATH, so backup_db.py
uses the same pg_dump. Data folders stay in _local/tmp and are removed afterwards.
"""
import os
import tempfile
from pathlib import Path

import logging

# Everything the tests write stays in the project's git-ignored _local/tmp (also from a worktree under _local).
_here = Path(__file__).resolve()
LOCAL_TMP = next((p for p in _here.parents if p.name == "_local"), _here.parents[2] / "_local") / "tmp"
LOCAL_TMP.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = os.environ["TMP"] = os.environ["TEMP"] = os.environ["TMPDIR"] = str(LOCAL_TMP)

import atexit
import shutil
import socket
import subprocess

import pgserver
from cryptography.fernet import Fernet

logging.getLogger("pgserver").setLevel(logging.WARNING)
PG_BIN = os.environ.get("IMS_TEST_PG_BIN")
if PG_BIN:
    os.environ["PATH"] = PG_BIN + os.pathsep + os.environ["PATH"]


def start_server(prefix: str) -> tuple[str, callable]:
    """A throwaway PostgreSQL server on 127.0.0.1: (libpq URL, cleanup). pgserver's unless IMS_TEST_PG_BIN is set."""
    if not PG_BIN:
        srv = pgserver.get_server(tempfile.mkdtemp(prefix=prefix), cleanup_mode="delete")
        return srv.get_uri(), srv.cleanup
    home = Path(tempfile.mkdtemp(prefix=prefix))
    data, exe = home / "data", (lambda n: str(Path(PG_BIN) / n))
    subprocess.run([exe("initdb"), "-D", str(data), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C"],
                   check=True, capture_output=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    subprocess.run([exe("pg_ctl"), "-D", str(data), "-l", str(home / "server.log"), "-w", "-t", "60", "start",
                    "-o", f"-p {port} -c listen_addresses=127.0.0.1"], check=True, timeout=120,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # no pipe: the server keeps it open
    done = []

    def cleanup():
        if not done:
            done.append(1)
            subprocess.run([exe("pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "stop"], capture_output=True)
            shutil.rmtree(home, ignore_errors=True)
    atexit.register(cleanup)
    return f"postgresql://postgres@127.0.0.1:{port}/postgres", cleanup


_uri, _stop = start_server("ims-pg-")
TEST_DATABASE_URL = _uri.replace("postgresql://", "postgresql+psycopg://", 1)
# Gate 5A T1/T3: the suites read no settings file at all (never a developer's backend/.env), can never be authorized for a
# remote database, and refuse a non-local test database before anything connects.
os.environ["IMS_ENV_FILE"] = "none"
os.environ.pop("IMS_LIVE_DB_AUTHORIZED", None)
for _var in ("PGHOST", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"):
    os.environ.pop(_var, None)
from app.db_target import require_target  # noqa: E402  (pure module: imports no settings)

require_target(TEST_DATABASE_URL, "test database")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["DATA_ENC_KEY"] = Fernet.generate_key().decode()  # documents (25 Nov: renamed from AADHAAR_ENC_KEY)
# Fast password hashes for the test suites (production refuses less than 131072).
os.environ.setdefault("PASSWORD_HASH_N", "16384")
# The web addresses the tests call from, so a developer's own backend/.env can't change the results.
os.environ["FRONTEND_ORIGIN"] = "http://127.0.0.1:5173,http://localhost:5173"
os.environ["FILE_STORAGE_ROOT"] = tempfile.mkdtemp(prefix="ims-files-")

import itertools  # noqa: E402
from datetime import date, timedelta  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app import cli  # noqa: E402
from app.common import today  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base, SecurityRateLimit, User, UserPermission, WhatsAppDocumentDelivery  # noqa: E402
from app.routers.admin import ensure_permission_catalog  # noqa: E402
from app.security import hash_password  # noqa: E402

TRIGGER = """
CREATE OR REPLACE FUNCTION public.ims_enforce_user_account_limit() RETURNS trigger LANGUAGE plpgsql SET search_path TO 'public' AS $f$
DECLARE n integer; lim integer;
BEGIN
  PERFORM 1 FROM public.account_limits WHERE id=1 FOR UPDATE;
  IF NEW.role='ADMIN' THEN SELECT max_admin INTO lim FROM public.account_limits WHERE id=1;
  ELSE SELECT max_staff INTO lim FROM public.account_limits WHERE id=1; END IF;
  SELECT count(*) INTO n FROM public.users WHERE role=NEW.role AND deleted_at IS NULL AND id IS DISTINCT FROM NEW.id;
  IF n>=lim THEN RAISE EXCEPTION 'IMS_ACCOUNT_LIMIT_REACHED role=% maximum=%',NEW.role,lim USING ERRCODE='check_violation'; END IF;
  RETURN NEW;
END $f$;
CREATE TRIGGER ims_account_cap_before_insert BEFORE INSERT ON public.users FOR EACH ROW EXECUTE FUNCTION ims_enforce_user_account_limit();
CREATE TRIGGER ims_account_cap_before_role_update BEFORE UPDATE OF role ON public.users FOR EACH ROW
  WHEN (((old.role)::text IS DISTINCT FROM (new.role)::text)) EXECUTE FUNCTION ims_enforce_user_account_limit();
"""

if engine.url != make_url(TEST_DATABASE_URL):
    raise RuntimeError("IMS test fixtures require their disposable local database.")

Base.metadata.create_all(engine, tables=[table for table in Base.metadata.sorted_tables if table not in (WhatsAppDocumentDelivery.__table__, SecurityRateLimit.__table__)])
with engine.begin() as c:
    c.execute(text(TRIGGER))
    c.exec_driver_sql("CREATE ROLE anon NOLOGIN; CREATE ROLE authenticated NOLOGIN; CREATE ROLE service_role NOLOGIN")
    c.exec_driver_sql("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE ON TABLES TO anon, authenticated, service_role")
with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
    API_ROLE = os.environ.get("IMS_TEST_API_ROLE") == "1"
    if API_ROLE and c.exec_driver_sql("SHOW server_version_num").scalar() < "150000":
        # PostgreSQL 13/14 (cPanel): PUBLIC may CREATE in schema public, which lock_down refuses. Production needs the
        # hosting provider's fix (sql/fresh-init/05_database_access.sql); here the superuser test owner applies it.
        c.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    for name in ["2026-11-19_whatsapp_document_deliveries.sql", "2026-11-25_security_rate_limits.sql"] + ["2026-11-26_aadhaar_final_removal.sql", "2026-11-23_lock_down_data_api.sql"] * API_ROLE:
        migration = Path(__file__).resolve().parents[1] / "sql" / name
        if "aadhaar_final_removal" in name:
            c.exec_driver_sql("SET ims.aadhaar_deletion_approval = 'TEST-CHANGE-001'")
        c.exec_driver_sql(migration.read_text(encoding="utf-8"), execution_options={"no_parameters": True})

if API_ROLE:
    from sqlalchemy import event  # noqa: E402

    from app.timing import current_timing  # noqa: E402

    @event.listens_for(engine, "checkout")
    def _as_api_role(dbapi_connection, record, proxy):
        """Connections taken inside an API request act as ims_api; the fixtures' own stay the owner."""
        with dbapi_connection.cursor() as cur:
            cur.execute("SET ROLE ims_api" if current_timing.get() else "RESET ROLE")
        dbapi_connection.commit()

TABLES = ", ".join(t.name for t in Base.metadata.sorted_tables)
PASSWORD = "secret-pass-1"


@pytest.fixture(autouse=True)
def fresh_db():
    from app import ratelimit
    ratelimit.reset()  # user ids restart in every test, so per-user request counts must too
    with engine.begin() as c:
        c.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        c.execute(text("INSERT INTO account_limits (id) VALUES (1)"))
        c.execute(text("INSERT INTO institute_settings (id, name, address, phone) VALUES (1, 'Updaate Computers', 'Main Road', '+91 90000 00000')"))
    with SessionLocal() as db:
        cli.seed(db)
        db.add(User(username="admin", full_name="Rakesh Verma", role="ADMIN", password_hash=hash_password(PASSWORD), is_active=True))
        db.commit()
    yield


class Api:
    """TestClient wrapper that prefixes /api/v1 and sends the bearer token."""

    def __init__(self, client: TestClient, token: str | None = None):
        self.c, self.token = client, token

    def __getattr__(self, method):
        def call(path, **kw):
            headers = kw.pop("headers", {})
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            return self.c.request(method.upper(), "/api/v1" + path, headers=headers, **kw)
        return call


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def login(client, username, password=PASSWORD) -> Api:
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return Api(client, r.json()["token"])


@pytest.fixture
def admin(client) -> Api:
    return login(client, "admin")


_seq = itertools.count(1)


@pytest.fixture
def make_staff(client):
    def make(perms=(), username=None) -> Api:
        username = username or f"staff{next(_seq)}"
        with SessionLocal() as db:
            u = User(username=username, full_name=username.title(), role="STAFF", password_hash=hash_password(PASSWORD), is_active=True)
            db.add(u)
            db.flush()
            ids = ensure_permission_catalog(db)
            for p in perms:
                db.add(UserPermission(user_id=u.id, permission_id=ids[p]))
            db.commit()
        return login(client, username)
    return make


# ----------------------------------------------------------------- data builders


def ok(r, status=200):
    assert r.status_code == status, f"{r.status_code}: {r.text}"
    return r.json()


@pytest.fixture
def course(admin):
    c = ok(admin.post("/courses", json={"code": "dca", "name": "Diploma in Computer Applications", "duration_months": 6, "fee": "7500"}), 201)
    slot = ok(admin.post("/time-slots", json={"course_id": c["id"], "name": "DCA Morning A", "start_time": "08:00", "end_time": "09:30",
                                              "days": "Mon - Sat", "faculty": "Neha Gupta", "capacity": 30}), 201)  # Module 04: a full batch refuses students
    return c | {"slot": slot}


def admission_body(course, **over):
    body = {"full_name": "Aarav Sharma", "guardian_name": "Ramesh Sharma", "dob": "2005-04-10", "gender": "Male", "mobile": "9876543210",
            "address": "12 Civil Lines", "course_id": course["id"], "time_slot_id": course["slot"]["id"], "discount": "0", "paid_now": "500",
            "payment_mode": "Cash", "installment_count": 8, "first_due_date": (today() + timedelta(days=30)).isoformat()}
    return body | over


@pytest.fixture
def enquiry(admin, course):
    return ok(admin.post("/enquiries", json={"student_name": "Aarav Sharma", "mobile": "98765 43210", "course_id": course["id"]}), 201)


@pytest.fixture
def student(admin, course, enquiry):
    return ok(admin.post(f"/enquiries/{enquiry['code']}/convert", json=admission_body(course)), 201)


@pytest.fixture
def catalog(admin):
    cat = ok(admin.post("/service-categories", json={"name": "Identity Documents"}), 201)
    pan = ok(admin.post("/services", json={"name": "PAN Card - New", "category_id": cat["id"], "price": "250"}), 201)
    prn = ok(admin.post("/services", json={"name": "B/W Print (per page)", "category_id": cat["id"], "price": "3"}), 201)
    cust = ok(admin.post("/customers", json={"full_name": "Sunita Devi", "mobile": "9811022334"}), 201)
    return {"cat": cat, "pan": pan, "print": prn, "customer": cust}


@pytest.fixture
def job(admin, catalog):
    return ok(admin.post("/service-jobs", json={"customer_code": catalog["customer"]["code"], "service_ids": [catalog["pan"]["id"]],
                                                "due_date": (today() + timedelta(days=7)).isoformat()}), 201)


YEAR = date.today().year
