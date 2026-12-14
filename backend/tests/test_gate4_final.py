"""Gate 4 final corrections (owner decisions of 26 Nov 2026), synthetic data only.

QA-02: a cancelled paid bill keeps its payment; the Admin carries it over to the replacement bill (no new receipt) and/or
records an actual refund. QA-08: same mobile + same course warns; only the Admin continues, with a reason."""
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import openpyxl
import pytest
from sqlalchemy import text

from app.common import today
from app.db import engine
from conftest import admission_body, ok

D = Decimal


def q(sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


def key(n):
    return {"Idempotency-Key": f"gate4-final-{n}-0000"}


def cash(admin):
    d = ok(admin.get("/finance/daily-cash", params={"date": today().isoformat()}))
    d["drawer"] = {m["mode"]: (D(m["in"]), D(m["out"])) for m in d["by_mode"]}
    return d


@pytest.fixture
def paid_then_cancelled(admin, catalog, job):
    """Original bill 2 x PAN 250 = 500, paid in Cash, then cancelled by the Admin."""
    b = ok(admin.post("/service-bills", json={"job_code": job["code"], "items": [{"service_id": catalog["pan"]["id"], "quantity": 2}]}), 201)
    ok(admin.post(f"/service-bills/{b['code']}/pay", json={"payment_mode": "Cash"}))
    ok(admin.post(f"/service-bills/{b['code']}/cancel", json={"reason": "Wrong application type"}))
    return {"old": b["code"], "job": job["code"], "pan": catalog["pan"]["id"]}


def replacement(admin, w, quantity=2, discount="0", rate=None):
    line = {"service_id": w["pan"], "quantity": quantity} | ({"rate": rate} if rate else {})
    return ok(admin.post("/service-bills", json={"job_code": w["job"], "items": [line], "discount": discount}), 201)["code"]


# ----------------------------------------------------------------- QA-02 examples from the owner


def test_example_1_same_amount_is_carried_over_without_new_cash(admin, paid_then_cancelled):
    w = paid_then_cancelled
    new = replacement(admin, w)
    blocked = admin.post(f"/service-bills/{new}/pay", json={"payment_mode": "Cash"})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "CREDIT_AVAILABLE"           # no double collection
    assert admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected application type"}).json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    b = ok(admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected application type"}, headers=key(1)))
    assert b["status"] == "Paid" and b["payment"] is None and b["settlement"] == {"carried_over": "500.00", "cash": "0.00"}
    assert b["job_credit"]["available"] == "0.00"
    again = ok(admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected application type"}, headers=key(1)))
    assert again["replayed"] is True and q("SELECT count(*) FROM service_bill_adjustments") == 1           # duplicate request replayed
    d = cash(admin)
    assert D(d["service_cash_received"]) == 500 and D(d["services"]) == 500 and D(d["carried_over"]) == 500  # cash once, revenue once
    assert d["drawer"]["Cash"] == (D(500), D(0)) and q("SELECT count(*) FROM service_payments") == 1
    adj = q("SELECT audit_log_id FROM service_bill_adjustments")
    assert q("SELECT action FROM audit_logs WHERE id = :i", i=adj) == "BILL_SETTLED_WITH_CREDIT"
    assert q("SELECT reason FROM audit_logs WHERE id = :i", i=adj) == "Corrected application type"
    assert "carried over from " + w["old"] in admin.get(f"/service-bills/{new}").text or b["adjustments"][0]["from_bill"] == w["old"]


def test_example_2_lower_amount_leaves_credit_then_refund(admin, paid_then_cancelled):
    w = paid_then_cancelled
    new = replacement(admin, w, discount="50")                                                              # 450
    b = ok(admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Fee reduced after correction"}, headers=key(2)))
    assert b["settlement"]["carried_over"] == "450.00" and b["job_credit"]["available"] == "50.00"
    too_much = admin.post(f"/service-bills/{w['old']}/refunds", json={"amount": "60", "payment_mode": "Cash", "reason": "Return the balance"}, headers=key(3))
    assert too_much.status_code == 400 and too_much.json()["error"]["code"] == "REFUND_EXCEEDS_CREDIT"
    r = ok(admin.post(f"/service-bills/{w['old']}/refunds", json={"amount": "50", "payment_mode": "Cash", "reason": "Returned the balance"}, headers=key(4)), 201)
    assert r["this_bill_credit"]["available"] == "0.00" and r["replayed"] is False
    assert ok(admin.post(f"/service-bills/{w['old']}/refunds", json={"amount": "50", "payment_mode": "Cash", "reason": "Returned the balance"},
                         headers=key(4)), 201)["replayed"] is True                                                # duplicate refund replayed
    assert admin.post(f"/service-bills/{w['old']}/refunds", json={"amount": "1", "payment_mode": "Cash", "reason": "One more"}, headers=key(5)).status_code == 400
    d = cash(admin)
    assert D(d["services"]) == 450 and D(d["service_refunds"]) == 50 and d["drawer"]["Cash"] == (D(500), D(50))   # net cash 450
    assert any(x["kind"] == "Service refund" and D(x["amount"]) == -50 for x in d["ledger"])
    assert sum(D(x["amount"]) for x in d["ledger"]) == sum(i - o for i, o in d["drawer"].values())


def test_example_3_higher_amount_collects_only_the_difference(admin, paid_then_cancelled):
    w = paid_then_cancelled
    new = replacement(admin, w, rate="300")                                                                 # 600 (Admin rate)
    r = admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected service rate"}, headers=key(6))
    assert r.status_code == 400 and r.json()["error"]["code"] == "PAYMENT_MODE_REQUIRED" and q("SELECT count(*) FROM service_bill_adjustments") == 0
    b = ok(admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected service rate", "payment_mode": "GPay"}, headers=key(7)))
    assert b["settlement"] == {"carried_over": "500.00", "cash": "100.00"} and b["payment"]["mode"] == "GPay"
    d = cash(admin)
    assert D(d["service_cash_received"]) == 600 and D(d["services"]) == 600
    assert d["drawer"]["Cash"] == (D(500), D(0)) and d["drawer"]["GPay"] == (D(100), D(0))
    assert any(x["kind"] == "Service bill (difference after carry-over)" and D(x["amount"]) == 100 for x in d["ledger"])


def test_credit_covering_the_bill_refuses_a_payment_mode(admin, paid_then_cancelled):
    new = replacement(admin, paid_then_cancelled)
    r = admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected", "payment_mode": "Cash"}, headers=key(8))
    assert r.status_code == 400 and r.json()["error"]["code"] == "NOTHING_TO_COLLECT"


# ----------------------------------------------------------------- QA-02 safeguards


def test_staff_cannot_settle_or_refund(admin, paid_then_cancelled, make_staff):
    w = paid_then_cancelled
    new = replacement(admin, w)
    staff = make_staff(["service_bill.create", "service_jobs.view", "customers.view", "reports.view"])
    for path, body in ((f"/service-bills/{new}/settle-with-credit", {"reason": "Trying it myself"}),
                       (f"/service-bills/{w['old']}/refunds", {"amount": "10", "payment_mode": "Cash", "reason": "Trying it myself"})):
        r = staff.post(path, json=body, headers=key(9))
        assert r.status_code == 403 and r.json()["error"]["code"] == "ADMIN_ONLY"
    assert staff.post(f"/service-bills/{new}/pay", json={"payment_mode": "Cash"}).status_code == 409           # nor collect again
    seen = ok(staff.get(f"/service-bills/{new}"))
    assert seen["job_credit"]["available"] == "500.00" and seen["job_credit"]["sources"] == [] and seen["adjustments"] == []
    assert staff.get("/reports/service-adjustments").status_code == 403
    assert q("SELECT count(*) FROM service_bill_adjustments") == 0 and q("SELECT count(*) FROM service_payments") == 1


def test_concurrent_refunds_never_exceed_the_payment(admin, paid_then_cancelled):
    w = paid_then_cancelled
    body = {"amount": "300", "payment_mode": "Cash", "reason": "Returned to the customer"}
    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(lambda i: admin.post(f"/service-bills/{w['old']}/refunds", json=body, headers=key(100 + i)).status_code, range(4)))
    assert codes.count(201) == 1 and codes.count(400) == 3
    assert q("SELECT sum(amount) FROM service_bill_adjustments WHERE kind = 'REFUND'") == D(300)


def test_concurrent_settlements_apply_the_credit_once(admin, paid_then_cancelled):
    new = replacement(admin, paid_then_cancelled)
    with ThreadPoolExecutor(4) as pool:
        codes = sorted(pool.map(lambda i: admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected bill"},
                                                     headers=key(200 + i)).status_code, range(4)))
    assert codes.count(200) == 1 and set(codes) <= {200, 409}
    assert q("SELECT sum(amount) FROM service_bill_adjustments WHERE kind = 'CARRY_OVER'") == D(500)


def test_recancelled_replacement_releases_the_credit_and_keeps_the_chain(admin, paid_then_cancelled):
    w = paid_then_cancelled
    second = replacement(admin, w)
    ok(admin.post(f"/service-bills/{second}/settle-with-credit", json={"reason": "First correction"}, headers=key(10)))
    ok(admin.post(f"/service-bills/{second}/cancel", json={"reason": "Wrong again"}))
    third = replacement(admin, w, quantity=1)                                                               # 250
    b = ok(admin.post(f"/service-bills/{third}/settle-with-credit", json={"reason": "Second correction"}, headers=key(11)))
    assert b["settlement"]["carried_over"] == "250.00" and b["job_credit"]["available"] == "250.00"
    assert [(a["kind"], a["from_bill"], a["to_bill"]) for a in b["adjustments"]] == [("CARRY_OVER", w["old"], second), ("CARRY_OVER", w["old"], third)]
    assert D(cash(admin)["services"]) == 250                                                                # only the live bill is revenue
    for bad_path, code in ((f"/service-bills/{second}/settle-with-credit", "BILL_CANCELLED"), (f"/service-bills/{third}/refunds", "BILL_NOT_CANCELLED")):
        body = {"reason": "Not allowed here"} | ({"amount": "1", "payment_mode": "Cash"} if "refunds" in bad_path else {})
        assert admin.post(bad_path, json=body, headers=key(12)).json()["error"]["code"] == code
    assert admin.post(f"/service-bills/{third}/pay", json={"payment_mode": "Cash"}).json()["error"]["code"] == "BILL_ALREADY_PAID"


def test_unpaid_cancelled_bill_has_nothing_to_refund(admin, catalog, job):
    b = ok(admin.post("/service-bills", json={"job_code": job["code"], "items": [{"service_id": catalog["pan"]["id"], "quantity": 1}]}), 201)
    ok(admin.post(f"/service-bills/{b['code']}/cancel", json={"reason": "Not needed after all"}))
    r = admin.post(f"/service-bills/{b['code']}/refunds", json={"amount": "1", "payment_mode": "Cash", "reason": "Nothing was paid"}, headers=key(13))
    assert r.json()["error"]["code"] == "NOTHING_PAID"


def test_reports_exports_and_customer_history_show_carry_overs_and_refunds(admin, paid_then_cancelled, catalog):
    w = paid_then_cancelled
    new = replacement(admin, w, discount="50")
    ok(admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Fee reduced"}, headers=key(14)))
    ok(admin.post(f"/service-bills/{w['old']}/refunds", json={"amount": "50", "payment_mode": "UPI", "reference": "UTR123", "reason": "Returned"}, headers=key(15)), 201)
    income = ok(admin.get("/reports/service-income"))["items"]
    assert [(r["bill"], r["mode"], r["carried_over"], r["amount"]) for r in income] == [(new, "Carried over", "450.00", "450.00")]
    pays = {r["mode"]: r for r in ok(admin.get("/reports/service-payment"))["items"]}
    assert pays["Carried over (credit from a cancelled bill)"]["amount"] == "450.00" and pays["Cash"]["amount"] == "0.00"
    cancelled = ok(admin.get("/reports/cancelled-bills"))["items"][0]
    assert (cancelled["paid"], cancelled["carried_over"], cancelled["refunded"], cancelled["credit_left"]) == ("500.00", "450.00", "50.00", "0.00")
    adjust = ok(admin.get("/reports/service-adjustments"))["items"]
    assert {(a["kind"], a["amount"]) for a in adjust} == {("Carry-over", "450.00"), ("Refund", "50.00")}
    for slug in ("service-income", "service-payment", "cancelled-bills", "service-adjustments"):
        wb = openpyxl.load_workbook(io.BytesIO(admin.get(f"/reports/{slug}/export.xlsx").content))
        assert wb.active.max_row >= 2
    hist = ok(admin.get(f"/customers/{catalog['customer']['code']}/history"))
    assert hist["unapplied_credit"] == "0.00" and hist["refunded"] == "50.00" and len(hist["adjustments"]) == 2
    assert hist["total_paid"] == "450.00"                                                                   # revenue: the live bill only
    pnl = ok(admin.get("/finance/pnl", params={"period": "today"}))
    assert pnl["service_income"] == "450.00"


def test_settled_bill_print_data_explains_the_carry_over(admin, paid_then_cancelled):
    new = replacement(admin, paid_then_cancelled)
    ok(admin.post(f"/service-bills/{new}/settle-with-credit", json={"reason": "Corrected"}, headers=key(16)))
    data = ok(admin.get(f"/service-bills/{new}/print-data"))
    assert data["settlement"]["carried_over"] == "500.00" and data["adjustments"][0]["to_bill"] == new


# ----------------------------------------------------------------- QA-08 duplicate admission warning


def enquiry(admin, course, mobile="9876543210", name="Aarav Sharma"):
    return ok(admin.post("/enquiries", json={"student_name": name, "mobile": mobile, "course_id": course["id"]}), 201)["code"]


def counts():
    return [q(f"SELECT count(*) FROM {t}") for t in ("students", "student_installments", "student_payments", "fee_receipts")]


def test_same_mobile_same_course_warns_and_only_the_admin_continues(admin, course, make_staff):
    first = ok(admin.post(f"/enquiries/{enquiry(admin, course)}/convert", json=admission_body(course)), 201)["student"]["code"]
    staff = make_staff(["students.create", "students.view", "fees.collect"])
    second = enquiry(admin, course, name="Anaya Sharma")                                                     # sibling, parent's number
    before = counts()
    w = staff.post(f"/enquiries/{second}/convert", json=admission_body(course, full_name="Anaya Sharma"))
    assert w.status_code == 409 and w.json()["error"]["code"] == "DUPLICATE_ADMISSION_WARNING"
    assert [m["code"] for m in w.json()["error"]["details"]["matches"]] == [first]
    r = staff.post(f"/enquiries/{second}/convert", json=admission_body(course, full_name="Anaya Sharma", duplicate_override_reason="Sibling of Aarav"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "DUPLICATE_OVERRIDE_ADMIN_ONLY"
    assert admin.post(f"/enquiries/{second}/convert", json=admission_body(course, full_name="Anaya Sharma")).status_code == 409
    assert admin.post(f"/enquiries/{second}/convert", json=admission_body(course, full_name="Anaya Sharma", duplicate_override_reason="  ab ")).status_code == 422
    assert counts() == before                                                                                 # failed attempts add nothing
    s = ok(admin.post(f"/enquiries/{second}/convert", json=admission_body(course, full_name="Anaya Sharma", duplicate_override_reason="Sibling, uses father's number")), 201)
    assert counts()[0] == before[0] + 1
    assert q("SELECT reason FROM audit_logs WHERE action = 'ADMISSION_DUPLICATE_OVERRIDE' AND entity_id = :c", c=s["student"]["code"]) == "Sibling, uses father's number"
    again = admin.post(f"/enquiries/{second}/convert", json=admission_body(course, full_name="Anaya Sharma", duplicate_override_reason="Sibling, uses father's number"))
    assert again.status_code == 409 and again.json()["error"]["code"] == "ENQUIRY_ALREADY_CONVERTED"        # override never beats UNIQUE(enquiry_id)


def test_no_warning_for_a_new_student_or_another_course(admin, course):
    ok(admin.post(f"/enquiries/{enquiry(admin, course)}/convert", json=admission_body(course)), 201)
    ok(admin.post(f"/enquiries/{enquiry(admin, course, mobile='9876500099')}/convert", json=admission_body(course, mobile="9876500099")), 201)
    other = ok(admin.post("/courses", json={"code": "tly", "name": "Tally", "duration_months": 3, "fee": "4500"}), 201)
    slot = ok(admin.post("/time-slots", json={"course_id": other["id"], "name": "Tally Eve", "start_time": "18:00", "end_time": "19:00",
                                              "days": "Mon - Sat", "faculty": "Neha Gupta", "capacity": 5}), 201)
    oc = other | {"slot": slot}
    ok(admin.post(f"/enquiries/{enquiry(admin, oc)}/convert", json=admission_body(oc)), 201)                   # same mobile, other course
    assert q("SELECT count(*) FROM audit_logs WHERE action = 'ADMISSION_DUPLICATE_OVERRIDE'") == 0


def test_concurrent_admissions_from_different_enquiries_see_each_other(admin, course):
    codes = [enquiry(admin, course, name=f"Twin {'ABC'[i]}") for i in range(3)]
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda c: admin.post(f"/enquiries/{c}/convert", json=admission_body(course)), codes))
    status = sorted(r.status_code for r in results)
    assert status == [201, 409, 409], [r.text[:150] for r in results]
    assert all(r.json()["error"]["code"] == "DUPLICATE_ADMISSION_WARNING" for r in results if r.status_code == 409)
    assert counts()[0] == 1 and counts()[1] == 1 + admission_body(course)["installment_count"]


def test_installments_still_generated_after_an_override(admin, course):
    ok(admin.post(f"/enquiries/{enquiry(admin, course)}/convert", json=admission_body(course)), 201)
    s = ok(admin.post(f"/enquiries/{enquiry(admin, course, name='Sibling')}/convert",
                      json=admission_body(course, duplicate_override_reason="Sibling shares the number", installment_count=3,
                                          first_due_date=(today() + timedelta(days=15)).isoformat())), 201)
    assert len(s["fees"]["schedule"]) == 4 and s["fees"]["schedule"][1]["due_date"] == (today() + timedelta(days=15)).isoformat()
