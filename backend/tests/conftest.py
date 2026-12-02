"""Tests run against a throwaway local PostgreSQL, never the shared Supabase database or the VPS database.

By default that is pgserver (Python 3.12 and older; it bundles PostgreSQL 16). On Python 3.13+, or to test on another
PostgreSQL version (e.g. 18), point IMS_TEST_DATABASE_URL at an EMPTY database whose name starts with "ims_test":
    IMS_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/ims_test
The tests drop and recreate every table in it.

The schema is built from app.models plus the account-limit trigger copied from the live DB.
"""
import os
import tempfile

import logging

from cryptography.fernet import Fernet

if os.environ.get("IMS_TEST_DATABASE_URL"):
    from sqlalchemy.engine import make_url as _url
    TEST_DATABASE_URL = os.environ["IMS_TEST_DATABASE_URL"]
    if not (_url(TEST_DATABASE_URL).database or "").startswith("ims_test"):
        raise RuntimeError("IMS_TEST_DATABASE_URL must name a disposable database starting with 'ims_test'.")
else:
    import pgserver
    logging.getLogger("pgserver").setLevel(logging.WARNING)
    _srv = pgserver.get_server(tempfile.mkdtemp(prefix="ims-pg-"), cleanup_mode="delete")
    TEST_DATABASE_URL = _srv.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["DATA_ENC_KEY"] = Fernet.generate_key().decode()  # documents (25 Nov: renamed from AADHAAR_ENC_KEY)
# Fast password hashes for the test suites (production refuses less than 131072).
os.environ.setdefault("PASSWORD_HASH_N", "16384")
# The web addresses the tests call from, so a developer's own backend/.env can't change the results.
os.environ["FRONTEND_ORIGIN"] = "http://127.0.0.1:5173,http://localhost:5173"
os.environ["FILE_STORAGE_ROOT"] = tempfile.mkdtemp(prefix="ims-files-")
# Never send real email from the tests, whatever a developer's backend/.env holds (tests fake the SMTP server).
os.environ["SMTP_USERNAME"] = ""
os.environ["SMTP_PASSWORD"] = ""
os.environ["APP_PUBLIC_URL"] = ""

import itertools  # noqa: E402
from datetime import date, timedelta  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app import cli  # noqa: E402
from app.common import today  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base, User, UserPermission, WhatsAppDocumentDelivery  # noqa: E402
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
    raise RuntimeError("IMS test fixtures require their disposable test database.")

with engine.begin() as c:  # start from an empty schema (a reused ims_test database keeps tables from the last run)
    c.exec_driver_sql("DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO public")
Base.metadata.create_all(engine, tables=[table for table in Base.metadata.sorted_tables if table is not WhatsAppDocumentDelivery.__table__])
with engine.begin() as c:
    c.execute(text(TRIGGER))
    c.exec_driver_sql("DO $r$ BEGIN "
                      "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN CREATE ROLE anon NOLOGIN; END IF; "
                      "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF; "
                      "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN CREATE ROLE service_role NOLOGIN; END IF; "
                      "END $r$")
    c.exec_driver_sql("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE ON TABLES TO anon, authenticated, service_role")
with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
    migration = Path(__file__).resolve().parents[1] / "sql" / "2026-11-19_whatsapp_document_deliveries.sql"
    c.exec_driver_sql(migration.read_text(encoding="utf-8"), execution_options={"no_parameters": True})

TABLES = ", ".join(t.name for t in Base.metadata.sorted_tables)
PASSWORD = "secret-pass-1"


@pytest.fixture(autouse=True)
def fresh_db():
    from app import password_reset, ratelimit
    ratelimit.reset()
    password_reset.reset_limits()  # user ids restart in every test, so per-user request counts must too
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
                                              "days": "Mon - Sat", "faculty": "Neha Gupta", "capacity": 2}), 201)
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
