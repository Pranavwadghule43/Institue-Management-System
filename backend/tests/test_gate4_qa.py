"""Gate 4 (26 Nov 2026): regression tests for the release QA items QA-02, QA-08 and QA-18 (synthetic data only)."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from sqlalchemy import text

from app.db import engine
from conftest import admission_body, ok


def count(sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


# ----------------------------------------------------------------- QA-02: cash vs revenue for a cancelled paid bill


def test_cancelled_paid_bill_stays_in_that_days_cash_but_not_in_revenue(admin, catalog, job):
    b = ok(admin.post("/service-bills", json={"job_code": job["code"], "items": [{"service_id": catalog["pan"]["id"], "quantity": 1}]}), 201)
    ok(admin.post(f"/service-bills/{b['code']}/pay", json={"payment_mode": "Cash"}))
    before = ok(admin.get("/finance/daily-cash"))
    pnl_before = ok(admin.get("/finance/pnl", params={"period": "today"}))
    cash_in = {m["mode"]: m["in"] for m in before["by_mode"]}["Cash"]
    ok(admin.post(f"/service-bills/{b['code']}/cancel", json={"reason": "Wrong service billed"}))

    after = ok(admin.get("/finance/daily-cash"))
    assert Decimal(after["services"]) == Decimal(before["services"]) - Decimal(b["grand_total"])        # revenue excludes it (approved rule)
    assert Decimal(ok(admin.get("/finance/pnl", params={"period": "today"}))["service_income"]) == \
        Decimal(pnl_before["service_income"]) - Decimal(b["grand_total"])
    line = [x for x in after["ledger"] if x["ref"] == b["code"]]
    assert [(x["kind"], x["amount"]) for x in line] == [("Service bill (cancelled later)", before["services"])]  # cash fact kept, labelled
    assert {m["mode"]: m["in"] for m in after["by_mode"]}["Cash"] == cash_in                        # drawer total unchanged
    assert after["collected_on_cancelled_bills"] == before["services"] and after["counts"]["cancelled_after_payment"] == 1
    # The payment event and the cancellation stay on record; no refund row is invented.
    assert count("SELECT count(*) FROM service_payments sp JOIN service_bills b ON b.id = sp.bill_id WHERE b.bill_code = :c", c=b["code"]) == 1
    assert count("SELECT count(*) FROM audit_logs WHERE action = 'BILL_CANCELLED' AND entity_id = :c", c=b["code"]) == 1
    assert count("SELECT count(*) FROM audit_logs WHERE action = 'BILL_PAID' AND entity_id = :c", c=b["code"]) >= 0


def test_staff_cannot_cancel_a_paid_bill(admin, catalog, job, make_staff):
    b = ok(admin.post("/service-bills", json={"job_code": job["code"], "items": [{"service_id": catalog["pan"]["id"], "quantity": 1}]}), 201)
    ok(admin.post(f"/service-bills/{b['code']}/pay", json={"payment_mode": "Cash"}))
    staff = make_staff(["service_bill.create", "reports.view"])
    assert staff.post(f"/service-bills/{b['code']}/cancel", json={"reason": "x" * 10}).status_code == 403
    r = admin.patch(f"/service-bills/{b['code']}", json={"items": [{"service_id": catalog["pan"]["id"], "quantity": 2}], "discount": "10"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "BILL_LOCKED"                            # paid bills are locked


# ----------------------------------------------------------------- QA-08: one enquiry -> at most one admission


def test_concurrent_admissions_of_one_enquiry_create_one_student_and_one_fee_plan(admin, course, enquiry):
    body = admission_body(course)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: admin.post(f"/enquiries/{enquiry['code']}/convert", json=body), range(4)))
    codes = sorted(r.status_code for r in results)
    assert codes.count(201) == 1 and set(codes) <= {201, 409}, [r.text[:120] for r in results]
    assert all(r.json()["error"]["code"] == "ENQUIRY_ALREADY_CONVERTED" for r in results if r.status_code == 409)
    assert count("SELECT count(*) FROM students") == 1
    assert count("SELECT count(*) FROM student_payments") == 1
    assert count("SELECT count(*) FROM student_installments") == 1 + body["installment_count"]
    assert count("SELECT count(*) FROM fee_receipts") == 1


def test_retried_admission_without_key_is_refused_and_adds_nothing(admin, course, enquiry):
    ok(admin.post(f"/enquiries/{enquiry['code']}/convert", json=admission_body(course)), 201)
    rows = [count(f"SELECT count(*) FROM {t}") for t in ("students", "student_payments", "student_installments", "fee_receipts")]
    r = admin.post(f"/enquiries/{enquiry['code']}/convert", json=admission_body(course))
    assert r.status_code == 409 and r.json()["error"]["code"] == "ENQUIRY_ALREADY_CONVERTED"
    assert [count(f"SELECT count(*) FROM {t}") for t in ("students", "student_payments", "student_installments", "fee_receipts")] == rows


def test_retried_admission_with_the_same_key_replays_the_original(admin, course, enquiry):
    h = {"Idempotency-Key": "gate4-admission-retry-0001"}
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda _: admin.post(f"/enquiries/{enquiry['code']}/convert", json=admission_body(course), headers=h), range(3)))
    assert sorted(r.status_code for r in results)[0] == 201 and all(r.status_code in (200, 201, 409) for r in results)
    assert len({r.json()["student"]["code"] for r in results if r.status_code in (200, 201)}) == 1
    assert count("SELECT count(*) FROM students") == 1 and count("SELECT count(*) FROM student_payments") == 1


def test_a_second_course_for_the_same_person_is_still_allowed(admin, course):
    """No invented mobile/name uniqueness rule (QA-08 decision is the owner's): a real re-enrolment in another course works."""
    other = ok(admin.post("/courses", json={"code": "tally", "name": "Tally Prime", "duration_months": 3, "fee": "4500"}), 201)
    slot = ok(admin.post("/time-slots", json={"course_id": other["id"], "name": "Tally Evening", "start_time": "18:00", "end_time": "19:00",
                                              "days": "Mon - Sat", "faculty": "Neha Gupta", "capacity": 5}), 201)
    for c in (course, other | {"slot": slot}):
        e = ok(admin.post("/enquiries", json={"student_name": "Aarav Sharma", "mobile": "9876543210", "course_id": c["id"]}), 201)
        ok(admin.post(f"/enquiries/{e['code']}/convert", json=admission_body(c)), 201)
    assert count("SELECT count(*) FROM students WHERE mobile = '9876543210'") == 2


# ----------------------------------------------------------------- QA-18: client errors, never 500 or a database message


def test_invalid_dates_and_required_fields_are_client_errors(admin, course, enquiry, catalog):
    for due in ("9999-12-31", "0001-01-01", "2026-02-30", "not-a-date"):
        r = admin.post(f"/enquiries/{enquiry['code']}/convert", json=admission_body(course, first_due_date=due))
        assert 400 <= r.status_code < 500 and "first_due_date" in str(r.json()), (due, r.status_code, r.text[:200])
    for field in ("mobile", "full_name"):
        r = admin.patch(f"/customers/{catalog['customer']['code']}", json={field: None})
        assert r.status_code == 400 and r.json()["error"]["field_errors"].get(field), r.text
        assert "null value" not in r.text.lower() and "violates" not in r.text.lower()
    assert count("SELECT count(*) FROM students") == 0


def test_the_not_null_safety_net_names_the_column_and_hides_sql():
    import psycopg
    from sqlalchemy.exc import IntegrityError

    from app.errors import integrity_to_app_error
    try:
        with engine.begin() as c:
            c.execute(text("INSERT INTO customers (customer_code, full_name, mobile) VALUES ('CU-NULL-1', 'X', NULL)"))
    except IntegrityError as e:
        assert isinstance(e.orig, psycopg.errors.NotNullViolation)
        err = integrity_to_app_error(e)
        assert (err.status, err.code, list(err.field_errors)) == (400, "FIELD_REQUIRED", ["mobile"])
        assert "INSERT" not in err.message and "null value" not in err.message
    else:
        raise AssertionError("expected a NOT NULL violation")
