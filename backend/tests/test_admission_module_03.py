"""Module 03 – Admission management (client final change list, page 3, Dec 2026).

Covers the admission without guardian / email, enquiry auto-fill, course change at admission and how the reports show it,
contact numbers, qualification, optional photo (checks, privacy, clean-up, backup), duplicate and concurrent submissions,
roll-back, the fee hand-over to student finance, and the migration for both API role names.
All data is synthetic; the database is the suite's throwaway local PostgreSQL.
"""
import io
import json
import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from cryptography.fernet import Fernet
from PIL import Image
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db_target, student_photo
from app.common import today
from app.config import settings
from app.db import engine
from app.document_pdf import render_pdf
from app.routers import students as students_router
from conftest import TEST_DATABASE_URL, ok, start_server
from test_schema_drift import LATER_M08, LATER_PWRESET, drift, without

SQL = Path(__file__).resolve().parents[1] / "sql"


def q(sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


def counts():
    return [q(f"SELECT count(*) FROM {t}") for t in ("students", "student_installments", "student_payments", "fee_receipts", "files")]


def stored():
    return sorted(p.name for p in Path(settings.file_storage_root).rglob("*.jpg"))


def new(api, course=None, **over):
    body = {"title": "Mr.", "student_name": "Aarav Sharma", "mobile": "9876543210", "parent_mobile": "9822000001", "education_qualification": "HSC (Science)",
            "address": "12 Civil Lines", "source": "Friends"} | ({"course_id": course["id"]} if course else {})
    return ok(api.post("/enquiries", json=body | over), 201)["code"]


def form(course, **over):
    """What the Module 03 admission screen sends: no guardian, email or first due date."""
    body = {"full_name": "Aarav Sharma", "dob": "2005-04-10", "gender": "Male", "mobile": "9876543210", "address": "12 Civil Lines",
            "course_id": course["id"], "time_slot_id": course["slot"]["id"], "discount": "0", "paid_now": money_of(course), "payment_mode": "Cash", "installments": []}
    return body | over


def money_of(course):
    return course["fee"]


def plan(*amounts):
    return [{"due_date": (today() + timedelta(days=30 * k)).isoformat(), "amount": str(a)} for k, a in enumerate(amounts, 1)]


def convert(api, code, body, **kw):
    return api.post(f"/enquiries/{code}/convert", json=body, **kw)


def error(r):
    return r.status_code, r.json()["error"]["code"]


def fail(*_, **__):
    raise RuntimeError("synthetic failure")


@pytest.fixture
def tally(admin):
    c = ok(admin.post("/courses", json={"code": "TALLY", "name": "Tally Prime", "duration_months": 3, "fee": "9000"}), 201)
    slot = ok(admin.post("/time-slots", json={"course_id": c["id"], "name": "Tally 11", "start_time": "11:00", "end_time": "12:00", "capacity": 20}), 201)
    return c | {"slot": slot}


# ----------------------------------------------------------------- form fields and enquiry data


def test_admission_without_guardian_or_email_keeps_the_enquiry_data(admin, course):
    code = new(admin, course)
    s = ok(convert(admin, code, form(course)), 201)["student"]  # an older client that doesn't send the new fields
    assert s["guardian_name"] is None and s["email"] is None
    assert (s["title"], s["parent_mobile"], s["education_qualification"], s["reference"]) == ("Mr.", "9822000001", "HSC (Science)", "Friends")
    assert s["whatsapp_number"] == s["mobile"] == "9876543210" and s["admission_date"] == today().isoformat() and s["photo_version"] is None
    p = ok(admin.get(f"/students/{s['code']}/profile"))
    assert (p["enquiry"]["code"], p["enquiry"]["course"]) == (code, course["name"])
    receipt = p["receipts"][0]["receipt_no"]
    assert ok(admin.get(f"/receipts/{receipt}"))["snapshot"]["student"]["guardian"] is None


def test_create_student_endpoint_fills_from_the_enquiry_too(admin, course):
    s = ok(admin.post("/students", json=form(course) | {"enquiry_code": new(admin, course)}), 201)["student"]
    assert (s["title"], s["parent_mobile"], s["education_qualification"]) == ("Mr.", "9822000001", "HSC (Science)")


def test_values_sent_win_over_the_enquiry(admin, course):
    code = new(admin, course)
    s = ok(convert(admin, code, form(course, full_name="आर्या पाटील", title="Miss", gender="Female", parent_mobile="+91 98220 00002", whatsapp_number="9123456789",
                                     education_qualification="ITI (नाशिक)", address="New address")), 201)["student"]
    assert (s["full_name"], s["title"], s["gender"], s["education_qualification"]) == ("आर्या पाटील", "Miss", "Female", "ITI (नाशिक)")
    assert (s["mobile"], s["parent_mobile"], s["whatsapp_number"]) == ("9876543210", "9822000002", "9123456789")  # three separate numbers
    e = ok(admin.get(f"/enquiries/{code}"))
    assert (e["student_name"], e["parent_mobile"], e["education_qualification"], e["address"]) == ("Aarav Sharma", "9822000001", "HSC (Science)", "12 Civil Lines")
    cleared = new(admin, course, mobile="9876543299")
    s = ok(convert(admin, cleared, form(course, mobile="9876543299", parent_mobile=None, education_qualification=None, title=None)), 201)["student"]
    assert s["parent_mobile"] is s["education_qualification"] is s["title"] is None  # null = the user emptied it


def test_required_fields_and_shared_rules(admin, course):
    code = new(admin, course)
    for over, field in (({"dob": None}, "dob"), ({"address": " "}, "address"), ({"full_name": "Rahul1"}, "full_name"), ({"full_name": "@@@"}, "full_name"),
                        ({"mobile": "12345"}, "mobile"), ({"parent_mobile": "5876543210"}, "parent_mobile"), ({"education_qualification": "Other"}, "education_qualification"),
                        ({"education_qualification": "<b>"}, "education_qualification"), ({"time_slot_id": None}, "time_slot_id"), ({"gender": "Other"}, "gender")):
        r = convert(admin, code, form(course, **over))
        assert r.status_code == 422 and field in r.json()["error"]["field_errors"], (over, r.text)
    assert error(convert(admin, code, form(course, title="Miss"))) == (400, "GENDER_TITLE_MISMATCH")
    assert counts() == [0, 0, 0, 0, 0] and ok(admin.get(f"/enquiries/{code}"))["status"] == "New"


def test_student_edit_of_the_new_fields(admin, course):
    s = ok(convert(admin, new(admin, course), form(course, guardian_name="Ramesh Sharma")), 201)["student"]
    assert s["guardian_name"] == "Ramesh Sharma"  # still accepted from older clients
    path = f"/students/{s['code']}"
    s = ok(admin.patch(path, json={"parent_mobile": "9822000009", "education_qualification": "ITI"}))
    assert (s["parent_mobile"], s["education_qualification"], s["guardian_name"]) == ("9822000009", "ITI", "Ramesh Sharma")
    assert ok(admin.get("/students", params={"q": "98220 00009"}))["items"][0]["code"] == s["code"]  # found by the parent's number
    s = ok(admin.patch(path, json={"gender": "Female"}))
    assert (s["gender"], s["title"]) == ("Female", None)  # Mr. no longer fits
    s = ok(admin.patch(path, json={"title": "Mr."}))
    assert (s["gender"], s["title"]) == ("Male", "Mr.")
    assert error(admin.patch(path, json={"title": "Mrs.", "gender": "Male"})) == (400, "GENDER_TITLE_MISMATCH")
    assert ok(admin.patch(path, json={"guardian_name": None}))["guardian_name"] is None
    assert admin.patch(path, json={"full_name": "Rahul1"}).status_code == 422


# ----------------------------------------------------------------- course change


def history(api, code):
    return ok(api.get(f"/enquiries/{code}/activities"))


def test_same_course_is_recorded_without_a_change(admin, course):
    code = new(admin, course)
    s = ok(convert(admin, code, form(course)), 201)["student"]["code"]
    assert history(admin, code)[0]["note"] == f"Student {s} created. Admitted to {course['name']}"
    assert q("SELECT count(*) FROM audit_logs WHERE action = 'ADMISSION_COURSE_CHANGED'") == 0


def test_another_active_course_uses_its_fee_and_keeps_the_enquiry(admin, course, tally, make_staff):
    desk = make_staff(["students.view", "students.create"])
    code = new(desk, course)
    ok(desk.post(f"/enquiries/{code}/followups", json={"status": "Follow-Up", "note": "Asked about Tally"}), 201)
    out = ok(convert(desk, code, form(tally, paid_now="2000", installments=plan(2300, 2300, 2400))), 201)
    assert out["student"]["course"]["name"] == "Tally Prime" and out["student"]["time_slot"]["name"] == "Tally 11"
    assert (out["fees"]["net_fee"], out["fees"]["balance"]) == ("9000.00", "7000.00")
    e = ok(desk.get(f"/enquiries/{code}"))
    assert e["course"]["id"] == course["id"] and e["status"] == "Converted" and e["student_code"] == out["student"]["code"]
    h = history(desk, code)
    assert [a["action"] for a in h] == ["Admission confirmed", "Follow-up recorded", "Enquiry created"]
    assert h[0]["note"].endswith(f"Course changed at admission: {course['name']} (enquiry) to Tally Prime (admitted)")
    p = ok(desk.get(f"/students/{out['student']['code']}/profile"))
    assert p["enquiry"]["course"] == course["name"] and any("Course changed at admission" in a["title"] for a in p["activity"])
    assert q("SELECT (before_data->>'course_asked') || '>' || (after_data->>'course_admitted') FROM audit_logs WHERE action = 'ENQUIRY_CONVERTED'") == f"{course['name']}>Tally Prime"


def test_undecided_enquiry_takes_a_course_at_admission(admin, tally):
    code = new(admin)
    ok(convert(admin, code, form(tally)), 201)
    assert history(admin, code)[0]["note"].endswith("Admitted to Tally Prime (the enquiry had no course)")
    assert ok(admin.get(f"/enquiries/{code}"))["course"] is None


def test_course_and_batch_must_fit_together(admin, course, tally):
    code = new(admin, course)
    sub = ok(admin.post(f"/courses/{tally['id']}/subtypes", json={"name": "GST", "fee": "3000"}), 201)
    other = ok(admin.post(f"/courses/{course['id']}/subtypes", json={"name": "Office"}), 201)
    gst = ok(admin.post("/time-slots", json={"course_id": tally["id"], "course_subtype_id": sub["id"], "name": "GST 5", "start_time": "17:00", "end_time": "18:00", "capacity": 5}), 201)
    assert error(convert(admin, code, form(tally, time_slot_id=course["slot"]["id"]))) == (400, "INVALID_TIME_SLOT")  # batch of the old course
    assert error(convert(admin, code, form(tally, course_subtype_ids=[other["id"]]))) == (400, "SUBTYPE_MISMATCH")  # sub-type of the old course
    assert error(convert(admin, code, form(tally, time_slot_id=gst["id"]))) == (400, "TIME_SLOT_SUBTYPE_MISMATCH")
    assert error(convert(admin, code, form(tally, course_id=99999))) == (404, "COURSE_NOT_FOUND")
    ok(admin.post(f"/courses/{tally['id']}/deactivate"))
    assert error(convert(admin, code, form(tally))) == (400, "COURSE_INACTIVE")  # also without any sub-type
    assert counts()[0] == 0 and ok(admin.get(f"/enquiries/{code}"))["status"] == "New"
    ok(admin.post(f"/courses/{tally['id']}/activate"))
    out = ok(convert(admin, code, form(tally, course_subtype_ids=[sub["id"]], time_slot_id=gst["id"], paid_now="3000")), 201)
    assert out["fees"]["net_fee"] == "3000.00"


def test_duplicate_check_follows_the_admitted_course(admin, course, tally, make_staff):
    """Same mobile in the course really joined: the existing warning and the Admin-only override still apply."""
    ok(convert(admin, new(admin, tally), form(tally)), 201)
    second = new(admin, course, student_name="Anaya Sharma")
    body = form(tally, full_name="Anaya Sharma")
    assert error(convert(admin, second, body)) == (409, "DUPLICATE_ADMISSION_WARNING")
    desk = make_staff(["students.view", "students.create"])
    assert error(convert(desk, second, body | {"duplicate_override_reason": "Sibling"})) == (403, "DUPLICATE_OVERRIDE_ADMIN_ONLY")
    ok(convert(admin, second, body | {"duplicate_override_reason": "Sibling, same number"}), 201)


def test_reports_show_the_course_asked_for_and_the_course_joined(admin, course, tally):
    ok(convert(admin, new(admin, course), form(tally)), 201)
    ok(convert(admin, new(admin, course, mobile="9876543211"), form(course, mobile="9876543211")), 201)
    new(admin, course, mobile="9876543212")
    r = ok(admin.get("/enquiry-reports/course"))
    rows = {x["course"]: x for x in r["items"]}
    a, b = rows[course["name"]], rows["Tally Prime"]
    assert (a["enquiries"], a["confirmed"], a["admitted"], a["conversion"]) == (3, 2, 1, 66.7)
    assert (b["enquiries"], b["confirmed"], b["admitted"]) == (0, 0, 1)
    assert r["totals"]["enquiries"] == 3 and r["totals"]["confirmed"] == r["totals"]["admitted"] == 2
    cards = ok(admin.get("/enquiries/summary"))["cards"]
    assert (cards["total"], cards["confirmed"], cards["pending_admission"]) == (3, 2, 1)
    assert {x["batch"]: x["course"] for x in ok(admin.get("/enquiry-reports/batch"))["items"]} == {"Tally 11": "Tally Prime", "DCA Morning A": course["name"]}
    assert admin.get("/enquiry-reports/course/export.xlsx").status_code == 200


# ----------------------------------------------------------------- conversion safety


def test_deleted_enquiry_is_refused_and_staff_without_rights_too(admin, course, make_staff):
    code = new(admin, course)
    assert convert(make_staff(["students.view"]), code, form(course)).status_code == 403
    r = admin.c.request("DELETE", f"/api/v1/enquiries/{code}", headers={"Authorization": f"Bearer {admin.token}"}, json={"reason": "Wrong entry"})
    assert r.status_code == 204
    assert convert(admin, code, form(course)).status_code == 404 and counts()[0] == 0


def test_repeated_and_concurrent_submissions_create_one_admission(admin, course):
    code = new(admin, course)
    with ThreadPoolExecutor(4) as pool:
        rs = list(pool.map(lambda _: convert(admin, code, form(course), headers={"Idempotency-Key": "m3-double-click"}), range(4)))
    assert all(r.status_code == 201 for r in rs), [r.text[:200] for r in rs]
    assert len({r.json()["student"]["code"] for r in rs}) == 1 and len({r.json()["receipt"]["receipt_no"] for r in rs}) == 1
    assert sorted(r.json()["replayed"] for r in rs) == [False, True, True, True]
    assert counts() == [1, 1, 1, 1, 0]


def test_concurrent_submissions_without_payment_or_with_other_keys(admin, course):
    code = new(admin, course)
    body = form(course, paid_now="0", payment_mode=None, installments=plan(7500))
    with ThreadPoolExecutor(4) as pool:
        rs = list(pool.map(lambda i: convert(admin, code, body, headers={"Idempotency-Key": f"m3-{i}"}), range(4)))
    assert sorted(r.status_code for r in rs) == [201, 409, 409, 409]
    assert all(error(r)[1] == "ENQUIRY_ALREADY_CONVERTED" for r in rs if r.status_code == 409)
    assert counts() == [1, 2, 0, 0, 0] and q("SELECT count(*) FROM enquiry_activities WHERE new_status = 'Converted'") == 1


def test_a_failure_in_the_middle_changes_nothing(admin, course, monkeypatch):
    code = new(admin, course)

    def state():
        return counts(), stored(), q("SELECT count(*) FROM enquiry_activities"), q("SELECT count(*) FROM audit_logs WHERE entity_type = 'Student'")
    before = state()
    with monkeypatch.context() as m:
        m.setattr(students_router, "record_payment", fail)
        assert with_photo(admin, code, form(course), jpeg()).status_code == 500
    assert state() == before and ok(admin.get(f"/enquiries/{code}"))["status"] == "New"
    s = ok(with_photo(admin, code, form(course), jpeg()), 201)["student"]  # the same enquiry can still be admitted
    assert s["code"].endswith("-0001")  # and no Student ID was used up


# ----------------------------------------------------------------- fees handed to student finance (ADM-05)


@pytest.mark.parametrize("paid,rows,balance,state", [(0, (3000, 3000, 3000), "9000.00", "On Track"), (2000, (2300, 2300, 2400), "7000.00", "On Track"),
                                                     (6000, (1000, 1000, 1000), "3000.00", "On Track"), (9000, (), "0.00", "Fully Paid")])
def test_installments_cover_only_what_is_left(admin, tally, paid, rows, balance, state):
    out = ok(convert(admin, new(admin, tally), form(tally, paid_now=str(paid), payment_mode="Cash" if paid else None, installments=plan(*rows))), 201)
    f = out["fees"]
    assert (f["balance"], f["fee_state"], Decimal(f["total_paid"])) == (balance, state, paid)
    later = [r for r in f["schedule"] if r["no"] > 0]
    assert sum(Decimal(r["amount"]) for r in later) == Decimal(balance) and len(later) == len(rows)
    assert all(r["paid"] == "0.00" and r["state"] == "Upcoming" for r in later)  # nothing of the future is shown as received
    assert (out["receipt"] is not None) == bool(paid)
    assert counts()[2:4] == ([1, 1] if paid else [0, 0])


def test_old_full_fee_plan_is_refused_and_no_date_is_invented(admin, tally):
    code = new(admin, tally)
    assert error(convert(admin, code, form(tally, paid_now="6000", installments=plan(3000, 3000, 3000)))) == (400, "INSTALLMENTS_TOTAL_MISMATCH")
    assert error(convert(admin, code, form(tally, installments=plan(3000)))) == (400, "INSTALLMENTS_NOT_NEEDED")
    no_plan = {k: v for k, v in form(tally, paid_now="6000", installment_count=3).items() if k != "installments"}
    assert error(convert(admin, code, no_plan)) == (400, "FIRST_DUE_DATE_REQUIRED")  # the API never makes up a due date
    assert counts()[0] == 0


def test_discount_comes_off_before_the_initial_payment(admin, tally):
    f = ok(convert(admin, new(admin, tally), form(tally, discount="1000", paid_now="2000", installments=plan(6000))), 201)["fees"]
    assert (f["agreed_fee"], f["discount"], f["net_fee"], f["balance"]) == ("9000.00", "1000.00", "8000.00", "6000.00")


# ----------------------------------------------------------------- up to 10 installments (17 Dec 2026, client)


def split(total, n):
    """n amounts in whole paise that add up to the total; the last one takes the remainder."""
    paise = int(Decimal(total) * 100)
    return [Decimal(paise // n if k < n - 1 else paise - paise // n * (n - 1)) / 100 for k in range(n)]


def later(fees):
    return [r for r in fees["schedule"] if r["no"] > 0]


@pytest.mark.parametrize("paid", ["0", "2000"])
@pytest.mark.parametrize("n", [1, 5, 9, 10])
def test_one_to_ten_installments(admin, tally, n, paid):
    balance = 9000 - Decimal(paid)
    body = form(tally, paid_now=paid, payment_mode="Cash" if Decimal(paid) else None, installments=plan(*split(balance, n)))
    out = ok(convert(admin, new(admin, tally), body), 201)
    rows = later(out["fees"])
    assert [r["no"] for r in rows] == list(range(1, n + 1)) and sum(Decimal(r["amount"]) for r in rows) == balance == Decimal(out["fees"]["balance"])
    assert later(ok(admin.get(f"/students/{out['student']['code']}/profile"))["fees"]) == rows  # the profile shows every one
    if n == 10 and Decimal(paid):
        assert {r["amount"] for r in rows} == {"700.00"}  # the client's example
        assert [(i["no"], i["amount"]) for i in out["receipt"]["snapshot"]["installments"]] == [(k, "700.00") for k in range(1, 11)]
        pdf = render_pdf("receipt", out["receipt"]["snapshot"], "")
        assert pdf.startswith(b"%PDF") and pdf != render_pdf("receipt", out["receipt"]["snapshot"] | {"installments": []}, "")


def test_eleven_installments_are_refused_everywhere(admin, tally):
    code = new(admin, tally)
    eleven = plan(*split("7000", 11))
    assert error(convert(admin, code, form(tally, paid_now="2000", installments=eleven))) == (422, "VALIDATION_ERROR")
    by_count = {k: v for k, v in form(tally, paid_now="2000", first_due_date=today().isoformat()).items() if k != "installments"}
    assert error(convert(admin, code, by_count | {"installment_count": 11})) == (422, "VALIDATION_ERROR")
    assert counts() == [0, 0, 0, 0, 0]
    s = ok(convert(admin, code, form(tally, paid_now="2000", installments=plan(7000))), 201)["student"]["code"]
    assert error(admin.put(f"/students/{s}/installment-plan", json={"installments": eleven})) == (422, "VALIDATION_ERROR")
    assert len(later(ok(admin.get(f"/fees/students/{s}/summary")))) == 1


@pytest.mark.parametrize("paid,each,last", [("2000", "700.00", "700.00"), ("2000.07", "650.00", "1149.93"), ("8999.85", "0.01", "0.06")])
def test_ten_installments_by_count_add_up_to_the_paisa(admin, tally, paid, each, last):
    body = {k: v for k, v in form(tally, paid_now=paid, installment_count=10, first_due_date=today().isoformat()).items() if k != "installments"}
    rows = later(ok(convert(admin, new(admin, tally), body), 201)["fees"])
    assert [r["amount"] for r in rows] == [each] * 9 + [last]
    assert sum(Decimal(r["amount"]) for r in rows) == 9000 - Decimal(paid)


def test_hand_set_total_must_match_to_the_paisa_with_ten_rows(admin, tally):
    code = new(admin, tally)
    rows = split("7000", 10)
    for wrong in (rows[:-1] + [Decimal("699.99")], rows[:-1] + [Decimal("700.01")]):
        assert error(convert(admin, code, form(tally, paid_now="2000", installments=plan(*wrong)))) == (400, "INSTALLMENTS_TOTAL_MISMATCH")
    assert counts()[0] == 0


def test_nothing_left_to_pay_means_no_installments(admin, tally):
    code = new(admin, tally)
    assert error(convert(admin, code, form(tally, installments=plan(*[1] * 10)))) == (400, "INSTALLMENTS_NOT_NEEDED")
    assert error(convert(admin, code, {k: v for k, v in form(tally, installment_count=10).items() if k != "installments"})) == (400, "INSTALLMENTS_NOT_NEEDED")
    f = ok(convert(admin, code, form(tally)), 201)["fees"]
    assert (f["balance"], f["fee_state"], later(f)) == ("0.00", "Fully Paid", [])


def test_an_existing_eight_row_schedule_is_left_alone_until_it_is_edited(admin, tally):
    out = ok(convert(admin, new(admin, tally), form(tally, paid_now="1000", installments=plan(*[1000] * 8))), 201)
    s, receipt = out["student"]["code"], out["receipt"]["receipt_no"]
    other = new(admin, tally, student_name="Kunal Jadhav", mobile="9876500099")
    ok(convert(admin, other, form(tally, full_name="Kunal Jadhav", mobile="9876500099", paid_now="2000", installments=plan(*[700] * 10))), 201)
    assert later(ok(admin.get(f"/fees/students/{s}/summary"))) == later(out["fees"]) and len(later(out["fees"])) == 8
    paid = ok(admin.post(f"/fees/students/{s}/payments", json={"amount": "1500", "payment_mode": "Cash"}), 201)
    f = ok(admin.get(f"/fees/students/{s}/summary"))
    assert (f["total_paid"], f["balance"], len(later(f))) == ("2500.00", "6500.00", 8)  # a later payment adds no rows
    assert paid["payment"]["amount"] == "1500.00"
    f = ok(admin.put(f"/students/{s}/installment-plan", json={"installments": plan(*[650] * 10)}))  # re-planned by hand: 10 for what is left
    assert (f["total_paid"], f["balance"], f["net_fee"]) == ("2500.00", "6500.00", "9000.00")
    assert [(r["amount"], r["paid"]) for r in later(f)] == [("1000.00", "1000.00"), ("500.00", "500.00")] + [("650.00", "0.00")] * 10
    old = ok(admin.get(f"/receipts/{receipt}"))["snapshot"]
    assert [i["amount"] for i in old["installments"]] == ["1000.00"] * 8  # a receipt already issued never changes


def test_double_click_with_ten_installments_takes_one_payment(admin, tally):
    code = new(admin, tally)
    body = form(tally, paid_now="2000", installments=plan(*[700] * 10))
    with ThreadPoolExecutor(4) as pool:
        rs = list(pool.map(lambda _: convert(admin, code, body, headers={"Idempotency-Key": "m3-ten"}), range(4)))
    assert [r.status_code for r in rs] == [201] * 4 and sorted(r.json()["replayed"] for r in rs) == [False, True, True, True]
    assert counts() == [1, 11, 1, 1, 0] and q("SELECT sum(amount) FROM student_payments") == 2000


# ----------------------------------------------------------------- photo


def jpeg(size=(1200, 900), fmt="JPEG", **kw):
    out = io.BytesIO()
    Image.new("RGB", size, (200, 120, 40)).save(out, fmt, **kw)
    return out.getvalue()


def with_photo(api, code, body, data, name="me.jpg", **kw):
    return api.post(f"/enquiries/{code}/convert-with-photo", data={"data": json.dumps(body)}, files={"photo": (name, data, "image/jpeg")}, **kw)


def test_photo_at_admission_is_cleaned_encrypted_and_private(admin, course, make_staff, client):
    exif = Image.Exif()
    exif[0x010E], exif[0x0112] = "SECRET-PLACE", 6  # description; turned 90 degrees by the camera
    files = stored()
    s = ok(with_photo(admin, new(admin, course), form(course), jpeg(exif=exif, comment=b"SECRET-COMMENT"), "../../evil.php"), 201)["student"]
    r = admin.get(f"/students/{s['code']}/photo")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and "no-store" in r.headers["cache-control"]
    img = Image.open(io.BytesIO(r.content))
    assert img.format == "JPEG" and img.size == (600, 800) and not img.getexif() and b"SECRET" not in r.content  # upright, smaller, no camera data
    key = q("SELECT storage_key FROM files WHERE id = :i", i=s["photo_version"])
    assert key.startswith("students/") and "evil" not in key and q("SELECT original_name FROM files") == "student-photo.jpg"
    assert len(stored()) == len(files) + 1
    assert (Path(settings.file_storage_root) / key).read_bytes().startswith(b"gAAAAA")  # encrypted on disk
    path = f"/students/{s['code']}/photo"
    assert client.get(f"/api/v1{path}").status_code == 401
    assert make_staff(["fees.view", "customers.view"]).get(path).status_code == 403
    viewer = make_staff(["students.view"])
    assert viewer.get(path).status_code == 200
    assert viewer.put(path, files={"photo": ("a.jpg", jpeg(), "image/jpeg")}).status_code == viewer.delete(path).status_code == 403
    assert key not in admin.get(f"/students/{s['code']}/profile").text  # no storage path in answers


@pytest.mark.parametrize("data,code", [
    (b"%PDF-1.4 not a picture", "FILE_TYPE_NOT_ALLOWED"), (b"", "FILE_TYPE_NOT_ALLOWED"), (b"\xff\xd8\xff" + b"<script>" * 50, "FILE_TYPE_NOT_ALLOWED"),
    (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "FILE_TYPE_NOT_ALLOWED"), ("gif", "FILE_TYPE_NOT_ALLOWED"), ("cut", "FILE_TYPE_NOT_ALLOWED"),
    (b"\xff\xd8\xff" + b"0" * (2 * 1024 * 1024), "FILE_TOO_LARGE"), ("tiny", "PHOTO_DIMENSIONS"), ("huge", "PHOTO_DIMENSIONS")],
    ids=["pdf", "empty", "fake-jpeg", "svg", "gif", "cut-off", "too-large", "tiny", "too-many-pixels"])
def test_unusable_photo_stops_the_admission_and_leaves_nothing(admin, course, data, code):
    made = {"gif": lambda: jpeg(fmt="GIF"), "cut": lambda: jpeg()[:900], "tiny": lambda: jpeg((10, 10)), "huge": lambda: jpeg((9000, 9000), "PNG")}
    data = made[data]() if isinstance(data, str) else data
    e, files = new(admin, course), stored()
    r = with_photo(admin, e, form(course), data)
    assert error(r) == (400, code) and "photo" in r.json()["error"]["field_errors"], r.text
    assert counts() == [0, 0, 0, 0, 0] and stored() == files and ok(admin.get(f"/enquiries/{e}"))["status"] == "New"


def test_refused_admission_stores_no_photo_and_repeats_store_one(admin, course):
    e, files = new(admin, course), stored()
    assert error(with_photo(admin, e, form(course, paid_now="8000"), jpeg())) == (400, "PAID_EXCEEDS_NET_FEE")
    assert set(with_photo(admin, e, form(course, address=""), jpeg()).json()["error"]["field_errors"]) == {"address"}
    assert error(with_photo(admin, e, form(course), jpeg(), name="aadhaar card.jpg")) == (400, "AADHAAR_NOT_COLLECTED")
    assert admin.post(f"/enquiries/{e}/convert-with-photo", data={"data": "{broken"}, files={"photo": ("a.jpg", jpeg(), "image/jpeg")}).status_code == 422
    assert stored() == files
    with ThreadPoolExecutor(3) as pool:
        rs = list(pool.map(lambda _: with_photo(admin, e, form(course), jpeg(), headers={"Idempotency-Key": "m3-photo"}), range(3)))
    assert [r.status_code for r in rs] == [201] * 3 and counts() == [1, 1, 1, 1, 1] and len(stored()) == len(files) + 1


def test_photo_added_replaced_and_removed_later(admin, course, monkeypatch):
    s = ok(convert(admin, new(admin, course), form(course)), 201)["student"]
    path = f"/students/{s['code']}/photo"
    assert admin.get(path).status_code == 404
    first = ok(admin.put(path, files={"photo": ("a.png", jpeg(fmt="PNG"), "image/png")}))["photo_version"]
    second = ok(admin.put(path, files={"photo": ("a.webp", jpeg((300, 400), "WEBP"), "image/webp")}))["photo_version"]
    assert second != first and Image.open(io.BytesIO(admin.get(path).content)).size == (300, 400)
    assert q("SELECT deleted_at IS NOT NULL FROM files WHERE id = :i", i=first)
    files = stored()
    with monkeypatch.context() as m:  # the save itself fails: the old photo stays, the new file goes
        m.setattr(students_router, "audit", fail)
        assert admin.put(path, files={"photo": ("b.jpg", jpeg(), "image/jpeg")}).status_code == 500
    assert stored() == files and ok(admin.get(f"/students/{s['code']}"))["photo_version"] == second
    assert ok(admin.delete(path))["photo_version"] is None and admin.get(path).status_code == 404
    assert [q(f"SELECT count(*) FROM audit_logs WHERE action = 'STUDENT_PHOTO_{a}'") for a in ("ADDED", "CHANGED", "REMOVED")] == [1, 1, 1]
    ok(admin.post(f"/students/{s['code']}/archive", json={"reason": "Duplicate record"}))
    assert admin.put(path, files={"photo": ("b.jpg", jpeg(), "image/jpeg")}).status_code == 404


def test_photo_is_in_the_backup(admin, course, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import backup_db as B
    s = ok(with_photo(admin, new(admin, course), form(course), jpeg()), 201)["student"]
    key = q("SELECT storage_key FROM files WHERE id = :i", i=s["photo_version"])
    for k in [k for k in os.environ if k.upper().startswith("PG")] + ["APP_ENV", "BACKUP_DATABASE_URL"]:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("BACKUP_ENC_KEY", Fernet.generate_key().decode())
    f = B.backup(tmp_path / "backups")
    spare, stop = start_server("ims-m03-spare-")
    try:
        name = "ims_restore_test_m03"
        target = make_url(spare).set(database=name).render_as_string(hide_password=False)
        B.prepare_restore(spare, name)
        B.restore(f, target, tmp_path / "files", name)
        with psycopg.connect(target) as c:
            assert c.execute("SELECT f.storage_key, s.student_code FROM students s JOIN files f ON f.id = s.photo_file_id").fetchone() == (key, s["code"])
    finally:
        stop()
    assert Image.open(io.BytesIO(student_photo._open((tmp_path / "files" / key).read_bytes()))).size == (800, 600)


# ----------------------------------------------------------------- migration


def _psql():
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    exe = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    return str(exe) if pg_bin and exe.exists() else None


OLD_ROWS = """
INSERT INTO courses (code, name, fee) VALUES ('ZZ', 'ZZ', 100);
INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, 'S', '08:00', '09:00', 'Mon', 5 FROM courses WHERE code = 'ZZ';
INSERT INTO enquiries (enquiry_code, student_name, mobile) VALUES ('EQ-1', 'जुना विद्यार्थी', '9000000001'), ('EQ-2', 'New', '9000000002');
INSERT INTO students (student_code, enquiry_id, full_name, guardian_name, dob, mobile, email, address, course_id, time_slot_id, admission_date, agreed_fee, net_fee)
  SELECT 'UC-1', e.id, 'जुना विद्यार्थी', 'पालक', '2000-01-01', '9000000001', 'old@example.invalid', 'A', c.id, t.id, '2026-11-30', 100, 100
  FROM enquiries e, courses c JOIN time_slots t ON t.course_id = c.id WHERE e.enquiry_code = 'EQ-1' AND c.code = 'ZZ';
"""


@pytest.mark.parametrize("role", ["ims_api", "knowit_ims_api"])
def test_fresh_install_and_migrations_for_both_api_roles(role, tmp_path):
    """Fresh-init schema + rights for that role, then Modules 01, 02 and 03 in order: old rows intact, the models match, and
    the role can do exactly what the API needs. Then the guarded rollback."""
    psql = _psql()
    if not psql:
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "module 03 migration test")
    name = f"ims_m03_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        for r in ("ims_api", "knowit_ims_api"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,)).fetchone():
                c.execute(f"CREATE ROLE {r} NOLOGIN NOINHERIT")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "module 03 migration test")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}

    def run(*a):
        return subprocess.run([psql, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *map(str, a)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)

    def apply(*files):
        for f in files:
            r = run("-f", f)
            assert r.returncode == 0, f"{f.name}: {r.stderr[-800:]}"

    old = "SELECT student_code, full_name, guardian_name, email, mobile FROM students WHERE student_code = 'UC-1'"
    m01, m02, m03, back = (SQL / n for n in ("2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql", "2026-12-16_admission_module_03.sql",
                                             "2026-12-16_admission_module_03_ROLLBACK.sql"))
    rows = tmp_path / "rows.sql"
    rows.write_text(OLD_ROWS, encoding="utf-8")
    try:
        apply(SQL / "fresh-init" / "10_schema.sql", SQL / "2026-11-23_lock_down_data_api.sql" if role == "ims_api" else SQL / "fresh-init" / "20_security.sql", rows, m01)
        with psycopg.connect(target) as c:
            before = c.execute(old).fetchone()
        r = run("-f", m03)  # refused before Module 02, and nothing is half-applied
        assert r.returncode != 0 and "IMS_M03_REFUSED" in r.stderr
        apply(m02, m03, m03)
        eng = create_engine(target.replace("postgresql://", "postgresql+psycopg://", 1))
        try:
            # Module 04 adds its own table afterwards; test_academics_module_04.py checks the complete schema
            assert [p for p in without(drift(eng), LATER_M08, LATER_PWRESET) if "seat_limits" not in p and "batch_removed_at" not in p and "corrects_payment_id" not in p] == []
        finally:
            eng.dispose()
        with psycopg.connect(target) as c:
            assert c.execute(old).fetchone() == before
            c.execute(f"SET ROLE {role}")
            c.execute("INSERT INTO files (storage_key, original_name, mime_type, size_bytes) VALUES ('students/x.jpg', 'x', 'image/jpeg', 1)")
            c.execute("INSERT INTO students (student_code, enquiry_id, title, full_name, parent_mobile, dob, mobile, address, course_id, time_slot_id, admission_date, agreed_fee, net_fee)"
                      " SELECT 'UC-2', (SELECT id FROM enquiries WHERE enquiry_code = 'EQ-2'), 'Miss', 'New', '9000000003', '2001-01-01', '9000000002', 'A', course_id, time_slot_id, '2026-12-16', 1, 1 FROM students")
            c.execute("UPDATE students SET photo_file_id = (SELECT max(id) FROM files), parent_mobile = NULL WHERE student_code = 'UC-2'")
            c.execute("INSERT INTO message_templates (name, body_en) VALUES ('t', 'x')")  # Module 02 rights, for either role name
            assert c.execute("SELECT count(*) FROM message_templates").fetchone() == (1,)
            c.execute("RESET ROLE")
            c.commit()
            for bad in ("DELETE FROM students", "DELETE FROM message_templates", "ALTER TABLE students ADD COLUMN x int"):
                c.execute(f"SET ROLE {role}")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    c.execute(bad)
                c.rollback()
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute("UPDATE students SET title = 'Dr.'")
            c.rollback()
        approve = ("-c", "SET ims.admission_m03_rollback_approval = 'LOCAL-TEST'")
        assert "IMS_M03_ROLLBACK_NOT_APPROVED" in run("-f", back).stderr
        assert "IMS_M03_ROLLBACK_BLOCKED" in run(*approve, "-f", back).stderr
        assert run("-c", "DELETE FROM students WHERE student_code = 'UC-2'").returncode == 0
        r = run(*approve, "-f", back)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute(old).fetchone() == before
            assert c.execute("SELECT is_nullable FROM information_schema.columns WHERE table_name = 'students' AND column_name = 'guardian_name'").fetchone() == ("NO",)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
