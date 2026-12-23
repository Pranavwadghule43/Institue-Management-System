"""Module 07 - Finance, fee collection and online services (Dec 2026).

Duplicate payments, Admin correction with a linked new receipt, receipt dates and installment states, reminders by lifecycle
status, totals that agree everywhere, the service desk rules that must stay, and the migration for both API role names.
All data is synthetic; the database is the suite's throwaway local PostgreSQL.
"""
import io
import os
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from pypdf import PdfReader
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db_target
from app.common import today
from app.db import engine
from app.document_pdf import render_pdf
from conftest import TEST_DATABASE_URL, admission_body, ok
from test_academics_module_04 import SQL, error, q
from test_schema_drift import LATER_M08, LATER_PWRESET, drift, without

WHY = "Entered the wrong amount"
COLLECT = ["students.view", "fees.view", "fees.collect", "receipts.view_print", "reminders.view", "reports.view"]


def pay(api, code, amount, mode="Cash", key=None, **kw):
    return api.post(f"/fees/students/{code}/payments", json={"amount": amount, "payment_mode": mode, **kw}, headers={"Idempotency-Key": key} if key else {})


def correct(api, pid, amount, mode="Cash", key=None, reason=WHY, **kw):
    return api.post(f"/fees/payments/{pid}/correct", json={"amount": amount, "payment_mode": mode, "reason": reason, **kw}, headers={"Idempotency-Key": key} if key else {})


def summary(api, code):
    return ok(api.get(f"/fees/students/{code}/summary"))


def rep(api, slug, **params):
    return ok(api.get(f"/reports/{slug}", params=params))


def set_status(code, status):
    with engine.begin() as c:
        c.execute(text("UPDATE students SET status = :s WHERE student_code = :c"), {"s": status, "c": code})


def backdate(pid, days):
    with engine.begin() as c:
        c.execute(text("UPDATE student_payments SET received_at = received_at - make_interval(days => :d) WHERE id = :i"), {"d": days, "i": pid})


@pytest.fixture
def code(student):
    """Fee 7500, 500 paid at admission, 8 installments."""
    return student["student"]["code"]


def another(api, course, name="Bela Patil", mobile="9876500011", **over):
    e = ok(api.post("/enquiries", json={"student_name": name, "mobile": mobile, "course_id": course["id"]}), 201)["code"]
    return ok(api.post(f"/enquiries/{e}/convert", json=admission_body(course, full_name=name, mobile=mobile, **over)), 201)


# ----------------------------------------------------------------- duplicate payments


def test_the_same_payment_again_is_stopped_until_it_is_confirmed(admin, code):
    first = ok(pay(admin, code, "850", key="click-1"), 201)
    r = pay(admin, code, "850", key="click-2")  # a filled-in form sent again: another key, the same money
    assert error(r) == (409, "POSSIBLE_DUPLICATE_PAYMENT") and r.json()["error"]["details"]["receipt_no"] == first["receipt"]["receipt_no"]
    assert error(pay(admin, code, "850")) == (409, "POSSIBLE_DUPLICATE_PAYMENT")
    assert summary(admin, code)["total_paid"] == "1350.00" and q("SELECT count(*) FROM fee_receipts") == 2
    ok(pay(admin, code, "850", mode="UPI"), 201)  # another mode or amount is another payment
    ok(pay(admin, code, "851"), 201)
    ok(pay(admin, code, "850", key="click-3", confirm_duplicate=True), 201)
    assert summary(admin, code)["total_paid"] == "3901.00"


def test_the_warning_ends_after_ten_minutes_and_ignores_cancelled_payments(admin, code):
    p = ok(pay(admin, code, "850"), 201)["payment"]
    ok(admin.post(f"/fees/payments/{p['id']}/reverse", json={"reason": WHY}))
    p = ok(pay(admin, code, "850"), 201)["payment"]
    with engine.begin() as c:
        c.execute(text("UPDATE student_payments SET received_at = now() - interval '11 minutes' WHERE id = :i"), {"i": p["id"]})
    ok(pay(admin, code, "850"), 201)


@pytest.mark.parametrize("keys", [["same"] * 5, [f"k{i}" for i in range(5)]], ids=["same-key", "new-keys"])
def test_five_clicks_at_once_record_one_payment(admin, code, keys):
    with ThreadPoolExecutor(5) as pool:
        got = list(pool.map(lambda k: pay(admin, code, "850", key=k), keys))
    assert {r.status_code for r in got} <= {201, 409}
    assert len({r.json()["receipt"]["receipt_no"] for r in got if r.status_code == 201}) == 1
    assert (q("SELECT count(*) FROM student_payments"), q("SELECT count(*) FROM fee_receipts")) == (2, 2)  # admission + one


def test_a_key_belongs_to_one_payment(admin, code):
    ok(pay(admin, code, "850", key="k-1"), 201)
    assert ok(pay(admin, code, "850", key="k-1"), 201)["replayed"]
    for amount, mode in (("900", "Cash"), ("850", "UPI")):
        assert error(pay(admin, code, amount, mode, key="k-1")) == (409, "IDEMPOTENCY_KEY_REUSED")


def test_receipt_numbers_have_no_gap_after_refused_payments(admin, code):
    a = ok(pay(admin, code, "100"), 201)["receipt"]["receipt_no"]
    assert pay(admin, code, "99999").status_code == 400 and pay(admin, code, "100").status_code == 409
    b = ok(pay(admin, code, "200"), 201)["receipt"]["receipt_no"]
    assert int(b[-5:]) == int(a[-5:]) + 1


# ----------------------------------------------------------------- correction


def test_a_correction_cancels_the_old_payment_and_issues_a_new_receipt(admin, code, make_staff):
    desk = make_staff(COLLECT, "desk")
    old = ok(pay(desk, code, "1000", remarks="First"), 201)
    pid, old_no = old["payment"]["id"], old["receipt"]["receipt_no"]
    backdate(pid, 3)
    new = ok(correct(admin, pid, "3000", "UPI", reference="T-1"), 201)
    p, r = new["payment"], new["receipt"]
    assert (p["amount"], p["mode"], p["status"], p["replaces"]) == ("3000.00", "UPI", "Valid", old_no)
    assert p["collected_by"]["name"] == "Desk"  # the money is still the desk's collection
    assert r["receipt_no"] != old_no and r["replaces"] == old_no and r["replaced_by"] is None
    assert r["payment_date"] == (today() - timedelta(days=3)).isoformat() == r["snapshot"]["payment_date"]  # the day the money came in
    assert datetime.fromisoformat(r["issued_at"]) > datetime.now(timezone.utc) - timedelta(minutes=5)  # the day of the correction
    assert r["snapshot"]["corrects"] == {"receipt_no": old_no, "amount": "1000.00", "by": "Rakesh Verma"} and r["snapshot"]["payment"]["collected_by"] == "Desk"
    was = ok(admin.get(f"/receipts/{old_no}"))
    assert (was["status"], was["reversal_reason"], was["replaced_by"], was["snapshot"]) == ("Reversed", WHY, r["receipt_no"], old["receipt"]["snapshot"])
    s = summary(admin, code)
    assert (s["total_paid"], s["balance"]) == ("3500.00", "4000.00")
    assert q("SELECT sum(paid_amount) FROM student_installments") == q("SELECT sum(allocated_amount) FROM student_payment_allocations") == Decimal("3500.00")
    rows = {x["receipt_no"]: x for x in ok(admin.get("/fees/payments", params={"student_code": code}))["items"]}
    assert rows[old_no]["replaced_by"] == r["receipt_no"] and rows[old_no]["reversed_by"]["name"] == "Rakesh Verma" and rows[old_no]["amount"] == "1000.00"
    prof = ok(admin.get(f"/students/{code}/profile"))["payments"]
    assert {x["receipt_no"]: (x["replaces"], x["replaced_by"]) for x in prof}[r["receipt_no"]] == (old_no, None)


def test_a_correction_is_in_the_audit_log(admin, code):
    old = ok(pay(admin, code, "1000"), 201)
    new = ok(correct(admin, old["payment"]["id"], "700"), 201)
    log = {a["action"]: a for a in ok(admin.get("/audit", params={"q": "RCP"}))["items"]}
    e = log["PAYMENT_CORRECTED"]
    assert e["reason"] == log["PAYMENT_REVERSED"]["reason"] == WHY
    assert q("SELECT before_data ->> 'amount' FROM audit_logs WHERE action = 'PAYMENT_CORRECTED'") == "1000.00"
    assert q("SELECT after_data ->> 'receipt' FROM audit_logs WHERE action = 'PAYMENT_CORRECTED'") == new["receipt"]["receipt_no"]
    assert q("SELECT u.username FROM audit_logs a JOIN users u ON u.id = a.actor_id WHERE a.action = 'PAYMENT_CORRECTED'") == "admin"


def test_only_the_admin_corrects_and_needs_a_reason(admin, code, make_staff, client):
    pid = ok(pay(admin, code, "1000"), 201)["payment"]["id"]
    staff = make_staff([*COLLECT, "payments.delete_or_reverse"])  # even with the right that is reserved for the Admin
    assert correct(staff, pid, "700").status_code == 403 and staff.post(f"/fees/payments/{pid}/reverse", json={"reason": WHY}).status_code == 403
    assert client.post(f"/api/v1/fees/payments/{pid}/correct", json={"amount": "1", "payment_mode": "Cash", "reason": WHY}).status_code == 401
    for bad in ({"reason": ""}, {"reason": "abc"}, {"amount": "0"}, {"amount": "-1"}):
        assert admin.post(f"/fees/payments/{pid}/correct", json={"amount": "700", "payment_mode": "Cash", "reason": WHY} | bad).status_code == 422
    assert error(correct(admin, pid, "1000")) == (400, "NOTHING_TO_CORRECT")
    assert error(correct(admin, pid, "700", "Bank")) == (400, "REFERENCE_REQUIRED")
    assert correct(admin, 999999, "700").status_code == 404
    assert q("SELECT count(*) FROM student_payments WHERE status = 'Reversed'") == 0


def test_a_refused_correction_changes_nothing(admin, code):
    pid = ok(pay(admin, code, "1000"), 201)["payment"]["id"]
    state = lambda: (q("SELECT string_agg(id || status || amount, ',' ORDER BY id) FROM student_payments"), q("SELECT count(*) FROM fee_receipts"),  # noqa: E731
                     q("SELECT count(*) FROM audit_logs"), q("SELECT string_agg(paid_amount::text, ',' ORDER BY id) FROM student_installments"),
                     q("SELECT next_value FROM number_sequences WHERE entity_type = 'RECEIPT'"))
    before = state()
    assert error(correct(admin, pid, "7000.01")) == (400, "AMOUNT_EXCEEDS_BALANCE")  # 7500 - 500 at admission
    assert state() == before
    ok(correct(admin, pid, "7000"), 201)
    assert summary(admin, code)["fee_state"] == "Fully Paid"


def test_a_payment_is_corrected_once_even_with_repeated_clicks(admin, code):
    pid = ok(pay(admin, code, "1000"), 201)["payment"]["id"]
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda k: correct(admin, pid, "700", key=k), ["fix-a", "fix-a", "fix-b", None]))
    assert {r.status_code for r in got} <= {201, 409} and len({r.json()["receipt"]["receipt_no"] for r in got if r.status_code == 201}) == 1
    assert q("SELECT count(*) FROM student_payments WHERE corrects_payment_id = :i", i=pid) == 1
    assert error(correct(admin, pid, "600")) == (409, "PAYMENT_ALREADY_REVERSED")
    new = q("SELECT id FROM student_payments WHERE corrects_payment_id = :i", i=pid)
    ok(correct(admin, new, "650"), 201)  # a wrong correction can be corrected again
    assert summary(admin, code)["total_paid"] == "1150.00"


# ----------------------------------------------------------------- installments and receipts


def ten(api, course):
    due = [(today() + timedelta(days=30 * k)).isoformat() for k in range(1, 11)]
    return another(api, course, paid_now="500", installment_count=0, first_due_date=None, installments=[{"due_date": d, "amount": "700"} for d in due])["student"]["code"]


def test_ten_installments_show_paid_part_paid_and_open(admin, course):
    code = ten(admin, course)
    r = ok(pay(admin, code, "1000"), 201)["receipt"]["snapshot"]
    assert [x["no"] for x in r["installments"]] == list(range(1, 11))
    assert [(x["paid"], x["state"]) for x in r["installments"][:3]] == [("700.00", "Paid"), ("300.00", "Partial"), ("0.00", "Upcoming")]
    with engine.begin() as c:
        c.execute(text("UPDATE student_installments SET due_date = current_date - 40 WHERE installment_no IN (3, 4)"))
    assert [x["state"] for x in summary(admin, code)["schedule"]][1:5] == ["Paid", "Overdue", "Overdue", "Upcoming"]


def test_a_large_payment_still_fills_the_oldest_installments_first(admin, course):
    """ADM-05 / decision D6 is open, so the rule must stay exactly as it was."""
    code = ten(admin, course)
    ok(pay(admin, code, "2100"), 201)
    assert [x["state"] for x in summary(admin, code)["schedule"]] == ["Paid"] * 4 + ["Upcoming"] * 7


def test_plan_editing_needs_the_collect_right(admin, code, make_staff):
    body = {"installments": [{"due_date": (today() + timedelta(days=9)).isoformat(), "amount": "7000"}]}
    assert make_staff(["students.view", "students.edit", "fees.view"]).put(f"/students/{code}/installment-plan", json=body).status_code == 403
    ok(make_staff(["fees.collect"]).put(f"/students/{code}/installment-plan", json=body))
    many = {"installments": [{"due_date": (today() + timedelta(days=9)).isoformat(), "amount": "636.36"}] * 11}
    assert admin.put(f"/students/{code}/installment-plan", json=many).status_code == 422


def pdf_text(data: bytes) -> str:
    return " ".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def test_server_pdf_has_the_dates_the_mode_and_all_ten_installments(admin, course):
    code = ten(admin, course)
    first = ok(pay(admin, code, "1000", "UPI", reference="TXN-9"), 201)
    backdate(first["payment"]["id"], 2)
    r = ok(correct(admin, first["payment"]["id"], "1400", "UPI", reference="TXN-9"), 201)["receipt"]
    out = pdf_text(render_pdf("receipt", r["snapshot"], ""))
    for part in (r["receipt_no"], "Payment date", (today() - timedelta(days=2)).isoformat(), "Receipt date", today().isoformat(), "1400.00", "TXN-9",
                 f"Replaces {first['receipt']['receipt_no']}", "Paid", "Upcoming"):
        assert part in out, part
    assert out.count("700.00") >= 10
    older = {k: v for k, v in r["snapshot"].items() if k not in ("payment_date", "corrects")}  # a receipt from before Module 07
    older["installments"] = [{k: x[k] for k in ("no", "due_date", "amount")} for x in older["installments"]]
    assert r["receipt_no"] in pdf_text(render_pdf("receipt", older, ""))


def test_a_payment_has_one_receipt_and_history_is_never_deleted(admin, code):
    pid = ok(pay(admin, code, "1000"), 201)["payment"]["id"]
    with pytest.raises(Exception, match="fee_receipts_payment_id_key|unique"):
        with engine.begin() as c:
            c.execute(text("INSERT INTO fee_receipts (receipt_code, payment_id, student_id, snapshot, next_payment_date_snapshot) "
                           "SELECT 'RCP-X', payment_id, student_id, snapshot, 'NIL' FROM fee_receipts WHERE payment_id = :i"), {"i": pid})
    assert admin.delete(f"/fees/payments/{pid}").status_code in (404, 405)


# ----------------------------------------------------------------- pending fees, reminders and the lifecycle


@pytest.mark.parametrize("status", ["Inactive", "Completed", "Dropout", "Left"])
def test_only_active_students_are_pending_or_reminded(admin, course, code, status):
    other = another(admin, course)["student"]["code"]
    with engine.begin() as c:
        c.execute(text("UPDATE student_installments SET due_date = current_date - 5 WHERE installment_no = 2"))
    dash = ok(admin.get("/dashboard/admin"))
    assert (dash["overdue_students"], dash["kpis"]["pending_fees"]) == (2, "14000.00")
    set_status(code, status)
    dash = ok(admin.get("/dashboard/admin"))
    assert (dash["overdue_students"], dash["kpis"]["pending_fees"]) == (1, "7000.00") and [x["code"] for x in dash["fee_followups"]] == [other]
    for tab in ("pending", "overdue"):
        r = ok(admin.get("/fees/reminders", params={"tab": tab}))
        assert [x["student"]["code"] for x in r["items"]] == [other] and r["counts"][tab] == 1
    assert [x["code"] for x in rep(admin, "pending-fee")["items"]] == [other]
    assert error(admin.post(f"/fees/reminders/{code}/opened-whatsapp", json={})) == (409, "STUDENT_NOT_ACTIVE")
    p = ok(admin.get(f"/students/{code}/profile"))  # the balance and the receipts stay available
    assert p["fees"]["balance"] == "7000.00" and len(p["receipts"]) == 1
    ok(pay(admin, code, "100"), 201)  # and money that is still owed can be received


def test_a_reminder_records_only_that_whatsapp_was_opened(admin, code):
    r = ok(admin.post(f"/fees/reminders/{code}/opened-whatsapp", json={}), 201)
    assert set(r) == {"student_code", "opened_at", "channel"}


# ----------------------------------------------------------------- totals


def test_every_total_agrees_and_excludes_cancelled_money(admin, course, code, catalog, job, make_staff):
    desk = make_staff(COLLECT, "desk")
    tally = ok(admin.post("/courses", json={"code": "tally", "name": "Tally Prime", "duration_months": 3, "fee": "7500"}), 201)
    slot = ok(admin.post("/time-slots", json={"course_id": tally["id"], "name": "Noon", "start_time": "12:00", "end_time": "13:00", "capacity": 9}), 201)
    other = another(admin, tally | {"slot": slot})["student"]["code"]
    wrong = ok(pay(desk, code, "900"), 201)["payment"]["id"]
    ok(correct(admin, wrong, "1200", "UPI"), 201)
    gone = ok(pay(desk, other, "300"), 201)["payment"]["id"]
    ok(admin.post(f"/fees/payments/{gone}/reverse", json={"reason": WHY}))
    bill = ok(admin.post("/service-bills", json={"job_code": job["code"], "items": [{"service_id": catalog["pan"]["id"], "quantity": 1}]}), 201)["code"]
    ok(admin.post(f"/service-bills/{bill}/pay", json={"payment_mode": "Cash"}))
    fees = "2200.00"  # 500 + 500 at admission, 1200 corrected; 900 and 300 are cancelled
    by = lambda slug, key: {r[key]: r["collected"] for r in rep(admin, slug)["items"]}  # noqa: E731
    assert by("fee-by-course", "course") == {"Diploma in Computer Applications": "1700.00", "Tally Prime": "500.00"}
    assert by("fee-by-mode", "mode") == {"Other UPI": "1200.00", "Cash": "1000.00"}
    staff = by("staff-collection", "staff")
    assert (staff["Desk"], staff["Rakesh Verma"]) == ("1200.00", "1000.00")
    for slug, col in (("fee-by-course", "collected"), ("fee-by-mode", "collected"), ("staff-collection", "collected"), ("daily-collection", "collected"), ("fee-collection", "amount")):
        assert rep(admin, slug)["totals"][col] == fees, slug
    assert rep(admin, "payment-history")["totals"]["valid_amount"] == fees
    k = ok(admin.get("/dashboard/admin"))["kpis"]
    assert (k["fee_collection_today"], k["service_income_today"]) == (fees, "250.00")  # two separate figures
    pnl = ok(admin.get("/finance/pnl"))
    assert (pnl["student_fee_income"], pnl["service_income"], pnl["total_income"]) == (fees, "250.00", "2450.00")
    ok(admin.post(f"/service-bills/{bill}/cancel", json={"reason": "Wrong service"}))
    pnl = ok(admin.get("/finance/pnl"))
    assert (pnl["student_fee_income"], pnl["service_income"]) == (fees, "0.00")  # a cancelled bill is no income
    assert rep(admin, "fee-by-course", course_id=tally["id"])["totals"]["collected"] == "500.00"
    assert rep(admin, "fee-by-mode", staff_id=q("SELECT id FROM users WHERE username = 'desk'"))["totals"]["collected"] == "1200.00"
    assert {r["staff"] for r in rep(admin, "admissions-staff")["items"]} == {"Rakesh Verma"}  # decision N1: the confirmer


def test_a_correction_moves_the_total_of_the_day_the_money_came_in(admin, code):
    pid = ok(pay(admin, code, "1000"), 201)["payment"]["id"]
    backdate(pid, 4)
    ok(correct(admin, pid, "1500"), 201)
    days = {r["date"]: r["collected"] for r in rep(admin, "daily-collection")["items"]}
    assert days[(today() - timedelta(days=4)).isoformat()] == "1500.00" and days[today().isoformat()] == "500.00"  # today: admission only


# ----------------------------------------------------------------- service desk: rules that must stay


def test_service_bill_rules_stay(admin, catalog, job, make_staff):
    desk = make_staff(["service_bill.create", "service_jobs.view"])
    line = {"items": [{"service_id": catalog["pan"]["id"], "quantity": 2}]}
    b = ok(desk.post("/service-bills", json={"job_code": job["code"], "service_login_username": "sunita.d", **line}), 201)["code"]
    assert desk.post("/service-bills", json={"job_code": job["code"], **line}).status_code == 409  # a second click makes no second bill
    with ThreadPoolExecutor(3) as pool:
        got = list(pool.map(lambda k: desk.post(f"/service-bills/{b}/pay", json={"payment_mode": "Cash"}, headers={"Idempotency-Key": k}), ["pay-1", "pay-1", "pay-2"]))
    assert {r.status_code for r in got} <= {200, 409} and q("SELECT count(*) FROM service_payments") == 1
    for api in (desk, admin):
        assert error(api.patch(f"/service-bills/{b}", json=line)) == (409, "BILL_LOCKED")
    assert error(admin.post(f"/service-bills/{b}/pay", json={"payment_mode": "Cash"})) == (409, "BILL_ALREADY_PAID")  # one payment per bill (R9 open)
    assert desk.post(f"/service-bills/{b}/cancel", json={"reason": "Wrong service"}).status_code == 403
    assert admin.post(f"/service-bills/{b}/cancel", json={"reason": "no"}).status_code == 422
    c = ok(admin.post(f"/service-bills/{b}/cancel", json={"reason": "Wrong service"}))
    assert (c["status"], c["cancellation_reason"], c["payment"]["amount"]) == ("Cancelled", "Wrong service", "500.00")
    new = ok(desk.post("/service-bills", json={"job_code": job["code"], **line}), 201)
    assert new["code"] != b and new["replaces"] == [b]
    assert desk.post(f"/service-bills/{b}/refunds", json={"amount": "1", "payment_mode": "Cash", "reason": WHY}).status_code == 403


def test_service_passwords_are_neither_accepted_nor_stored(admin, catalog, job):
    line = {"job_code": job["code"], "items": [{"service_id": catalog["pan"]["id"], "quantity": 1}]}
    assert admin.post("/service-bills", json=line | {"service_login_password": "x"}).status_code == 422
    assert q("SELECT count(*) FROM information_schema.columns WHERE table_name LIKE 'service%' AND column_name LIKE '%password%'") == 0


# ----------------------------------------------------------------- migration and roles

OLD_ROWS = """
INSERT INTO courses (code, name, fee) VALUES ('ZZ', 'ZZ', 100);
INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, 'S', '08:00', '09:00', 'Mon', 5 FROM courses;
INSERT INTO enquiries (enquiry_code, student_name, mobile, status) VALUES ('EQ-1', 'Old', '9000000001', 'Converted');
INSERT INTO students (student_code, enquiry_id, full_name, guardian_name, dob, mobile, address, course_id, time_slot_id, admission_date, agreed_fee, net_fee)
  SELECT 'UC-1', e.id, 'Old', 'G', '2000-01-01', e.mobile, 'A', c.id, t.id, '2026-01-01', 100, 100 FROM enquiries e, courses c, time_slots t;
INSERT INTO student_payments (student_id, amount, payment_mode, status) SELECT id, 40, 'Cash', v FROM students, (VALUES ('Valid'), ('Reversed')) x(v);
INSERT INTO fee_receipts (receipt_code, payment_id, student_id, snapshot, next_payment_date_snapshot) SELECT 'RCP-' || id, id, student_id, '{}', 'NIL' FROM student_payments;
"""


@pytest.mark.parametrize("role", ["ims_api", "knowit_ims_api"])
def test_migration_is_repeat_safe_and_needs_no_new_rights(role, tmp_path):
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    psql = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    if not pg_bin or not psql.exists():
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "module 07 migration test")
    name = f"ims_m07_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        for r in ("ims_api", "knowit_ims_api"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,)).fetchone():
                c.execute(f"CREATE ROLE {r} NOLOGIN NOINHERIT")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "module 07 migration test")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}

    def run(*a):
        return subprocess.run([str(psql), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *map(str, a)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)

    def apply(*files):
        for f in files:
            r = run("-f", f)
            assert r.returncode == 0, f"{f.name}: {r.stderr[-800:]}"

    earlier = [SQL / n for n in ("2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql", "2026-12-16_admission_module_03.sql", "2026-12-17_academics_module_04.sql")]
    m06, m07, back = (SQL / n for n in ("2026-12-22_student_lifecycle_module_06.sql", "2026-12-23_finance_module_07.sql", "2026-12-23_finance_module_07_ROLLBACK.sql"))
    security = SQL / "2026-11-23_lock_down_data_api.sql" if role == "ims_api" else SQL / "fresh-init" / "20_security.sql"
    rows = tmp_path / "rows.sql"
    rows.write_text(OLD_ROWS, encoding="utf-8")
    old = "SELECT (to_jsonb(p) - 'corrects_payment_id')::text FROM student_payments p UNION ALL SELECT to_jsonb(r)::text FROM fee_receipts r ORDER BY 1"
    try:
        apply(SQL / "fresh-init" / "10_schema.sql", security, rows, *earlier)
        r = run("-f", m07)
        assert r.returncode != 0 and "IMS_M07_REFUSED" in r.stderr
        apply(m06)
        with psycopg.connect(target) as c:
            before = c.execute(old).fetchall()
            assert len(before) == 4
        apply(m07, m07)
        eng = create_engine(target.replace("postgresql://", "postgresql+psycopg://", 1))
        try:
            assert without(drift(eng), LATER_M08, LATER_PWRESET) == []  # Module 08 and the password reset are separate migrations
        finally:
            eng.dispose()
        with psycopg.connect(target) as c:
            assert c.execute(old).fetchall() == before and c.execute("SELECT count(corrects_payment_id) FROM student_payments").fetchone() == (0,)
            c.execute(f"SET ROLE {role}")
            c.execute("INSERT INTO student_payments (student_id, amount, payment_mode, corrects_payment_id) SELECT student_id, 60, 'Cash', id FROM student_payments WHERE status = 'Reversed'")
            c.execute("RESET ROLE")
            c.commit()
            for bad, why in (("INSERT INTO student_payments (student_id, amount, payment_mode, corrects_payment_id) SELECT student_id, 60, 'Cash', corrects_payment_id FROM student_payments WHERE corrects_payment_id IS NOT NULL", psycopg.errors.UniqueViolation),
                             ("UPDATE student_payments SET corrects_payment_id = id WHERE status = 'Reversed'", psycopg.errors.CheckViolation),
                             ("DELETE FROM student_payments", psycopg.errors.InsufficientPrivilege), ("DELETE FROM fee_receipts", psycopg.errors.InsufficientPrivilege),
                             ("UPDATE fee_receipts SET snapshot = '{}'", psycopg.errors.InsufficientPrivilege), ("DELETE FROM service_payments", psycopg.errors.InsufficientPrivilege)):
                c.execute(f"SET ROLE {role}")
                with pytest.raises(why):
                    c.execute(bad)
                c.rollback()
        approve = ("-c", "SET ims.finance_m07_rollback_approval = 'LOCAL-TEST'")
        assert "IMS_M07_ROLLBACK_NOT_APPROVED" in run("-f", back).stderr
        assert "IMS_M07_ROLLBACK_BLOCKED" in run(*approve, "-f", back).stderr
        assert run("-c", "DELETE FROM student_payments WHERE corrects_payment_id IS NOT NULL").returncode == 0
        r = run(*approve, "-f", back)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute(old).fetchall() == before
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
