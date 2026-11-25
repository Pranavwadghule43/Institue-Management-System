"""Gate 2 (25 Nov 2026): the SQL files, applied to disposable local databases only.
Least-privilege ims_api role, Data API restrictions kept, and Aadhaar migrations that are safe in any order."""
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
BLOCK, DELETE, INVENTORY = "2026-11-25_aadhaar_block_new_values.sql", "2026-11-25_aadhaar_DELETE_requires_approval.sql", "2026-11-25_aadhaar_inventory_READ_ONLY.sql"
APPROVAL = "SET ims.aadhaar_deletion_approval = 'TEST-APPROVAL-001'"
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


# ----------------------------------------------------------------- Aadhaar migrations: any order


def aadhaar_triggers(name):
    with connect(name) as c:
        return {r for r in c.execute("SELECT tgname, tgrelid::regclass::text FROM pg_trigger WHERE tgname LIKE 'ims\\_refuse%'").fetchall()}


def aadhaar_columns(name):
    with connect(name) as c:
        return c.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name ~ 'aadhaar'").fetchall()


def assert_tables_usable(name):
    add_enquiry(name)
    with connect(name) as c:
        c.execute("UPDATE enquiries SET student_name = 'Edited' WHERE enquiry_code = 'EQ-NEW'")
        c.execute("UPDATE enquiries SET student_name = 'Edited' WHERE enquiry_code = 'EQ-OLD'")
        slot = c.execute("INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, 'A', '08:00', '09:00', 'Mon', 5 FROM courses RETURNING id").fetchone()[0]
        c.execute("""INSERT INTO students (student_code, enquiry_id, full_name, guardian_name, dob, mobile, address, course_id, time_slot_id, admission_date, agreed_fee, net_fee)
                     SELECT 'UC-1', e.id, 'S', 'G', '2005-01-01', '9000000004', 'A', c.id, %s, '2026-11-25', 7500, 7500
                       FROM courses c, enquiries e WHERE e.enquiry_code = 'EQ-NEW'""", (slot,))
        c.execute("UPDATE students SET full_name = 'Edited'")


def test_guard_refuses_new_values_only(db):
    run_file(db, BLOCK)
    assert {t for _, t in aadhaar_triggers(db)} == {"students", "enquiries", "service_job_documents", "files"}
    with pytest.raises(psycopg.errors.CheckViolation, match="IMS_AADHAAR_NOT_COLLECTED"):
        add_enquiry(db, aadhaar_last4="1111")
    with connect(db) as c:
        for col in ("aadhaar_ciphertext", "aadhaar_lookup_hash", "aadhaar_last4"):
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute(f"UPDATE enquiries SET {col} = 'zz' WHERE enquiry_code = 'EQ-OLD'")
        c.execute("UPDATE enquiries SET student_name = 'Still editable' WHERE enquiry_code = 'EQ-OLD'")
        c.execute("UPDATE enquiries SET aadhaar_ciphertext = NULL, aadhaar_lookup_hash = NULL, aadhaar_last4 = NULL WHERE enquiry_code = 'EQ-OLD'")
    assert_tables_usable(db)


@pytest.mark.parametrize("before", [None, "SET ims.aadhaar_deletion_approval = ''", "SET ims.aadhaar_deletion_approval = '  yes  '"])
def test_deletion_refuses_without_approval_and_changes_nothing(db, before):
    run_file(db, BLOCK)
    state = aadhaar_columns(db), aadhaar_triggers(db)
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="IMS_AADHAAR_DELETION_NOT_APPROVED"):
        run_file(db, DELETE, before)
    assert (aadhaar_columns(db), aadhaar_triggers(db)) == state and len(state[0]) == 6
    with connect(db) as c:
        assert c.execute("SELECT count(*) FROM enquiries WHERE aadhaar_last4 IS NOT NULL").fetchone()[0] == 1


@pytest.mark.parametrize("order", [
    [BLOCK, DELETE], [DELETE, BLOCK], [BLOCK, DELETE, BLOCK], [BLOCK, BLOCK, DELETE, DELETE, BLOCK, BLOCK], [DELETE, DELETE, BLOCK, DELETE],
], ids=lambda o: "-".join("block" if f == BLOCK else "delete" for f in o))
def test_any_order_leaves_working_tables(db, order):
    run_file(db, PATCHES)
    removed = [run_file(db, f, APPROVAL if f == DELETE else None) for f in order]
    assert [(0, 1, 0)] in removed  # the one synthetic enquiry value
    assert aadhaar_columns(db) == []
    assert {t for _, t in aadhaar_triggers(db)} <= {"service_job_documents", "files"}  # none on tables without the columns
    assert_tables_usable(db)
    with connect(db) as c:
        assert c.execute("SELECT count(*), max(after_data ->> 'approval') FROM audit_logs WHERE action = 'AADHAAR_DATA_DELETED'").fetchone() == (1, "TEST-APPROVAL-001")
        assert c.execute("SELECT count(*) FROM pg_proc WHERE proname = 'ims_refuse_new_aadhaar'").fetchone()[0] == 0


OLD_GUARD = """
CREATE FUNCTION public.ims_refuse_new_aadhaar() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN
  IF NEW.aadhaar_ciphertext IS NOT NULL THEN RAISE EXCEPTION 'no'; END IF; RETURN NEW; END $f$;
CREATE TRIGGER ims_refuse_new_aadhaar BEFORE INSERT OR UPDATE ON public.students FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_new_aadhaar();
CREATE TRIGGER ims_refuse_new_aadhaar BEFORE INSERT OR UPDATE ON public.enquiries FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_new_aadhaar();
"""
DROP_COLUMNS = "".join(f"ALTER TABLE {t} DROP aadhaar_ciphertext, DROP aadhaar_lookup_hash, DROP aadhaar_last4;" for t in ("students", "enquiries"))


@pytest.mark.parametrize("fix", [BLOCK, DELETE])
def test_a_stale_trigger_of_the_first_version_is_repaired(db, fix):
    with connect(db) as c:
        c.execute(OLD_GUARD + DROP_COLUMNS)
    with pytest.raises(psycopg.errors.UndefinedColumn):  # the defect: every insert fails
        add_enquiry(db)
    run_file(db, fix, APPROVAL)
    assert_tables_usable(db)


def test_the_guard_survives_columns_dropped_by_hand(db):
    run_file(db, BLOCK)
    with connect(db) as c:
        c.execute(DROP_COLUMNS)
    assert_tables_usable(db)  # trigger still there, names no column
    run_file(db, BLOCK)
    assert not any(t in ("students", "enquiries") for _, t in aadhaar_triggers(db))


def test_deletion_with_some_columns_already_gone(db):
    run_file(db, BLOCK)
    with connect(db) as c:
        c.execute("ALTER TABLE enquiries DROP aadhaar_ciphertext")
    assert run_file(db, DELETE, APPROVAL) == [(0, 1, 0)]
    assert aadhaar_columns(db) == []
    assert_tables_usable(db)


def test_document_guard(db):
    with connect(db) as c:
        c.execute("INSERT INTO customers (customer_code, full_name, mobile) VALUES ('CU-1', 'S', '9000000005')")
        job = c.execute("INSERT INTO service_jobs (job_code, customer_id, service_date) SELECT 'SJ-1', id, '2026-11-25' FROM customers RETURNING id").fetchone()[0]
        old, _ = add_doc(c, job, "aadhaar card.pdf", "Aadhaar Card")  # uploaded before the guard
    run_file(db, BLOCK)
    with connect(db) as c:
        job = c.execute("SELECT id FROM service_jobs").fetchone()[0]
        ok_doc, ok_file = add_doc(c, job, "pan.pdf", "PAN Card")
        add_doc(c, job, "udyog aadhaar.pdf", "Udyog Aadhaar")
        for sql in ("UPDATE service_job_documents SET document_type = 'Aadhaar Card' WHERE id = %s" % ok_doc,
                    "UPDATE files SET original_name = 'my aadhar.pdf' WHERE id = %s" % ok_file):
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute(sql)
        with pytest.raises(psycopg.errors.CheckViolation):
            add_doc(c, job, "scan.pdf", "Aadhar")
        c.execute("UPDATE service_job_documents SET deleted_at = now() WHERE id = %s", (old,))  # hiding an old one works
        c.execute("UPDATE service_job_documents SET deleted_at = NULL WHERE id = %s", (old,))
    run_file(db, PATCHES)
    assert run_file(db, DELETE, APPROVAL) == [(0, 1, 1)]


def add_doc(c, job, file_name, doc_type):
    f = c.execute("INSERT INTO files (storage_key, original_name, mime_type, size_bytes) VALUES (%s, %s, 'application/pdf', 1) RETURNING id",
                  (f"k{next(_n)}", file_name)).fetchone()[0]
    return c.execute("INSERT INTO service_job_documents (job_id, file_id, document_type) VALUES (%s, %s, %s) RETURNING id, file_id", (job, f, doc_type)).fetchone()


def test_inventory_is_read_only_and_runs_before_and_after(db):
    def part2():
        return {r[0]: r[2] for r in run_file(db, INVENTORY) if r[0].startswith("2")}
    def state():  # it creates one TEMPORARY helper function; nothing stored may change
        with connect(db) as c:
            return [c.execute(q).fetchall() for q in (
                "SELECT x::text FROM enquiries x ORDER BY id", "SELECT count(*) FROM audit_logs", "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace ORDER BY 1",
                "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace ORDER BY 1", "SELECT attname FROM pg_attribute WHERE attrelid = 'students'::regclass ORDER BY 1")]
    before = state()
    assert part2() == {"2 enquiries with Aadhaar": "1 of 2", "2 students with Aadhaar": "0 of 0"}
    assert state() == before
    run_file(db, DELETE, APPROVAL)
    assert set(part2().values()) == {"columns removed - none stored"}


@pytest.mark.parametrize("order", [[PATCHES, LIMITS, BLOCK, LOCKDOWN, DELETE, LOCKDOWN, BLOCK], [PATCHES, LIMITS, LOCKDOWN, BLOCK, DELETE]], ids=["a", "b"])
def test_whole_chain_twice_then_ims_api_works(db, order):
    for f in order + order:
        run_file(db, f, APPROVAL if f == DELETE else None)
    run_file(db, LOCKDOWN)
    with as_role(db, "ims_api") as c:
        c.execute("INSERT INTO enquiries (enquiry_code, student_name, mobile) VALUES ('EQ-9', 'S', '9000000009')")
        c.execute("UPDATE enquiries SET student_name = 'T' WHERE enquiry_code = 'EQ-9'")
        for sql in ("UPDATE audit_logs SET summary = 'x'", "DELETE FROM audit_logs"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(sql)
    assert_tables_usable(db)


def test_the_role_list_needs_no_password_or_secret_in_the_file():
    text = (SQL / LOCKDOWN).read_text(encoding="utf-8")
    assert not re.search(r"PASSWORD '(?!<)", text) and "GRANT EXECUTE" not in text and "GRANT ALL" not in text
