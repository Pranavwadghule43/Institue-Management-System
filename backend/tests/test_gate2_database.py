"""Gate 2 (25 Nov 2026) / Gate 3 (26 Nov 2026): the SQL files, applied to disposable local databases only.
Least-privilege ims_api role, Data API restrictions kept, and the final Aadhaar removal (Dhruvank's 06f43d6 combined with
the Gate 2 safeguards), which replaces the 25 Nov block / delete files."""
import itertools
import re
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url

from app.models import Base
from conftest import TEST_DATABASE_URL, TRIGGER

SQL = Path(__file__).resolve().parents[1] / "sql"
PATCHES, LIMITS, LOCKDOWN = "2026-11-23_security_patches.sql", "2026-11-25_security_rate_limits.sql", "2026-11-23_lock_down_data_api.sql"
CHECK = "2026-11-23_check_data_api_access.sql"
ADJ = "2026-11-26_service_bill_adjustments.sql"
FINAL, GUARD, INVENTORY = "2026-11-26_aadhaar_final_removal.sql", "2026-11-26_aadhaar_schema_guard_OPTIONAL.sql", "2026-11-25_aadhaar_inventory_READ_ONLY.sql"
APPROVAL = "SET ims.aadhaar_deletion_approval = 'TEST-CHANGE-001'"
CLEAR = "UPDATE enquiries SET aadhaar_ciphertext = NULL, aadhaar_lookup_hash = NULL, aadhaar_last4 = NULL"
_n = itertools.count(1)


def connect(name, autocommit=True, **kw):
    u = make_url(TEST_DATABASE_URL).set(database=name, drivername="postgresql")
    return psycopg.connect(u.render_as_string(hide_password=False), autocommit=autocommit, **kw)


def run_file(name, file, before=None):
    """A fresh session per file, as in the SQL editor. Returns the rows of the last SELECT."""
    with connect(name) as c:
        if before:
            c.execute(before)
        cur = c.execute((SQL / file).read_text(encoding="utf-8"))
        rows = None
        while True:
            if cur.description:
                rows = cur.fetchall()
            if not cur.nextset():
                return rows


@contextmanager
def as_role(name, role):
    with connect(name) as c:
        c.execute(f"SET ROLE {role}")
        yield c


def refused(name, role, sql):
    with as_role(name, role) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(sql)


@pytest.fixture(scope="module")
def template():
    """Like the shared database before this work: no new table, Data API default grants, a developer role with policies."""
    name = "gate2_template"
    with connect("postgres") as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        for role in ("anon", "authenticated", "service_role", "ims_dev_test"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                c.execute(f"CREATE ROLE {role} NOLOGIN")
    with connect(name) as c:
        c.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO anon, authenticated, service_role")
        c.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO anon, authenticated, service_role")
        c.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO anon, authenticated, service_role")
    e = create_engine(make_url(TEST_DATABASE_URL).set(database=name))
    Base.metadata.create_all(e, tables=[t for t in Base.metadata.sorted_tables if t.name != "security_rate_limits"])
    e.dispose()
    with connect(name) as c:
        c.execute(TRIGGER)
        c.execute("INSERT INTO account_limits (id) VALUES (1)")
        for t in ("students", "enquiries"):
            c.execute(f"ALTER TABLE {t} ADD aadhaar_ciphertext text, ADD aadhaar_lookup_hash varchar(64), ADD aadhaar_last4 varchar(4)")
            c.execute(f"CREATE INDEX {t}_aadhaar_idx ON {t} (aadhaar_lookup_hash)")
            c.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
            c.execute(f"CREATE POLICY dev_all ON {t} FOR ALL TO ims_dev_test USING (true) WITH CHECK (true)")
            c.execute(f"GRANT SELECT, INSERT, UPDATE ON {t} TO ims_dev_test")
        c.execute("INSERT INTO courses (code, name, fee) VALUES ('C1', 'Course', 7500)")
        c.execute("""INSERT INTO enquiries (enquiry_code, student_name, mobile, aadhaar_ciphertext, aadhaar_lookup_hash, aadhaar_last4)
                     VALUES ('EQ-OLD', 'Synthetic Old', '9000000001', 'x', 'h', '0000'), ('EQ-NEW', 'Synthetic New', '9000000002', NULL, NULL, NULL)""")
    yield name
    with connect("postgres") as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def db(template):
    name = f"gate2_{next(_n)}"
    with connect("postgres") as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE {template}")
    yield name
    with connect("postgres") as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture
def locked(db):
    for f in (PATCHES, LIMITS, LOCKDOWN):
        run_file(db, f)
    return db


@pytest.fixture(scope="module")
def locked_shared(template):
    """For tests whose statement is refused, so they can share one database."""
    name = "gate2_locked"
    with connect("postgres") as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE {template}")
    for f in (PATCHES, LIMITS, LOCKDOWN):
        run_file(name, f)
    yield name
    with connect("postgres") as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


def add_enquiry(name, **over):
    row = {"enquiry_code": f"EQ-{next(_n)}", "student_name": "Synthetic", "mobile": "9000000003"} | over
    with connect(name) as c:
        c.execute(f"INSERT INTO enquiries ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})", list(row.values()))


# ----------------------------------------------------------------- ims_api: least privilege


DELETABLE = {"user_permissions", "security_rate_limits", "enquiry_course_subtypes", "student_course_subtypes", "student_installments",
             "student_payment_allocations", "service_categories", "service_job_staff", "service_bill_items"}


def rights(name, role="ims_api"):
    with connect(name) as c:
        return {t: {v for v in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                    if c.execute("SELECT has_table_privilege(%s, %s, %s)", (role, f"public.{t}", v)).fetchone()[0]}
                for (t,) in c.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()}


def test_every_model_table_is_listed_and_nothing_else_is_granted(locked):
    r = rights(locked)
    assert set(r) == set(Base.metadata.tables) and all("SELECT" in v for v in r.values())
    assert {t for t, v in r.items() if "DELETE" in v} == DELETABLE
    assert all(not v & {"TRUNCATE", "REFERENCES", "TRIGGER"} for v in r.values())
    assert r["audit_logs"] == r["login_attempts"] == r["fee_receipts"] == r["service_payments"] == {"SELECT", "INSERT"}
    assert r["backup_runs"] == {"SELECT"} and r["account_limits"] == {"SELECT"}  # UPDATE on one column only, see below


@pytest.mark.parametrize("sql", [
    "DELETE FROM users", "DELETE FROM students", "DELETE FROM student_payments", "DELETE FROM fee_receipts", "DELETE FROM service_bills",
    "DELETE FROM service_payments", "DELETE FROM expenses", "DELETE FROM customers", "DELETE FROM files", "DELETE FROM login_attempts",
    "DELETE FROM user_sessions", "DELETE FROM audit_logs", "UPDATE audit_logs SET summary = 'x'", "TRUNCATE audit_logs",
    "UPDATE users SET role = 'ADMIN'", "UPDATE users SET username = 'x'", "UPDATE account_limits SET max_staff = 4", "UPDATE account_limits SET max_admin = 1",
    "UPDATE user_sessions SET user_id = 1", "UPDATE user_sessions SET token_hash = 'x'", "UPDATE user_sessions SET expires_at = now()",
    "UPDATE login_attempts SET succeeded = true", "UPDATE fee_receipts SET receipt_code = 'x'", "UPDATE service_payments SET amount = 0",
    "UPDATE permissions SET admin_only = false", "INSERT INTO backup_runs (status) VALUES ('x')", "INSERT INTO account_limits (id) VALUES (1)",
    "CREATE TABLE public.x (id int)", "ALTER TABLE users DISABLE ROW LEVEL SECURITY", "DROP TABLE users", "ALTER TABLE users DISABLE TRIGGER ALL",
    "DROP POLICY ims_api_select ON users", "SELECT setval(pg_get_serial_sequence('public.users', 'id'), 1)", "CREATE ROLE evil",
    "SELECT * FROM pg_authid", "COPY users TO PROGRAM 'x'", "GRANT ims_api TO anon",
])
def test_ims_api_cannot(locked_shared, sql):
    refused(locked_shared, "ims_api", sql)


def test_ims_api_can_do_what_the_api_does(locked):
    with as_role(locked, "ims_api") as c:
        uid = c.execute("INSERT INTO users (username, full_name, role) VALUES ('staff1', 'S', 'STAFF') RETURNING id").fetchone()[0]  # account-cap trigger locks account_limits
        c.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (uid,))
        c.execute("UPDATE users SET failed_attempts = 1, updated_at = now() WHERE id = %s", (uid,))
        c.execute("INSERT INTO audit_logs (action, entity_type) VALUES ('X', 'Test')")
        c.execute("INSERT INTO enquiries (enquiry_code, student_name, mobile) VALUES ('EQ-9', 'S', '9000000009')")
        assert c.execute("SELECT count(*) FROM enquiries").fetchone()[0] == 3
        c.execute("INSERT INTO security_rate_limits VALUES ('b', 'k', now(), 1) ON CONFLICT (bucket, key_hash) DO UPDATE SET hits = security_rate_limits.hits + 1, window_start = now()")
        c.execute("DELETE FROM security_rate_limits")


def test_account_cap_still_holds_for_ims_api(locked):
    with as_role(locked, "ims_api") as c:
        for i in range(4):
            c.execute("INSERT INTO users (username, full_name, role) VALUES (%s, 'S', 'STAFF')", (f"s{i}",))
        with pytest.raises(psycopg.errors.CheckViolation, match="IMS_ACCOUNT_LIMIT_REACHED"):
            c.execute("INSERT INTO users (username, full_name, role) VALUES ('s5', 'S', 'STAFF')")


def test_no_function_execute_and_triggers_still_fire(locked):
    with connect(locked) as c:
        for role in ("ims_api", "anon", "authenticated"):
            assert c.execute("""SELECT p.proname FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.proname LIKE 'ims\\_%%'
                                 AND has_function_privilege(%s, p.oid, 'EXECUTE')""", (role,)).fetchall() == []
        assert c.execute("""SELECT count(*) FROM pg_proc p, aclexplode(p.proacl) a WHERE p.pronamespace = 'public'::regnamespace
                             AND a.grantee = 'ims_api'::regrole""").fetchone()[0] == 0  # no function grant of any kind


def test_web_roles_and_developer_role(locked):
    for role in ("anon", "authenticated"):
        assert not any(rights(locked, role).values())
        refused(locked, role, "SELECT * FROM students")
        refused(locked, role, "SELECT nextval(pg_get_serial_sequence('public.students', 'id'))")
    with as_role(locked, "ims_dev_test") as c:  # existing developer access is not changed
        assert c.execute("SELECT count(*) FROM enquiries").fetchone()[0] == 2
    assert rights(locked, "ims_dev_test")["students"] == {"SELECT", "INSERT", "UPDATE"}
    with connect(locked) as c:
        assert c.execute("SELECT count(*) FROM pg_policies WHERE policyname = 'dev_all'").fetchone()[0] == 2
    assert [r for r in run_file(locked, CHECK) if r[0][0] in "123"] == []


def test_new_tables_are_not_exposed_afterwards(locked):
    with connect(locked) as c:
        c.execute("CREATE TABLE public.later (id int)")
    r = rights(locked, "anon")["later"] | rights(locked, "authenticated")["later"] | rights(locked)["later"]
    assert r == set()


def test_previous_restrictions_are_never_widened(db):
    """What a web role could not do before, it can't do after; a table that was closed (WhatsApp deliveries) stays closed."""
    run_file(db, PATCHES)
    run_file(db, LIMITS)
    before = {role: rights(db, role) for role in ("anon", "authenticated", "service_role")}
    run_file(db, LOCKDOWN)
    for role, old in before.items():
        new = rights(db, role)
        assert all(new[t] <= old[t] for t in new), role
    assert rights(db, "service_role")["security_rate_limits"] == set()


def test_lock_down_runs_twice_and_narrows_the_first_broad_version(db):
    run_file(db, PATCHES)
    run_file(db, LIMITS)
    with connect(db) as c:
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'ims_api'").fetchone():
            c.execute("CREATE ROLE ims_api NOLOGIN NOINHERIT")
        c.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO ims_api")
        c.execute("GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO ims_api")
        c.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO ims_api")
        c.execute("CREATE POLICY ims_api_rw ON users FOR ALL TO ims_api USING (true) WITH CHECK (true)")
    for _ in range(2):
        run_file(db, LOCKDOWN)
    assert {t for t, v in rights(db).items() if "DELETE" in v} == DELETABLE
    with connect(db) as c:
        assert c.execute("SELECT count(*) FROM pg_policies WHERE policyname IN ('ims_api_rw', 'ims_api_read', 'ims_api_append')").fetchone()[0] == 0
    refused(db, "ims_api", "SELECT nextval(pg_get_serial_sequence('public.users', 'id'))")


def test_lock_down_needs_the_earlier_migrations_and_changes_nothing_without_them(db):
    run_file(db, PATCHES)
    with pytest.raises(psycopg.errors.RaiseException, match="missing tables: security_rate_limits"):
        run_file(db, LOCKDOWN)
    assert "SELECT" in rights(db, "anon")["students"]  # rolled back as a whole


@pytest.mark.parametrize("setup, finding", [
    ("CREATE POLICY open_all ON students FOR SELECT TO public USING (true)", "a policy lets a web role or everyone into students"),
    ("GRANT service_role TO ims_api", "ims_api is a member of service_role"),
    ("ALTER ROLE ims_api BYPASSRLS", "role attribute it must not have"),
    ("CREATE VIEW peek AS SELECT * FROM students; GRANT SELECT ON peek TO ims_dev_test; GRANT CREATE ON SCHEMA public TO PUBLIC", "can create objects in public"),
])
def test_self_check_rolls_back(locked, setup, finding):
    with connect(locked) as c:
        c.execute(setup)
    try:
        with pytest.raises(psycopg.errors.RaiseException, match=finding):
            run_file(locked, LOCKDOWN)
    finally:
        with connect(locked) as c:  # roles are shared by every database of the throwaway server
            c.execute("REVOKE service_role FROM ims_api")
            c.execute("ALTER ROLE ims_api NOBYPASSRLS")


def test_serial_columns_get_usage_on_their_own_sequence_only(db):
    run_file(db, PATCHES)
    run_file(db, LIMITS)
    with connect(db) as c:
        c.execute("ALTER TABLE expenses ALTER id DROP IDENTITY; CREATE SEQUENCE expenses_serial OWNED BY expenses.id; ALTER TABLE expenses ALTER id SET DEFAULT nextval('expenses_serial')")
        c.execute("CREATE SEQUENCE unrelated")
    run_file(db, LOCKDOWN)
    with connect(db) as c:
        def has(seq, right):
            return c.execute("SELECT has_sequence_privilege('ims_api', %s, %s)", (seq, right)).fetchone()[0]
        assert has("expenses_serial", "USAGE") and not has("expenses_serial", "UPDATE") and not has("unrelated", "USAGE")


def test_rate_limit_migration_runs_twice_and_is_closed(db):
    run_file(db, LIMITS)
    assert run_file(db, LIMITS) == [("security_rate_limits", True)]
    for role in ("anon", "authenticated", "service_role"):
        assert rights(db, role)["security_rate_limits"] == set()


# ----------------------------------------------------------------- final Aadhaar removal (Gate 3)


def aadhaar_triggers(name):
    with connect(name) as c:
        return {r for r in c.execute("SELECT tgname, tgrelid::regclass::text FROM pg_trigger WHERE tgname LIKE 'ims\\_refuse%'").fetchall()}


def aadhaar_columns(name):
    with connect(name) as c:
        return c.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name ~ 'aadhaar'").fetchall()


def snapshot(name):
    """Everything the removal must leave alone: rows (minus the Aadhaar columns), indexes, constraints, audit count."""
    with connect(name) as c:
        return [c.execute(q).fetchall() for q in (
            "SELECT id, enquiry_code, student_name, mobile FROM enquiries ORDER BY id",
            "SELECT id, full_name FROM students ORDER BY id",
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexdef !~ 'aadhaar' ORDER BY 1",
            "SELECT conname FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1",
            "SELECT count(*) FROM audit_logs WHERE action <> 'AADHAAR_COLUMNS_DROPPED'")]


def assert_tables_usable(name):
    add_enquiry(name)
    with connect(name) as c:
        c.execute("UPDATE enquiries SET student_name = 'Edited' WHERE enquiry_code = 'EQ-NEW'")
        c.execute("UPDATE enquiries SET student_name = 'Edited' WHERE enquiry_code = 'EQ-OLD'")
        slot = c.execute("INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, 'A', '08:00', '09:00', 'Mon', 5 FROM courses RETURNING id").fetchone()[0]
        c.execute("""INSERT INTO students (student_code, enquiry_id, full_name, guardian_name, dob, mobile, address, course_id, time_slot_id, admission_date, agreed_fee, net_fee)
                     SELECT %s, e.id, 'S', 'G', '2005-01-01', '9000000004', 'A', c.id, %s, '2026-11-25', 7500, 7500
                       FROM courses c, enquiries e WHERE e.enquiry_code = 'EQ-NEW'""", (f"UC-{next(_n)}", slot))
        c.execute("UPDATE students SET full_name = 'Edited'")


def cleared(name):
    with connect(name) as c:
        c.execute(CLEAR)
    return name


def dropped_audit(name):
    with connect(name) as c:
        return c.execute("SELECT after_data FROM audit_logs WHERE action = 'AADHAAR_COLUMNS_DROPPED'").fetchall()


@pytest.mark.parametrize("before", [None, "SET ims.aadhaar_deletion_approval = ''", "SET ims.aadhaar_deletion_approval = '  yes  '"])
def test_final_refuses_without_the_change_reference_and_changes_nothing(db, before):
    cleared(db)
    state = aadhaar_columns(db), aadhaar_triggers(db), snapshot(db)
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="IMS_AADHAAR_DELETION_NOT_APPROVED"):
        run_file(db, FINAL, before)
    assert (aadhaar_columns(db), aadhaar_triggers(db), snapshot(db)) == state and len(state[0]) == 6


def test_final_refuses_while_a_value_remains_and_changes_nothing(db):
    state = aadhaar_columns(db), snapshot(db)
    with pytest.raises(psycopg.errors.RaiseException, match=r"Stopped, nothing changed:(.|\n)*enquiries.aadhaar_last4 holds 1 value"):
        run_file(db, FINAL, APPROVAL)
    assert (aadhaar_columns(db), snapshot(db)) == state and dropped_audit(db) == []
    with connect(db) as c:
        assert c.execute("SELECT count(*) FROM enquiries WHERE aadhaar_last4 IS NOT NULL").fetchone()[0] == 1  # never cleared here


def test_final_drops_exactly_the_six_columns_keeps_everything_else_and_runs_twice(db):
    cleared(db)
    before = snapshot(db)
    assert run_file(db, FINAL, APPROVAL) == [("columns left", "0", "must be 0"), ("trigger", "ims_refuse_aadhaar_document", "service_job_documents"),
                                             ("trigger", "ims_refuse_aadhaar_file_name", "files")]
    assert aadhaar_columns(db) == [] and snapshot(db) == before  # rows, other indexes, constraints and audit entries kept
    with connect(db) as c:
        assert c.execute("SELECT count(*) FROM pg_indexes WHERE indexname LIKE '%aadhaar%'").fetchone()[0] == 0  # Aadhaar-only index went too
    [(entry,)] = dropped_audit(db)
    assert entry == {"columns": ["enquiries.aadhaar_ciphertext", "enquiries.aadhaar_last4", "enquiries.aadhaar_lookup_hash",
                                 "students.aadhaar_ciphertext", "students.aadhaar_last4", "students.aadhaar_lookup_hash"],
                     "change_reference": "TEST-CHANGE-001"}
    run_file(db, FINAL, APPROVAL)  # second run: nothing to drop, no second audit entry
    assert len(dropped_audit(db)) == 1 and snapshot(db) == before
    assert_tables_usable(db)


@pytest.mark.parametrize("setup, finding", [
    ("CREATE VIEW peek AS SELECT id, aadhaar_last4 FROM enquiries", "view peek"),
    ("CREATE INDEX enquiries_mobile_aadhaar ON enquiries (mobile, aadhaar_last4)", "enquiries_mobile_aadhaar"),
    ("CREATE POLICY aadhaar_peek ON enquiries FOR SELECT TO ims_dev_test USING (aadhaar_last4 IS NULL)", "aadhaar_peek"),
    ("ALTER TABLE enquiries ADD CONSTRAINT mixed CHECK (aadhaar_last4 IS NULL OR mobile <> '')", "mixed"),
    ("""CREATE FUNCTION public.reads_it() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN PERFORM NEW.aadhaar_last4; RETURN NEW; END $f$;
        CREATE TRIGGER reads_it BEFORE INSERT ON enquiries FOR EACH ROW EXECUTE FUNCTION public.reads_it()""", "trigger reads_it"),
])
def test_final_refuses_when_something_else_depends_on_the_columns(db, setup, finding):
    cleared(db)
    with connect(db) as c:
        c.execute(setup)
    state = aadhaar_columns(db), snapshot(db)
    with pytest.raises(psycopg.errors.RaiseException, match=finding):
        run_file(db, FINAL, APPROVAL)
    assert (aadhaar_columns(db), snapshot(db)) == state and dropped_audit(db) == []


OLD_GUARD = """
CREATE FUNCTION public.ims_refuse_new_aadhaar() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN
  IF NEW.aadhaar_ciphertext IS NOT NULL THEN RAISE EXCEPTION 'no'; END IF; RETURN NEW; END $f$;
CREATE TRIGGER ims_refuse_new_aadhaar BEFORE INSERT OR UPDATE ON public.students FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_new_aadhaar();
CREATE TRIGGER ims_refuse_new_aadhaar BEFORE INSERT OR UPDATE ON public.enquiries FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_new_aadhaar();
"""
DROP_COLUMNS = "".join(f"ALTER TABLE {t} DROP aadhaar_ciphertext, DROP aadhaar_lookup_hash, DROP aadhaar_last4;" for t in ("students", "enquiries"))


@pytest.mark.parametrize("columns_gone", [False, True], ids=["guard-then-final", "stale-guard-repaired"])
def test_the_25_nov_guard_trigger_is_removed_before_its_columns(db, columns_gone):
    """Databases where the 25 Nov block file (or its first version) was applied: its trigger goes first."""
    with connect(db) as c:
        c.execute(CLEAR + ";" + OLD_GUARD + (DROP_COLUMNS if columns_gone else ""))
    if columns_gone:
        with pytest.raises(psycopg.errors.UndefinedColumn):  # the defect it repairs: every insert fails
            add_enquiry(db)
    run_file(db, FINAL, APPROVAL)
    assert {t for _, t in aadhaar_triggers(db)} == {"service_job_documents", "files"}
    with connect(db) as c:
        assert c.execute("SELECT count(*) FROM pg_proc WHERE proname = 'ims_refuse_new_aadhaar'").fetchone()[0] == 0
    assert_tables_usable(db)


def test_final_with_some_columns_already_gone(db):
    cleared(db)
    with connect(db) as c:
        c.execute("ALTER TABLE enquiries DROP aadhaar_ciphertext")
    assert run_file(db, FINAL, APPROVAL)[0] == ("columns left", "0", "must be 0")
    assert aadhaar_columns(db) == [] and len(dropped_audit(db)[0][0]["columns"]) == 5
    assert_tables_usable(db)


def test_document_guard(db):
    with connect(db) as c:
        c.execute("INSERT INTO customers (customer_code, full_name, mobile) VALUES ('CU-1', 'S', '9000000005')")
        job = c.execute("INSERT INTO service_jobs (job_code, customer_id, service_date) SELECT 'SJ-1', id, '2026-11-25' FROM customers RETURNING id").fetchone()[0]
        old, _ = add_doc(c, job, "aadhaar card.pdf", "Aadhaar Card")  # uploaded before the guard
    run_file(cleared(db), FINAL, APPROVAL)
    with connect(db) as c:
        ok_doc, ok_file = add_doc(c, job, "pan.pdf", "PAN Card")
        add_doc(c, job, "udyog aadhaar.pdf", "Udyog Aadhaar")         # MSME registration: allowed
        add_doc(c, job, "UDYOG-AADHAAR certificate.pdf", None)
        for sql in ("UPDATE service_job_documents SET document_type = 'Aadhaar Card' WHERE id = %s" % ok_doc,
                    "UPDATE files SET original_name = 'my aadhar.pdf' WHERE id = %s" % ok_file,
                    "UPDATE files SET original_name = 'uidai letter.pdf' WHERE id = %s" % ok_file):
            with pytest.raises(psycopg.errors.CheckViolation, match="IMS_AADHAAR_NOT_COLLECTED"):
                c.execute(sql)
        for name, kind in (("scan.pdf", "Aadhar"), ("e-aadhaar.pdf", None), ("x.pdf", "UIDAI letter")):
            with pytest.raises(psycopg.errors.CheckViolation, match="IMS_AADHAAR_NOT_COLLECTED"):
                add_doc(c, job, name, kind)
        c.execute("UPDATE service_job_documents SET deleted_at = now() WHERE id = %s", (old,))  # hiding an old one works
        c.execute("UPDATE files SET original_name = 'aadhaar.pdf' WHERE id = %s", (c.execute(
            "INSERT INTO files (storage_key, original_name, mime_type, size_bytes) VALUES ('loose', 'a.pdf', 'application/pdf', 1) RETURNING id").fetchone()[0],))
        cat = c.execute("INSERT INTO service_categories (name) VALUES ('Government services') RETURNING id").fetchone()[0]
        for name in ("Aadhaar Update", "Aadhar Card Print", "Udyog Aadhaar registration"):  # shop service names stay allowed
            c.execute("INSERT INTO services (category_id, name, customer_price) VALUES (%s, %s, 50)", (cat, name))


def add_doc(c, job, file_name, doc_type):
    f = c.execute("INSERT INTO files (storage_key, original_name, mime_type, size_bytes) VALUES (%s, %s, 'application/pdf', 1) RETURNING id",
                  (f"k{next(_n)}", file_name)).fetchone()[0]
    return c.execute("INSERT INTO service_job_documents (job_id, file_id, document_type) VALUES (%s, %s, %s) RETURNING id, file_id", (job, f, doc_type)).fetchone()


def test_inventory_is_read_only_and_runs_before_and_after(db):
    def part2():
        return {r[0]: r[2] for r in run_file(db, INVENTORY) if r[0].startswith("2")}
    def functions():
        return {r[1]: r[2] for r in run_file(db, INVENTORY) if r[0] == "1 function"}
    def state():  # it creates one TEMPORARY helper function; nothing stored may change
        with connect(db) as c:
            return [c.execute(q).fetchall() for q in (
                "SELECT x::text FROM enquiries x ORDER BY id", "SELECT count(*) FROM audit_logs", "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace ORDER BY 1",
                "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace ORDER BY 1", "SELECT attname FROM pg_attribute WHERE attrelid = 'students'::regclass ORDER BY 1")]
    before = state()
    assert part2() == {"2 enquiries with Aadhaar": "1 of 2", "2 students with Aadhaar": "0 of 0"}
    assert state() == before
    run_file(cleared(db), FINAL, APPROVAL)
    assert set(part2().values()) == {"columns removed - none stored"}
    assert set(functions().values()) == {"safeguard (expected): refuses Aadhaar"}


@pytest.mark.parametrize("order", [[PATCHES, LIMITS, FINAL, LOCKDOWN], [PATCHES, LIMITS, LOCKDOWN, FINAL]], ids=["final-then-lockdown", "lockdown-then-final"])
def test_whole_chain_twice_then_ims_api_works(db, order):
    cleared(db)
    for f in order + order:
        run_file(db, f, APPROVAL if f == FINAL else None)
    run_file(db, LOCKDOWN)  # its self-check: no web role or ims_api may execute the new trigger functions
    assert aadhaar_columns(db) == [] and len(dropped_audit(db)) == 1
    with as_role(db, "ims_api") as c:
        c.execute("INSERT INTO enquiries (enquiry_code, student_name, mobile) VALUES ('EQ-9', 'S', '9000000009')")
        c.execute("UPDATE enquiries SET student_name = 'T' WHERE enquiry_code = 'EQ-9'")
        for sql in ("UPDATE audit_logs SET summary = 'x'", "DELETE FROM audit_logs", "ALTER TABLE students ADD aadhaar_last4 text",
                    "DROP TRIGGER ims_refuse_aadhaar_document ON service_job_documents", "SELECT public.ims_refuse_aadhaar_document()"):
            with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.FeatureNotSupported)):
                c.execute(sql)
    assert_tables_usable(db)


def test_ims_api_cannot_run_the_removal(locked):
    cleared(locked)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run_file(locked, FINAL, APPROVAL + "; SET ROLE ims_api")
    assert len(aadhaar_columns(locked)) == 6


def test_optional_schema_guard_only_blocks_aadhaar_columns_in_public(db):
    run_file(cleared(db), FINAL, APPROVAL)
    with connect(db) as c:
        c.execute("CREATE ROLE gate3_plain NOLOGIN") if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'gate3_plain'").fetchone() else None
        c.execute("GRANT CREATE ON SCHEMA public TO gate3_plain")
    run_file(db, GUARD, "SET ROLE gate3_plain")  # a role without the right: a notice, no event trigger
    with connect(db) as c:
        assert c.execute("SELECT count(*) FROM pg_event_trigger").fetchone()[0] == 0
        c.execute("REVOKE CREATE ON SCHEMA public FROM gate3_plain")
        c.execute("DROP FUNCTION public.ims_refuse_aadhaar_columns()")
    run_file(db, GUARD)  # the owner (superuser here; postgres on Supabase)
    with connect(db) as c:
        assert c.execute("SELECT evtname FROM pg_event_trigger").fetchall() == [("ims_refuse_aadhaar_columns",)]
        for sql in ("ALTER TABLE students ADD aadhaar_no text", "CREATE TABLE public.t1 (id int, uidai_ref text)",
                    "CREATE VIEW public.v1 AS SELECT 1 AS adhaar", "CREATE TABLE public.t2 AS SELECT 1 AS aadhar_x"):
            with pytest.raises(psycopg.errors.CheckViolation, match="IMS_AADHAAR_NOT_COLLECTED"):
                c.execute(sql)
        for sql in ("ALTER TABLE customers ADD udyog_aadhaar_number text", "ALTER TABLE customers ADD note2 text",
                    "CREATE INDEX ON customers (note2)", "CREATE SCHEMA other", "CREATE TABLE other.t (aadhaar text)",
                    "CREATE TABLE public.ok (id int)", "ALTER TABLE public.ok RENAME TO ok2", "CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
                    "CREATE MATERIALIZED VIEW public.mv AS SELECT 1 AS x", "COMMENT ON TABLE customers IS 'x'", "DROP TABLE public.ok2"):
            c.execute(sql)  # unrelated schema changes are not affected


# ----------------------------------------------------------------- QA-02 adjustments table (Gate 4 final)


def adj_ready(name):
    """A cancelled paid bill with a user and an audit row, so an adjustment row can be inserted."""
    with connect(name) as c:
        uid = c.execute("INSERT INTO users (username, full_name, role) VALUES ('adm', 'A', 'ADMIN') RETURNING id").fetchone()[0]
        c.execute("INSERT INTO customers (customer_code, full_name, mobile) VALUES ('CU-A', 'S', '9000000005')")
        job = c.execute("INSERT INTO service_jobs (job_code, customer_id, service_date) SELECT 'SJ-A', id, '2026-11-25' FROM customers RETURNING id").fetchone()[0]
        bill = c.execute("INSERT INTO service_bills (bill_code, job_id, customer_id, subtotal, grand_total, status) SELECT 'SB-A', %s, id, 500, 500, 'Cancelled' "
                         "FROM customers RETURNING id", (job,)).fetchone()[0]
        pay = c.execute("INSERT INTO service_payments (bill_id, amount, payment_mode) VALUES (%s, 500, 'Cash') RETURNING id", (bill,)).fetchone()[0]
        audit = c.execute("INSERT INTO audit_logs (action, entity_type) VALUES ('BILL_REFUND_RECORDED', 'Service Bill') RETURNING id").fetchone()[0]
    return {"uid": uid, "bill": bill, "pay": pay, "audit": audit}


ADJ_ROW = ("INSERT INTO service_bill_adjustments (kind, source_payment_id, source_bill_id, amount, payment_mode, reason, audit_log_id, idempotency_key, created_by) "
           "VALUES ('REFUND', %(pay)s, %(bill)s, 50, 'Cash', 'Returned to customer', %(audit)s, %(key)s, %(uid)s)")


def test_lock_down_refuses_before_the_adjustments_table_and_changes_nothing(db):
    with connect(db) as c:
        c.execute("DROP TABLE IF EXISTS service_bill_adjustments")
    for f in (PATCHES, LIMITS):
        run_file(db, f)
    with pytest.raises(psycopg.errors.RaiseException, match="missing tables: service_bill_adjustments"):
        run_file(db, LOCKDOWN)
    assert "SELECT" in rights(db, "anon")["students"]  # rolled back as a whole


@pytest.mark.parametrize("repeat", [1, 2], ids=["once", "twice"])
def test_adjustments_migration_in_the_release_chain(db, repeat):
    with connect(db) as c:
        c.execute(CLEAR)
        c.execute("DROP TABLE IF EXISTS service_bill_adjustments")  # the template comes from the models; build it from the SQL file
    for _ in range(repeat):
        for f in (PATCHES, LIMITS, FINAL, ADJ, LOCKDOWN):
            run_file(db, f, APPROVAL if f == FINAL else None)
    run_file(db, ADJ)  # re-applying it after lock_down keeps the same narrow rights
    assert rights(db)["service_bill_adjustments"] == {"SELECT", "INSERT"}
    for role in ("anon", "authenticated", "ims_dev_test"):
        assert rights(db, role)["service_bill_adjustments"] == set()
    with connect(db) as c:
        assert c.execute("SELECT relrowsecurity FROM pg_class WHERE oid = 'service_bill_adjustments'::regclass").fetchone()[0]
        assert c.execute("SELECT count(*) FROM pg_policies WHERE tablename = 'service_bill_adjustments' AND 'ims_api' = ANY (roles)").fetchone()[0] == 2
    assert [r for r in run_file(db, CHECK) if r[0][0] in "123"] == []
    ids = adj_ready(db)
    with as_role(db, "ims_api") as c:
        c.execute(ADJ_ROW, ids | {"key": "k-1"})
        assert c.execute("SELECT count(*) FROM service_bill_adjustments").fetchone()[0] == 1
        for sql in ("UPDATE service_bill_adjustments SET amount = 1", "DELETE FROM service_bill_adjustments", "TRUNCATE service_bill_adjustments"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(sql)
    with connect(db) as c:  # append-only even for the owner
        for sql in ("UPDATE service_bill_adjustments SET amount = 1", "DELETE FROM service_bill_adjustments"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="IMS_ADJUSTMENT_APPEND_ONLY"):
                c.execute(sql)


@pytest.mark.parametrize("bad, err", [
    ({"amount": 0}, "amount_check"), ({"reason": "  no "}, "reason_check"), ({"kind": "CARRY_OVER"}, "shape_check"),
    ({"kind": "GIFT"}, "kind_check"), ({"payment_mode": None}, "shape_check"),
])
def test_adjustment_constraints(db, bad, err):
    with connect(db) as c:
        c.execute("DROP TABLE IF EXISTS service_bill_adjustments")
    run_file(db, ADJ)
    ids = adj_ready(db)
    row = {"kind": "REFUND", "amount": 50, "reason": "Returned to customer", "payment_mode": "Cash"} | bad
    with connect(db) as c, pytest.raises(psycopg.errors.CheckViolation, match=err):
        c.execute("INSERT INTO service_bill_adjustments (kind, source_payment_id, source_bill_id, amount, payment_mode, reason, audit_log_id, "
                  "idempotency_key, created_by) VALUES (%(kind)s, %(pay)s, %(bill)s, %(amount)s, %(payment_mode)s, %(reason)s, %(audit)s, 'k', %(uid)s)", ids | row)
    with connect(db) as c:
        c.execute(ADJ_ROW, ids | {"key": "dup"})
        with pytest.raises(psycopg.errors.UniqueViolation):
            c.execute(ADJ_ROW, ids | {"key": "dup"})


def test_the_role_list_needs_no_password_or_secret_in_the_file():
    text = (SQL / LOCKDOWN).read_text(encoding="utf-8")
    assert not re.search(r"PASSWORD '(?!<)", text) and "GRANT EXECUTE" not in text and "GRANT ALL" not in text
