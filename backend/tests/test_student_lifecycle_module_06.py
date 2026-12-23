"""Module 06 - Student profile and lifecycle (Dec 2026).

Statuses Active / Inactive / Completed / Dropout, the legacy status Left, reasons and history, permissions, seats on return,
removal from a batch, protected profile fields, list filters, reports, and the migration for both API role names.
All data is synthetic; the database is the suite's throwaway local PostgreSQL.
"""
import os
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db_target
from app.common import today
from app.db import engine
from conftest import TEST_DATABASE_URL, ok
from test_academics_module_04 import SQL, admit, batch, error, left, limit, new_course, q, try_admit
from test_schema_drift import LATER_M08, LATER_PWRESET, drift, without

WHY = "Family moved to Pune"
EDITOR = ["students.view", "students.edit"]


def status(api, code, to, reason=WHY, **more):
    return api.post(f"/students/{code}/status", json={"status": to, "reason": reason} | more)


def now_is(code):
    return q("SELECT status FROM students WHERE student_code = :c", c=code)


def make_left(code):
    """A student from before Module 06. The API can't create one any more."""
    with engine.begin() as c:
        c.execute(text("UPDATE students SET status = 'Left' WHERE student_code = :c"), {"c": code})


def profile(api, code):
    return ok(api.get(f"/students/{code}/profile"))


def codes(api, **params):
    return [s["code"] for s in ok(api.get("/students", params=params))["items"]]


@pytest.fixture
def cit(admin):
    c = new_course(admin)
    return c | {"a": batch(admin, c, "08:00", "09:00"), "b": batch(admin, c, "09:00", "10:00")}


# ----------------------------------------------------------------- statuses, reason, history


@pytest.mark.parametrize("to", ["Inactive", "Completed", "Dropout"])
def test_an_active_student_stops_and_keeps_the_full_profile(admin, cit, to):
    [code] = admit(admin, cit, cit["a"])
    p = profile(admin, code)
    assert (p["student"]["status"], p["holds_seat"], p["status_history"], p["status_since"]) == ("Active", True, [], None)
    ok(status(admin, code, to))
    p = profile(admin, code)
    assert p["student"]["status"] == to and not p["holds_seat"] and p["student"]["time_slot"]["id"] == cit["a"]["id"]
    [h] = p["status_history"]
    assert (h["from"], h["to"], h["kind"], h["reason"], h["by"]["name"]) == ("Active", to, "change", WHY, "Rakesh Verma")
    assert h["at"] == p["status_since"] and p["last_change"]["by"]["name"] == p["created"]["by"]["name"] == "Rakesh Verma"
    assert len(p["receipts"]) == 1 and p["fees"]["net_fee"] == "5000.00"  # money and receipts are untouched and readable
    assert p["enquiry"]["course"] == "MS-CIT" and p["enquiry"]["code"].startswith("EQ-") and p["enquiry"]["date"]


def test_history_keeps_every_step(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    for to in ("Inactive", "Active", "Completed", "Dropout", "Active"):
        ok(status(admin, code, to))
    h = ok(admin.get(f"/students/{code}/status-history"))
    assert h["status"] == "Active"
    assert [(x["from"], x["to"], x["kind"]) for x in reversed(h["items"])] == [
        ("Active", "Inactive", "change"), ("Inactive", "Active", "restore"), ("Active", "Completed", "change"),
        ("Completed", "Dropout", "correction"), ("Dropout", "Active", "correction")]


@pytest.mark.parametrize("body", [{"status": "Inactive"}, {"status": "Inactive", "reason": None}, {"status": "Inactive", "reason": "    "},
                                  {"status": "Inactive", "reason": "abc"}, {"status": "Left", "reason": WHY}, {"status": "ACTIVE", "reason": WHY},
                                  {"status": "Archived", "reason": WHY}, {"reason": WHY}, {"status": "Inactive", "reason": WHY, "changed_by": 1}])
def test_bad_status_requests_are_refused(admin, cit, body):
    [code] = admit(admin, cit, cit["a"])
    assert admin.post(f"/students/{code}/status", json=body).status_code == 422
    assert now_is(code) == "Active" and ok(admin.get(f"/students/{code}/status-history"))["items"] == []


def test_same_status_and_a_needless_batch_are_refused(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    assert error(status(admin, code, "Active")) == (409, "INVALID_STATUS_CHANGE")
    assert error(status(admin, code, "Inactive", time_slot_id=cit["b"]["id"])) == (400, "BATCH_NOT_NEEDED")
    assert now_is(code) == "Active"


def test_older_clients_still_complete_with_a_reason(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    assert admin.post(f"/students/{code}/mark-completed", json={}).status_code == 422
    assert ok(admin.post(f"/students/{code}/mark-completed", json={"reason": "Course finished"}))["status"] == "Completed"


def test_fees_and_course_length_never_change_a_status(admin, cit):
    [code] = admit(admin, cit, cit["a"])  # paid in full at admission
    with engine.begin() as c:
        c.execute(text("UPDATE students SET admission_date = admission_date - 700"))
        c.execute(text("UPDATE time_slots SET end_date = current_date - 30"))
    ok(admin.post(f"/courses/{cit['id']}/deactivate"))
    assert profile(admin, code)["student"]["status"] == "Active"


def test_concurrent_changes_record_one_true_history(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    with ThreadPoolExecutor(4) as pool:
        got = sorted(r.status_code for r in pool.map(lambda _: status(admin, code, "Inactive"), range(4)))
    assert got == [200, 409, 409, 409] and len(ok(admin.get(f"/students/{code}/status-history"))["items"]) == 1


# ----------------------------------------------------------------- the legacy status Left


def test_left_is_kept_and_only_the_admin_corrects_it_deliberately(admin, cit, make_staff):
    code, other, third = admit(admin, cit, cit["a"], 3)
    make_left(code), make_left(third)
    editor = make_staff(EDITOR)
    for to in ("Active", "Inactive", "Completed", "Dropout"):
        assert error(status(editor, code, to)) == (403, "ADMIN_ONLY")
        assert status(admin, code, to, reason=None).status_code == 422
    ok(status(admin, third, "Dropout", "Checked in the 2025 register"))  # one student, with a reason; the others stay Left
    [h] = ok(admin.get(f"/students/{third}/status-history"))["items"]
    assert (h["from"], h["to"], h["kind"], h["reason"]) == ("Left", "Dropout", "correction", "Checked in the 2025 register")
    ok(admin.post(f"/students/{third}/archive", json={"reason": "Only for this test"}))
    assert error(admin.post(f"/students/{other}/mark-left", json={"reason": WHY})) == (409, "LEFT_IS_LEGACY")
    assert (now_is(code), now_is(other)) == ("Left", "Active")
    assert codes(admin, status="Left") == codes(admin, state="inactive") == [code]
    p = profile(admin, code)
    assert p["student"]["status"] == "Left" and not p["holds_seat"] and len(p["receipts"]) == 1
    ok(admin.patch(f"/students/{code}", json={"address": "New address"}))  # contact details can still be corrected
    assert now_is(code) == "Left"


def test_changes_from_before_module_06_are_in_the_history(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    make_left(code)
    with engine.begin() as c:  # as the older release wrote it: no "kind"
        c.execute(text("INSERT INTO audit_logs (category, action, entity_type, entity_id, summary, before_data, after_data, reason) VALUES "
                       "('Business', 'STUDENT_STATUS_CHANGED', 'Student', :c, 'x marked Left', '{\"status\": \"Active\"}', '{\"status\": \"Left\"}', 'Moved away')"), {"c": code})
    [h] = ok(admin.get(f"/students/{code}/status-history"))["items"]
    assert (h["from"], h["to"], h["kind"], h["reason"], h["by"]) == ("Active", "Left", "change", "Moved away", None)


# ----------------------------------------------------------------- permissions


def test_staff_need_the_edit_right_and_only_the_admin_restores_or_corrects(admin, cit, make_staff, client):
    a, b = admit(admin, cit, cit["a"], 2)
    viewer, editor = make_staff(["students.view", "fees.view", "reports.view"]), make_staff(EDITOR)
    assert status(viewer, a, "Inactive").status_code == 403 and now_is(a) == "Active"
    assert client.post(f"/api/v1/students/{a}/status", json={"status": "Inactive", "reason": WHY}).status_code == 401
    ok(status(editor, a, "Inactive"))
    ok(status(editor, b, "Completed"))
    for code, to in ((a, "Active"), (a, "Dropout"), (b, "Active"), (b, "Inactive")):
        assert error(status(editor, code, to)) == (403, "ADMIN_ONLY")
    assert error(editor.get(f"/students/{a}/reactivation")) == (403, "ADMIN_ONLY")
    assert (now_is(a), now_is(b)) == ("Inactive", "Completed")
    ok(status(admin, a, "Active"))
    ok(status(admin, b, "Dropout"))
    assert (now_is(a), now_is(b)) == ("Active", "Dropout")
    assert len(ok(viewer.get(f"/students/{a}/status-history"))["items"]) == 2  # reading needs students.view
    assert make_staff(["fees.view"]).get(f"/students/{a}/status-history").status_code == 403


def test_archived_and_unknown_students(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    ok(admin.post(f"/students/{code}/archive", json={"reason": "Duplicate record"}))
    assert status(admin, code, "Inactive").status_code == 404 and status(admin, "UC-0", "Inactive").status_code == 404


def test_fee_figures_need_a_fee_right(admin, cit, make_staff):
    [code] = admit(admin, cit, cit["a"])
    plain, fees = make_staff(EDITOR), make_staff(["students.view", "fees.collect"])
    [r] = ok(plain.get("/students"))["items"]
    assert all(r[k] is None for k in ("net_fee", "paid", "balance", "paid_pct", "fee_state", "next_due")) and r["mobile"]
    for s in (ok(plain.get(f"/students/{code}")), profile(plain, code)["student"], ok(plain.patch(f"/students/{code}", json={"address": "Elsewhere"}))):
        assert s["agreed_fee"] is s["discount"] is s["net_fee"] is None
    assert plain.get("/students", params={"fee_status": "Overdue"}).status_code == 403
    assert ok(fees.get("/students"))["items"][0]["net_fee"] == "5000.00" and ok(fees.get(f"/students/{code}"))["net_fee"] == "5000.00"


def test_profile_holds_no_secret(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    text_ = admin.get(f"/students/{code}/profile").text.lower()
    assert not any(w in text_ for w in ("password", "token", "recovery", "storage_key", "enc_key", "ip_address", "user_agent"))


# ----------------------------------------------------------------- profile editing


def test_editable_fields_are_saved_with_old_and_new_value(admin, cit, make_staff):
    [code] = admit(admin, cit, cit["a"])
    editor = make_staff(EDITOR, "desk")
    body = {"mobile": "9876500001", "whatsapp_number": "9876500002", "parent_mobile": "9876500003", "address": "7 Station Road", "education_qualification": "HSC"}
    s = ok(editor.patch(f"/students/{code}", json=body))
    assert {k: s[k] for k in body} == body
    p = profile(editor, code)
    entry = next(a for a in p["activity"] if a["action"] == "STUDENT_UPDATED")
    assert {c["field"]: c["to"] for c in entry["changes"]} == {"Mobile": "9876500001", "WhatsApp": "9876500002", "Parent mobile": "9876500003",
                                                               "Address": "7 Station Road", "Qualification": "HSC"}
    assert entry["by"]["name"] == p["last_change"]["by"]["name"] == "Desk"
    assert make_staff(["students.view"]).patch(f"/students/{code}", json={"address": "x"}).status_code == 403


@pytest.mark.parametrize("field,value", [("code", "UC-1"), ("student_code", "UC-1"), ("admission_date", "2020-01-01"), ("enquiry_id", 1), ("enquiry", "EQ-1"),
                                         ("course_id", 1), ("status", "Completed"), ("time_slot_id", 1), ("net_fee", "1"), ("agreed_fee", "1"), ("discount", "1"),
                                         ("created_by", 1), ("photo_file_id", 1), ("deleted_at", None)])
def test_protected_fields_are_refused_for_everyone(admin, cit, make_staff, field, value):
    [code] = admit(admin, cit, cit["a"])
    before = ok(admin.get(f"/students/{code}"))
    for api in (admin, make_staff(EDITOR)):
        assert api.patch(f"/students/{code}", json={"address": "Changed", field: value}).status_code == 422
    assert ok(admin.get(f"/students/{code}")) == before  # the allowed field of the same request is not saved either


def test_activity_tells_the_whole_story(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    ok(admin.post(f"/students/{code}/change-time-slot", json={"time_slot_id": cit["b"]["id"], "reason": "Evening job"}))
    ok(status(admin, code, "Inactive"))
    acts = {a.get("action") or a["type"]: a for a in profile(admin, code)["activity"]}
    assert {"STUDENT_CREATED", "STUDENT_TIME_SLOT_CHANGED", "STUDENT_STATUS_CHANGED", "payment"} <= set(acts)
    assert acts["STUDENT_TIME_SLOT_CHANGED"]["changes"] == [{"field": "Batch", "from": "08:00-09:00", "to": "09:00-10:00"}]
    assert acts["STUDENT_STATUS_CHANGED"]["changes"] == [{"field": "Status", "from": "Active", "to": "Inactive"}]
    assert acts["payment"]["ref"].startswith("RCP") and all(a["at"] and a["by"] for a in acts.values())


# ----------------------------------------------------------------- seats


def test_only_active_students_hold_a_seat(admin, cit):
    a, b, c, d, e = admit(admin, cit, cit["a"], 5)
    assert left(admin, cit["a"]) == [45]
    ok(status(admin, a, "Inactive")), ok(status(admin, b, "Completed")), ok(status(admin, c, "Dropout"))
    make_left(d)
    assert left(admin, cit["a"]) == [49]
    ok(status(admin, a, "Active"))
    assert left(admin, cit["a"]) == [48]


def test_return_needs_a_free_seat_and_a_refusal_changes_nothing(admin, cit):
    limit(admin, 1, 8)
    [code] = admit(admin, cit, cit["a"])
    ok(status(admin, code, "Inactive"))
    can = ok(admin.get(f"/students/{code}/reactivation"))
    assert can["eligible"] and can["seats_left"] == 1 and can["reason"] is None
    admit(admin, cit, cit["a"])  # somebody else takes the seat
    can = ok(admin.get(f"/students/{code}/reactivation"))
    assert not can["eligible"] and "No seat is free" in can["reason"]
    state = lambda: (now_is(code), q("SELECT count(*) FROM audit_logs"), q("SELECT count(*) FROM student_time_slot_history"),  # noqa: E731
                     q("SELECT time_slot_id FROM students WHERE student_code = :c", c=code))
    before = state()
    assert error(status(admin, code, "Active")) == (409, "BATCH_FULL")
    assert state() == before
    assert ok(admin.get(f"/students/{code}/reactivation", params={"time_slot_id": cit["b"]["id"]}))["eligible"]
    s = ok(status(admin, code, "Active", time_slot_id=cit["b"]["id"]))  # the way back: another batch, in one step
    assert (s["status"], s["time_slot"]["id"]) == ("Active", cit["b"]["id"])
    assert ok(admin.get(f"/students/{code}/time-slot-history"))[0]["reason"] == WHY


def test_a_refused_batch_leaves_the_student_inactive(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    ok(status(admin, code, "Inactive"))
    foreign = batch(admin, new_course(admin, "Tally Prime"), "17:00", "18:00")
    for slot in (foreign["id"], 999999):
        assert error(status(admin, code, "Active", time_slot_id=slot)) == (400, "INVALID_TIME_SLOT")
    limit(admin, 0, 9)
    assert error(status(admin, code, "Active", time_slot_id=cit["b"]["id"])) == (409, "BATCH_FULL")
    assert now_is(code) == "Inactive" and q("SELECT count(*) FROM student_time_slot_history") == 0


def test_the_last_seat_goes_to_one_returning_student(admin, cit):
    people = admit(admin, cit, cit["a"], 3)
    for c in people:
        ok(status(admin, c, "Inactive"))
    limit(admin, 1, 8)
    with ThreadPoolExecutor(3) as pool:
        got = sorted(r.status_code for r in pool.map(lambda c: status(admin, c, "Active"), people))
    assert got == [200, 409, 409] and left(admin, cit["a"]) == [0]


def test_a_closed_batch_or_course_does_not_block_the_students_own_return(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    ok(status(admin, code, "Completed", "Marked by mistake"))
    ok(admin.post(f"/time-slots/{cit['a']['id']}/deactivate"))
    ok(admin.post(f"/courses/{cit['id']}/deactivate"))
    can = ok(admin.get(f"/students/{code}/reactivation"))
    assert can["eligible"] and {"This batch no longer takes new students.", "The course is inactive."} <= set(can["notes"])
    assert ok(status(admin, code, "Active"))["status"] == "Active"


@pytest.mark.parametrize("to", ["Inactive", "Dropout"])
def test_no_new_batch_and_no_new_admission_without_the_admin(admin, cit, make_staff, to):
    [code] = admit(admin, cit, cit["a"])
    ok(status(admin, code, to))
    assert error(admin.post(f"/students/{code}/change-time-slot", json={"time_slot_id": cit["b"]["id"]})) == (409, "STUDENT_NOT_ACTIVE")
    tally = new_course(admin, "Tally Prime")
    slot = batch(admin, tally, "17:00", "18:00")
    mobile = ok(admin.get(f"/students/{code}"))["mobile"]
    e = ok(admin.post("/enquiries", json={"student_name": "Test Again", "mobile": mobile, "course_id": tally["id"]}), 201)["code"]
    desk = make_staff(["students.view", "students.create"])
    r = try_admit(desk, tally, slot, (e, "Test Again", mobile))
    assert error(r) == (409, "DUPLICATE_ADMISSION_WARNING") and to in r.json()["error"]["message"]
    assert r.json()["error"]["details"]["matches"][0]["code"] == code
    body = {"full_name": "Test Again", "dob": "2005-04-10", "gender": "Male", "mobile": mobile, "address": "12 Civil Lines", "course_id": tally["id"],
            "time_slot_id": slot["id"], "discount": "0", "paid_now": "5000", "payment_mode": "Cash", "installments": [], "duplicate_override_reason": "New course agreed"}
    assert desk.post(f"/enquiries/{e}/convert", json=body).status_code == 403
    assert admin.post(f"/enquiries/{e}/convert", json=body).status_code == 201
    assert now_is(code) == to


def test_a_sibling_or_an_active_student_is_not_stopped(admin, cit):
    a, b = admit(admin, cit, cit["a"], 2)
    ok(status(admin, a, "Dropout"))
    tally = new_course(admin, "Tally Prime")
    slot = batch(admin, tally, "17:00", "18:00")
    for code, dob in ((a, "2009-01-01"), (b, "2005-04-10")):  # same number, other person; same person, still Active
        mobile = ok(admin.get(f"/students/{code}"))["mobile"]
        e = ok(admin.post("/enquiries", json={"student_name": "Test Again", "mobile": mobile, "course_id": tally["id"]}), 201)["code"]
        ok(admin.post(f"/enquiries/{e}/convert", json={
            "full_name": "Test Again", "dob": dob, "gender": "Male", "mobile": mobile, "address": "12 Civil Lines", "course_id": tally["id"],
            "time_slot_id": slot["id"], "discount": "0", "paid_now": "5000", "payment_mode": "Cash", "installments": []}), 201)


# ----------------------------------------------------------------- removal from a batch


def remove(api, code, reason="Course is over"):
    return api.post(f"/students/{code}/remove-from-batch", json={"reason": reason})


def finish(admin, code, how):
    make_left(code) if how == "Left" else ok(status(admin, code, how))


@pytest.mark.parametrize("how", ["Completed", "Left"])
def test_removal_empties_the_place_and_keeps_everything_else(admin, cit, make_staff, how):
    limit(admin, 1, 8)
    [code] = admit(admin, cit, cit["a"])
    assert left(admin, cit["a"]) == [0]
    finish(admin, code, how)
    assert left(admin, cit["a"]) == [1]  # the seat is free from the moment the student is not Active
    before, money_before = profile(admin, code), [q(f"SELECT count(*) FROM {t}") for t in ("student_payments", "fee_receipts", "student_installments", "students")]
    s = ok(remove(make_staff(EDITOR), code))
    assert s["batch_removed_at"] and s["status"] == how and s["time_slot"]["id"] == cit["a"]["id"]  # the last batch stays known
    assert left(admin, cit["a"]) == [1]  # not freed twice
    after = profile(admin, code)
    assert after["receipts"] == before["receipts"] and after["payments"] == before["payments"] and after["fees"] == before["fees"]
    assert [q(f"SELECT count(*) FROM {t}") for t in ("student_payments", "fee_receipts", "student_installments", "students")] == money_before
    assert ok(admin.get(f"/receipts/{after['receipts'][0]['receipt_no']}"))
    top = after["activity"][0]
    assert (top["action"], top["note"], top["changes"]) == ("STUDENT_BATCH_REMOVED", "Course is over", [{"field": "Batch", "from": "08:00-09:00", "to": None}])
    h = ok(admin.get(f"/students/{code}/time-slot-history"))[0]
    assert (h["from"], h["to"], h["reason"]) == ("08:00-09:00", None, "Course is over")
    assert codes(admin, time_slot_id=cit["a"]["id"]) == [] and codes(admin) == [code]
    assert rep(admin, "batch-wise", q="08:00")["items"][0]["registered"] == 0 and rep(admin, "lifecycle-batch")["items"] == []
    assert rep(admin, "lifecycle-course")["items"][0]["students"] == 1 and rep(admin, "admissions")["items"][0]["batch"] == "08:00-09:00"
    assert rep(admin, "student-list")["items"][0]["time_slot"] == "Removed (last: 08:00-09:00)"
    admit(admin, cit, cit["a"])  # the place can be used again
    assert error(remove(admin, code)) == (409, "NOT_IN_A_BATCH")


@pytest.mark.parametrize("how", ["Active", "Inactive", "Dropout"])
def test_other_statuses_are_not_removed(admin, cit, how):
    [code] = admit(admin, cit, cit["a"])
    if how != "Active":
        ok(status(admin, code, how))
    assert error(remove(admin, code)) == (409, "BATCH_REMOVAL_NOT_ALLOWED")
    assert ok(admin.get(f"/students/{code}"))["batch_removed_at"] is None


def test_removal_needs_a_reason_and_the_edit_right(admin, cit, make_staff):
    [code] = admit(admin, cit, cit["a"])
    ok(status(admin, code, "Completed"))
    assert admin.post(f"/students/{code}/remove-from-batch", json={}).status_code == 422 and remove(admin, code, "abc").status_code == 422
    assert remove(make_staff(["students.view", "fees.collect"]), code).status_code == 403
    assert ok(admin.get(f"/students/{code}"))["batch_removed_at"] is None


def test_a_removed_student_can_still_pay_and_get_a_receipt(admin, cit):
    e = ok(admin.post("/enquiries", json={"student_name": "Part Payer", "mobile": "9812345678", "course_id": cit["id"]}), 201)["code"]
    code = ok(admin.post(f"/enquiries/{e}/convert", json={
        "full_name": "Part Payer", "dob": "2005-04-10", "gender": "Male", "mobile": "9812345678", "address": "12 Civil Lines", "course_id": cit["id"], "time_slot_id": cit["a"]["id"],
        "discount": "0", "paid_now": "1000", "payment_mode": "Cash", "installments": [{"due_date": today().isoformat(), "amount": "4000"}]}), 201)["student"]["code"]
    ok(status(admin, code, "Completed"))
    ok(remove(admin, code))
    paid = ok(admin.post(f"/fees/students/{code}/payments", json={"amount": "4000", "payment_mode": "Cash"}, headers={"Idempotency-Key": "m06-pay"}), 201)
    assert "RCP" in str(paid) and profile(admin, code)["fees"]["balance"] == "0.00"


def test_a_removed_student_returns_only_into_a_free_seat(admin, cit):
    limit(admin, 1, 8)
    [code] = admit(admin, cit, cit["a"])
    ok(status(admin, code, "Completed"))
    ok(remove(admin, code))
    [other] = admit(admin, cit, cit["a"])
    before = (now_is(code), q("SELECT batch_removed_at FROM students WHERE student_code = :c", c=code), q("SELECT count(*) FROM audit_logs"))
    assert not ok(admin.get(f"/students/{code}/reactivation"))["eligible"]
    assert error(status(admin, code, "Active")) == (409, "BATCH_FULL")
    assert (now_is(code), q("SELECT batch_removed_at FROM students WHERE student_code = :c", c=code), q("SELECT count(*) FROM audit_logs")) == before
    ok(status(admin, other, "Inactive"))
    can = ok(admin.get(f"/students/{code}/reactivation"))
    assert can["eligible"] and "The student was removed from the batch and returns to it." in can["notes"]
    s = ok(status(admin, code, "Active"))
    assert (s["status"], s["batch_removed_at"], left(admin, cit["a"])) == ("Active", None, [0])
    h = ok(admin.get(f"/students/{code}/time-slot-history"))
    assert [(x["from"], x["to"]) for x in h] == [(None, "08:00-09:00"), ("08:00-09:00", None)]


def test_a_mistaken_removal_can_be_undone(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    ok(status(admin, code, "Completed"))
    ok(remove(admin, code))
    s = ok(admin.post(f"/students/{code}/change-time-slot", json={"time_slot_id": cit["a"]["id"], "reason": "Removed by mistake"}))
    assert (s["status"], s["batch_removed_at"]) == ("Completed", None) and codes(admin, time_slot_id=cit["a"]["id"]) == [code]


# ----------------------------------------------------------------- list


@pytest.fixture
def five(admin, cit):
    """One student per status, in this order of admission."""
    names = ("Active", "Inactive", "Completed", "Dropout", "Left")
    people = dict(zip(names, admit(admin, cit, cit["a"], 5)))
    for to in names[1:4]:
        ok(status(admin, people[to], to))
    make_left(people["Left"])
    return people | {"cit": cit}


def test_list_filters_and_counts(admin, five):
    names = ("Active", "Inactive", "Completed", "Dropout", "Left")
    for s in names:
        assert codes(admin, status=s) == [five[s]]
    assert codes(admin, state="active") == [five["Active"]] and set(codes(admin, state="inactive")) == {five[s] for s in names[1:]}
    assert ok(admin.get("/students"))["counts"] == {"total": 5, "active": 1, "by_status": dict.fromkeys(names, 1)}
    cit = five["cit"]
    assert len(codes(admin, course_id=cit["id"])) == len(codes(admin, time_slot_id=cit["a"]["id"])) == 5 and codes(admin, time_slot_id=cit["b"]["id"]) == []
    with engine.begin() as c:
        c.execute(text("UPDATE students SET admission_date = :d WHERE student_code = :s"), {"d": today() - timedelta(days=40), "s": five["Dropout"]})
    day = lambda n: (today() - timedelta(days=n)).isoformat()  # noqa: E731
    assert codes(admin, admitted_to=day(40)) == [five["Dropout"]] == codes(admin, admitted_from=day(40), admitted_to=day(1))
    assert len(codes(admin, admitted_from=day(39))) == 4 and codes(admin, admitted_from=day(39), status="Dropout") == []
    assert admin.get("/students", params={"admitted_from": day(1), "admitted_to": day(2)}).status_code == 400
    assert admin.get("/students", params={"status": "Archived"}).status_code == 422


def test_search_and_stable_pages(admin, five):
    s = ok(admin.get(f"/students/{five['Dropout']}"))
    for term in (s["full_name"], s["full_name"].lower(), s["code"], s["mobile"], s["mobile"][-5:]):
        assert five["Dropout"] in codes(admin, q=term), term
    assert codes(admin, q=s["code"]) == [five["Dropout"]] and codes(admin, q="nobody%") == []
    with engine.begin() as c:
        c.execute(text("UPDATE students SET full_name = 'Same Name', created_at = now()"))  # everything equal: the id decides
    for sort in ("newest", "oldest", "name", "code"):
        pages = [codes(admin, sort=sort, page=p, page_size=2) for p in (1, 2, 3)]
        flat = sum(pages, [])
        assert len(set(flat)) == 5 and flat == codes(admin, sort=sort)
    assert codes(admin, sort="code") == sorted(codes(admin)) and admin.get("/students", params={"sort": "mobile"}).status_code == 422


# ----------------------------------------------------------------- reports


def rep(api, slug, **params):
    return ok(api.get(f"/reports/{slug}", params=params))


def test_reports_count_every_status_and_keep_left_apart(admin, five):
    rows = {r["status"]: r["students"] for r in rep(admin, "student-status")["items"]}
    assert rows == {"Active (holds a seat)": 1, "Inactive": 1, "Completed": 1, "Dropout": 1, "Left (legacy)": 1, "Archived (deleted history)": 0}
    each = {"active": 1, "inactive": 1, "completed": 1, "dropout": 1, "left": 1}
    for slug, name in (("lifecycle-course", {"course": "MS-CIT"}), ("lifecycle-batch", {"batch": "08:00-09:00"})):
        [r] = rep(admin, slug, course_id=five["cit"]["id"])["items"]
        assert r["students"] == 5 and (each | name).items() <= r.items()
    [r] = rep(admin, "admissions-course")["items"]
    assert r["admissions"] == 5 and each.items() <= r.items()  # a Dropout stays in the admission figures
    assert "legacy" in rep(admin, "lifecycle-course")["note"].lower()
    for slug in ("lifecycle-course", "lifecycle-batch"):
        assert admin.get(f"/reports/{slug}/export.xlsx").status_code == 200 and len(ok(admin.get(f"/reports/{slug}/export"))["items"]) == 1
    [b] = rep(admin, "batch-wise", q="08:00")["items"]
    assert (b["registered"], b["assigned"]) == (5, 1)


def test_student_list_report_has_the_date_of_the_status(admin, five):
    rows = {r["code"]: r for r in rep(admin, "student-list")["items"]}
    assert rows[five["Active"]]["status_since"] is None and rows[five["Left"]]["status_since"] is None  # unknown, so not invented
    assert rows[five["Dropout"]]["status_since"] and rows[five["Left"]]["status"] == "Left (legacy)"
    assert [r["code"] for r in rep(admin, "student-list", student_status="Dropout")["items"]] == [five["Dropout"]]
    assert len(rep(admin, "student-list", student_state="inactive")["items"]) == 4  # the list page's export sends the same filters
    assert rep(admin, "student-list", admitted_to=(today() - timedelta(days=1)).isoformat())["items"] == []


def test_lifecycle_reports_need_the_student_right(five, make_staff):
    r = make_staff(["reports.view"])
    for slug in ("lifecycle-course", "lifecycle-batch", "student-status"):
        assert r.get(f"/reports/{slug}").status_code == r.get(f"/reports/{slug}/export.xlsx").status_code == 403


# ----------------------------------------------------------------- migration and roles

OLD_ROWS = """
INSERT INTO courses (code, name, fee) VALUES ('ZZ', 'ZZ', 100);
INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, 'S', '08:00', '09:00', 'Mon', 5 FROM courses;
INSERT INTO enquiries (enquiry_code, student_name, mobile, status) SELECT 'EQ-' || n, 'Old', '900000000' || n, 'Converted' FROM generate_series(1, 4) n;
INSERT INTO students (student_code, enquiry_id, full_name, guardian_name, dob, mobile, address, course_id, time_slot_id, admission_date, agreed_fee, net_fee, status)
  SELECT 'UC-' || e.id, e.id, 'Old', 'G', '2000-01-01', e.mobile, 'A', c.id, t.id, '2026-01-01', 1, 1, (ARRAY['Active', 'Completed', 'Left', 'Left'])[row_number() OVER (ORDER BY e.id)]
  FROM enquiries e, courses c, time_slots t;
"""


@pytest.mark.parametrize("role", ["ims_api", "knowit_ims_api"])
def test_migration_is_repeat_safe_and_needs_no_new_rights(role, tmp_path):
    """Fresh-init schema + rights, Modules 01-04, then this one twice: no row changes, Left stays, the models match, the role can
    write the new statuses and not rewrite the history. Then the guarded rollback."""
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    psql = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    if not pg_bin or not psql.exists():
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "module 06 migration test")
    name = f"ims_m06_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        for r in ("ims_api", "knowit_ims_api"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,)).fetchone():
                c.execute(f"CREATE ROLE {r} NOLOGIN NOINHERIT")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "module 06 migration test")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}

    def run(*a):
        return subprocess.run([str(psql), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *map(str, a)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)

    def apply(*files):
        for f in files:
            r = run("-f", f)
            assert r.returncode == 0, f"{f.name}: {r.stderr[-800:]}"

    m01, m02, m03, m04, m06, back = (SQL / n for n in (
        "2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql", "2026-12-16_admission_module_03.sql", "2026-12-17_academics_module_04.sql",
        "2026-12-22_student_lifecycle_module_06.sql", "2026-12-22_student_lifecycle_module_06_ROLLBACK.sql"))
    security = SQL / "2026-11-23_lock_down_data_api.sql" if role == "ims_api" else SQL / "fresh-init" / "20_security.sql"
    rows = tmp_path / "rows.sql"
    rows.write_text(OLD_ROWS, encoding="utf-8")
    old = "SELECT (to_jsonb(s) - 'batch_removed_at')::text FROM students s ORDER BY id"
    try:
        apply(SQL / "fresh-init" / "10_schema.sql", security, rows, m01, m02, m03)
        r = run("-f", m06)  # refused before Module 04
        assert r.returncode != 0 and "IMS_M06_REFUSED" in r.stderr
        apply(m04)
        with psycopg.connect(target) as c:
            before = c.execute(old).fetchall()
            assert len(before) == 4
        apply(m06, m06)
        eng = create_engine(target.replace("postgresql://", "postgresql+psycopg://", 1))
        try:
            assert [p for p in without(drift(eng), LATER_M08, LATER_PWRESET) if "corrects_payment_id" not in p] == []  # Module 07 adds that column afterwards
        finally:
            eng.dispose()
        with psycopg.connect(target) as c:
            assert c.execute(old).fetchall() == before
            assert c.execute("SELECT count(*), count(batch_removed_at) FROM students WHERE status = 'Left'").fetchone() == (2, 0)
            c.execute(f"SET ROLE {role}")
            for s in ("Inactive", "Dropout"):
                c.execute("UPDATE students SET status = %s WHERE student_code = (SELECT min(student_code) FROM students)", (s,))
            c.execute("UPDATE students SET batch_removed_at = now() WHERE status = 'Left'")
            c.execute("INSERT INTO audit_logs (action, entity_type, entity_id, reason) VALUES ('STUDENT_STATUS_CHANGED', 'Student', 'UC-1', 'x')")
            assert c.execute("SELECT count(*) FROM audit_logs").fetchone()[0] >= 1
            c.execute("RESET ROLE")
            c.commit()
            for bad, why in (("UPDATE students SET status = 'Paused'", psycopg.errors.CheckViolation), ("UPDATE students SET status = 'Active'", psycopg.errors.CheckViolation), ("DELETE FROM students", psycopg.errors.InsufficientPrivilege),
                             ("UPDATE audit_logs SET reason = 'y'", psycopg.errors.InsufficientPrivilege), ("DELETE FROM audit_logs", psycopg.errors.InsufficientPrivilege)):
                c.execute(f"SET ROLE {role}")
                with pytest.raises(why):
                    c.execute(bad)
                c.rollback()
            for bad in ("UPDATE audit_logs SET reason = 'y'", "DELETE FROM audit_logs"):  # history can't be rewritten by the owner either
                with pytest.raises(psycopg.Error, match="IMS_AUDIT_LOG_APPEND_ONLY"):
                    c.execute(bad)
                c.rollback()
        approve = ("-c", "SET ims.student_lifecycle_m06_rollback_approval = 'LOCAL-TEST'")
        assert "IMS_M06_ROLLBACK_NOT_APPROVED" in run("-f", back).stderr
        assert "IMS_M06_ROLLBACK_BLOCKED" in run(*approve, "-f", back).stderr
        assert run("-c", "UPDATE students SET status = 'Active' WHERE status = 'Dropout'").returncode == 0
        assert "IMS_M06_ROLLBACK_BLOCKED" in run(*approve, "-f", back).stderr  # still: two students are removed from their batch
        assert run("-c", "UPDATE students SET batch_removed_at = NULL").returncode == 0
        r = run(*approve, "-f", back)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute("SELECT status, count(*) FROM students GROUP BY status ORDER BY status").fetchall() == [("Active", 1), ("Completed", 1), ("Left", 2)]
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute("UPDATE students SET status = 'Dropout'")
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
