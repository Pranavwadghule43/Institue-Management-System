"""Module 04 – Academics and batches (client final change list, pages 9-10, Dec 2026).

Covers durations, course names and generated short codes, deletion protection, sub-courses, the 14 + 13 timings, the
institute's computers shared by overlapping batches of all courses and days (decisions of 21 Dec 2026), simultaneous admissions,
batch changes and capacity changes, permissions, audit, and the migration for both API role names.
All data is synthetic; the database is the suite's throwaway local PostgreSQL.
"""
import os
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import time
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db_target
from app.course_names import COURSE_NAMES, base_code, looks_like, name_key
from app.db import engine
from app.seats import TEMPLATES, describe, hours_of
from conftest import TEST_DATABASE_URL, ok
from test_schema_drift import LATER_M08, LATER_PWRESET, drift, without

SQL = Path(__file__).resolve().parents[1] / "sql"
_people = iter(range(10_000))


def q(sql, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


def error(r):
    return r.status_code, r.json()["error"]["code"]


def new_course(api, name="MS-CIT", **over):
    return ok(api.post("/courses", json={"name": name, "duration_months": 3, "fee": "5000"} | over), 201)


def batch(api, course, start, end, capacity=50, **over):
    return ok(api.post("/time-slots", json={"course_id": course["id"], "name": f"{start}-{end}", "start_time": start, "end_time": end, "capacity": capacity} | over), 201)


def enquiry(api, course):
    n = next(_people)
    letters = "".join(chr(65 + int(d)) for d in f"{n:04d}")
    mobile = f"9{n:09d}"
    return ok(api.post("/enquiries", json={"student_name": f"Test {letters}", "mobile": mobile, "course_id": course["id"]}), 201)["code"], f"Test {letters}", mobile


def try_admit(api, course, slot, person=None):
    code, name, mobile = person or enquiry(api, course)
    return api.post(f"/enquiries/{code}/convert", json={
        "full_name": name, "dob": "2005-04-10", "gender": "Male", "mobile": mobile, "address": "12 Civil Lines", "course_id": course["id"],
        "time_slot_id": slot["id"], "discount": "0", "paid_now": "5000", "payment_mode": "Cash", "installments": []})


def admit(api, course, slot, n=1):
    return [ok(try_admit(api, course, slot), 201)["student"]["code"] for _ in range(n)]


def limit(api, seats, *hours, status=200):
    return ok(api.put("/seats", json={"hours": [{"hour": h, "seats": seats} for h in hours]}), status)


def left(api, *slots):
    by_id = {s["id"]: s["seats_left"] for s in ok(api.get("/time-slots"))}
    return [by_id[s["id"]] for s in slots]


@pytest.fixture
def cit(admin):
    """One course with 8-9, 9-10 and 8-10 batches."""
    c = new_course(admin)
    return c | {"a": batch(admin, c, "08:00", "09:00"), "b": batch(admin, c, "09:00", "10:00"), "ab": batch(admin, c, "08:00", "10:00")}


# ----------------------------------------------------------------- courses


@pytest.mark.parametrize("months", [*range(1, 13), 18])
def test_every_duration_is_accepted_and_kept(admin, months):
    c = new_course(admin, duration_months=months)
    assert ok(admin.get(f"/courses/{c['id']}"))["duration_months"] == months


@pytest.mark.parametrize("months", [0, 61, 2.5, None])
def test_impossible_durations_are_refused(admin, months):
    assert admin.post("/courses", json={"name": "MS-CIT", "duration_months": months, "fee": "1"}).status_code == 422


def test_names_are_offered_but_nothing_is_created(admin, make_staff):
    options = ok(make_staff([]).get("/academics/options"))
    assert options["course_names"] == list(COURSE_NAMES) and len(COURSE_NAMES) == 12
    assert ok(admin.get("/courses")) == [] and ok(admin.get("/time-slots")) == []


def test_short_code_is_generated_unique_and_never_lost(admin):
    a = new_course(admin, "Tally Prime with GST")
    b = new_course(admin, "Tally Prime for Professionals Grade")
    assert a["code"] == "TALLY-PG" and b["code"] == "TALLY-PPG"
    assert admin.delete(f"/courses/{a['id']}").status_code == 204
    again = new_course(admin, "Tally Prime with GST")  # the deleted course keeps its code
    assert again["code"] == "TALLY-PG-2"
    assert new_course(admin, "मराठी टायपिंग")["code"] == "COURSE" and new_course(admin, "संगणक")["code"] == "COURSE-2"
    old = new_course(admin, "Old course", code="legacy-7")  # older clients may still send one
    assert old["code"] == "LEGACY-7"
    for body in ({"fee": "1"}, {"code": None, "fee": "2"}):
        assert ok(admin.patch(f"/courses/{old['id']}", json=body))["code"] == "LEGACY-7"
    assert base_code("MS-CIT") == "MSCIT" and len(base_code("A" * 160)) <= 32


def test_same_course_in_another_spelling_is_refused(admin):
    c = new_course(admin, "Advance Excel")
    for name in ("advance  excel", "ADVANCE-EXCEL", "Advanced Excel"):
        assert error(admin.post("/courses", json={"name": name, "duration_months": 3, "fee": "1"})) == (409, "COURSE_EXISTS"), name
    ok(admin.post(f"/courses/{c['id']}/deactivate"))
    r = admin.post("/courses", json={"name": "Advance Excel", "duration_months": 3, "fee": "1"})
    assert error(r) == (409, "COURSE_EXISTS") and "Activate it instead" in r.json()["error"]["message"]


def test_a_probable_typing_mistake_needs_a_confirmation(admin):
    new_course(admin, "Marathi Typing")
    body = {"name": "Marathi Tying", "duration_months": 3, "fee": "1"}
    r = admin.post("/courses", json=body)
    assert error(r) == (409, "COURSE_NAME_SIMILAR") and r.json()["error"]["details"]["similar"] == ["Marathi Typing"]
    assert ok(admin.post("/courses", json=body | {"confirm_similar": True}), 201)["name"] == "Marathi Tying"


def test_the_offered_names_do_not_block_each_other():
    for i, a in enumerate(COURSE_NAMES):
        for b in COURSE_NAMES[i + 1:]:
            assert name_key(a) != name_key(b) and not looks_like(a, b), (a, b)
    assert not looks_like("Level 1", "Level 2")
    assert name_key("मराठी") != name_key("मराठा")  # vowel signs count


def test_renaming_checks_the_name_but_old_duplicates_stay_editable(admin):
    a, b = new_course(admin, "MS-CIT"), new_course(admin, "Data Entry")
    assert error(admin.patch(f"/courses/{b['id']}", json={"name": "ms cit"})) == (409, "COURSE_EXISTS")
    with engine.begin() as c:  # two courses with one name, from before Module 04
        c.execute(text("UPDATE courses SET name = 'MS-CIT' WHERE id = :i"), {"i": b["id"]})
    assert ok(admin.patch(f"/courses/{b['id']}", json={"name": "MS-CIT", "fee": "7"}))["fee"] == "7.00"
    assert ok(admin.patch(f"/courses/{a['id']}", json={"name": "MS CIT 2026"}))["code"] == "MSCIT"


def test_two_people_adding_one_course_create_it_once(admin):
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: admin.post("/courses", json={"name": "AutoCAD", "duration_months": 3, "fee": "1"}).status_code, range(4)))
    assert sorted(results) == [201, 409, 409, 409]


def test_a_course_with_history_is_not_deleted(admin, cit):
    empty, asked = new_course(admin, "Photo Editing"), new_course(admin, "Corel Draw")
    enquiry(admin, asked)
    admit(admin, cit, cit["a"])
    assert error(admin.delete(f"/courses/{asked['id']}")) == (409, "COURSE_IN_USE")
    assert error(admin.delete(f"/courses/{cit['id']}")) == (409, "COURSE_IN_USE")
    assert admin.delete(f"/courses/{empty['id']}").status_code == 204
    assert q("SELECT count(*) FROM courses WHERE deleted_at IS NOT NULL") == 1  # kept in the database


def test_fee_and_duration_changes_do_not_touch_students(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    before = ok(admin.get(f"/fees/students/{code}/summary"))
    ok(admin.patch(f"/courses/{cit['id']}", json={"fee": "9999", "duration_months": 11}))
    assert ok(admin.get(f"/fees/students/{code}/summary")) == before


def test_an_inactive_course_takes_no_admission_and_keeps_its_students(admin, cit):
    [code] = admit(admin, cit, cit["a"])
    person = enquiry(admin, cit)
    ok(admin.post(f"/courses/{cit['id']}/deactivate"))
    assert try_admit(admin, cit, cit["a"], person).status_code == 400
    assert cit["id"] not in [c["id"] for c in ok(admin.get("/courses", params={"active": True}))]
    assert ok(admin.get(f"/students/{code}"))["course"]["id"] == cit["id"]
    assert error(admin.post("/time-slots", json={"course_id": cit["id"], "name": "x", "start_time": "12:00", "end_time": "13:00", "capacity": 1})) == (400, "COURSE_INACTIVE")


def test_sub_courses_repeat_only_across_courses(admin, cit):
    other = new_course(admin, "Data Entry")
    path = f"/courses/{cit['id']}/subtypes"
    s = ok(admin.post(path, json={"name": "English Typing", "fee": "100"}), 201)
    assert error(admin.post(path, json={"name": "english-typing"})) == (409, "SUBTYPE_EXISTS")
    ok(admin.post(f"/courses/{other['id']}/subtypes", json={"name": "English Typing"}), 201)
    assert admin.post("/courses/999999/subtypes", json={"name": "x"}).status_code == 404
    assert ok(admin.patch(f"/course-subtypes/{s['id']}", json={"name": "English Typing", "fee": "120"}))["fee"] == "120.00"


# ----------------------------------------------------------------- timings


def test_the_27_timings_match_the_client_list(admin):
    single = [t for t in TEMPLATES if t["kind"] == "single"]
    double = [t for t in TEMPLATES if t["kind"] == "double"]
    assert len(single) == 14 and len(double) == 13
    assert [t["start_time"] for t in single] == [f"{h:02d}:00" for h in range(8, 22)]
    assert [t["start_time"] for t in double] == [f"{h:02d}:00" for h in range(8, 21)]

    def per_category(rows):
        return {c: [t["start_time"][:2] for t in rows if t["category"] == c] for c in ("Morning", "Afternoon", "Evening", "Night")}
    assert per_category(single) == {"Morning": ["08", "09", "10"], "Afternoon": ["11", "12", "13", "14"], "Evening": ["15", "16", "17", "18"], "Night": ["19", "20", "21"]}
    assert per_category(double) == {"Morning": ["08", "09", "10", "11"], "Afternoon": ["12", "13", "14", "15"], "Evening": ["16", "17", "18", "19"], "Night": ["20"]}
    assert single[0]["name"] == "Single - Morning Batch - 01" and single[-1]["timing"] == "9:00 PM – 10:00 PM"
    assert double[-1]["name"] == "Double - Night Batch - 01" and double[3]["timing"] == "11:00 AM – 1:00 PM"
    c = new_course(admin)
    for t in TEMPLATES:  # every one can really be saved, the 9-10 PM ones included
        s = batch(admin, c, t["start_time"], t["end_time"], name=t["name"])
        assert (s["kind"], s["category"], s["template"], s["timing"]) == (t["kind"], t["category"], t["name"], t["timing"])
        assert len(s["hours"]) == (1 if t["kind"] == "single" else 2)


def test_other_timings_are_custom_and_use_every_hour_they_touch(admin, cit):
    assert hours_of(time(8), time(9, 30)) == [8, 9] and hours_of(time(8, 30), time(9)) == [8] and hours_of(time(8, 30), time(11, 1)) == [8, 9, 10, 11]
    assert describe(time(8, 30), time(9, 30))["kind"] == "custom"
    s = batch(admin, cit, "08:00", "09:30")
    assert (s["kind"], s["template"], s["hours"]) == ("custom", None, [8, 9])
    assert ok(admin.patch(f"/time-slots/{s['id']}", json={"faculty": "A"}))["end_time"] == "09:30"  # not converted


@pytest.mark.parametrize("start,end", [("08:00", "08:00"), ("10:00", "09:00"), ("07:00", "08:00"), ("21:00", "22:01"), ("21:30", "23:00")])
def test_impossible_timings_are_refused(admin, cit, start, end):
    assert admin.post("/time-slots", json={"course_id": cit["id"], "name": "x", "start_time": start, "end_time": end, "capacity": 5}).status_code == 422


def test_one_active_batch_per_course_and_timing(admin, cit):
    body = {"course_id": cit["id"], "name": "Again", "start_time": "08:00", "end_time": "09:00", "capacity": 5}
    assert error(admin.post("/time-slots", json=body)) == (409, "TIME_SLOT_EXISTS")
    assert error(admin.post("/time-slots", json=body | {"days": "mon - sat"})) == (409, "TIME_SLOT_EXISTS")  # the same days, typed differently
    sub = ok(admin.post(f"/courses/{cit['id']}/subtypes", json={"name": "GST"}), 201)
    ok(admin.post("/time-slots", json=body | {"course_subtype_id": sub["id"]}), 201)  # another sub-course
    ok(admin.post("/time-slots", json=body | {"days": "Sun"}), 201)
    ok(admin.post("/time-slots", json=body | {"course_id": new_course(admin, "Data Entry")["id"]}), 201)
    assert error(admin.patch(f"/time-slots/{cit['b']['id']}", json={"start_time": "08:00", "end_time": "09:00"})) == (409, "TIME_SLOT_EXISTS")
    ok(admin.post(f"/time-slots/{cit['a']['id']}/deactivate"))
    ok(admin.post("/time-slots", json=body), 201)
    assert error(admin.post(f"/time-slots/{cit['a']['id']}/activate")) == (409, "TIME_SLOT_EXISTS")


def test_repeated_batches_from_before_stay_usable(admin, cit):
    with engine.begin() as c:
        c.execute(text("INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity, is_active) "
                       "VALUES (:c, 'Twin', '08:00', '09:00', 'Mon – Sat', 5, true)"), {"c": cit["id"]})
    twin = q("SELECT id FROM time_slots WHERE name = 'Twin'")
    assert ok(admin.patch(f"/time-slots/{twin}", json={"capacity": 6}))["capacity"] == 6
    admit(admin, cit, {"id": twin})


# ----------------------------------------------------------------- seats


def test_example_from_the_brief(admin, cit):
    """Capacity 10, 8-9 has 6 students, 9-10 has 4: 8-10 has 4 seats. After one double admission: 3, 5 and 3."""
    limit(admin, 10, 8, 9)
    admit(admin, cit, cit["a"], 6)
    admit(admin, cit, cit["b"], 4)
    assert left(admin, cit["a"], cit["b"], cit["ab"]) == [4, 6, 4]
    admit(admin, cit, cit["ab"])
    assert left(admin, cit["a"], cit["b"], cit["ab"]) == [3, 5, 3]
    seats = ok(admin.get("/seats"))
    by_hour = {h["hour"]: (h["seats"], h["used"], h["left"]) for h in seats["hours"]}
    assert by_hour[8] == (10, 7, 3) and by_hour[9] == (10, 5, 5) and by_hour[10] == (None, 0, None)
    assert seats["totals"] == {"hours_set": 2, "seats": 20, "used": 12, "left": 8}  # hours, not batches
    assert seats["students"] == 11 and seats["batches"] == {"active": 3, "full": 0, "single": 2, "double": 1, "custom": 0}


def test_a_full_hour_closes_every_batch_that_uses_it(admin, cit):
    limit(admin, 2, 8)
    admit(admin, cit, cit["ab"])
    admit(admin, cit, cit["a"])
    for slot in (cit["a"], cit["ab"]):
        r = try_admit(admin, cit, slot)
        assert error(r) == (409, "BATCH_FULL") and "8:00 AM – 9:00 AM" in r.json()["error"]["message"]
    admit(admin, cit, cit["b"])  # the other hour still has room
    rows = {s["id"]: s for s in ok(admin.get("/time-slots"))}
    assert rows[cit["ab"]["id"]]["is_full"] and rows[cit["ab"]["id"]]["limited_by_hour"] == "8:00 AM – 9:00 AM" and not rows[cit["b"]["id"]]["is_full"]


def test_without_a_shared_limit_only_the_batch_capacity_counts(admin, cit):
    ok(admin.patch(f"/time-slots/{cit['a']['id']}", json={"capacity": 1}))
    admit(admin, cit, cit["a"])
    admit(admin, cit, cit["ab"])
    assert left(admin, cit["a"], cit["ab"]) == [0, 49]
    r = try_admit(admin, cit, cit["a"])
    assert error(r) == (409, "BATCH_FULL") and r.json()["error"]["field_errors"]["time_slot_id"]


def test_all_courses_share_the_institute_computers(admin):
    """Decision 1 (21 Dec 2026): MS-CIT 8-9 with 3, Tally 8-10 with 4, Advance Excel 9-10 with 2 make 7 in 8-9 and 6 in 9-10,
    whichever course the screen is filtered by."""
    cit, tally, excel = new_course(admin, "MS-CIT"), new_course(admin, "Tally Prime"), new_course(admin, "Advance Excel")
    a, ab, b = batch(admin, cit, "08:00", "09:00"), batch(admin, tally, "08:00", "10:00"), batch(admin, excel, "09:00", "10:00")
    admit(admin, cit, a, 3), admit(admin, tally, ab, 4), admit(admin, excel, b, 2)
    whole = ok(admin.get("/seats"))
    assert [(h["hour"], h["used"]) for h in whole["hours"][:3]] == [(8, 7), (9, 6), (10, 0)] and whole["students"] == 9
    for course in (cit, tally, excel):
        narrowed = ok(admin.get("/seats", params={"course_id": course["id"]}))
        assert narrowed["hours"] == whole["hours"]  # the filter never changes the computers in use
    assert ok(admin.get("/seats", params={"course_id": tally["id"]}))["students"] == 4
    limit(admin, 8, 8, 9)
    assert left(admin, a, ab, b) == [1, 1, 2]  # the double batch gets the fewest of its two hours, never the sum
    admit(admin, excel, b)
    assert left(admin, a, ab, b) == [1, 1, 1]
    admit(admin, excel, b)  # 9-10 is full now: it closes the double batch although 8-9 has a seat
    assert left(admin, a, ab, b) == [1, 0, 0]
    assert error(try_admit(admin, tally, ab)) == (409, "BATCH_FULL")


def test_one_student_in_each_hour_they_use(admin, cit):
    """A 8-9, B 8-10, C 9-10: two in each hour, three students."""
    admit(admin, cit, cit["a"]), admit(admin, cit, cit["ab"]), admit(admin, cit, cit["b"])
    seats = ok(admin.get("/seats"))
    assert [h["used"] for h in seats["hours"][:3]] == [2, 2, 0] and seats["students"] == 3
    limit(admin, 3, 10)  # 10-11 is next to the batches, not part of them
    assert left(admin, cit["a"], cit["b"], cit["ab"]) == [49, 49, 49]  # one student each; 10-11 takes nothing


def test_every_day_shares_the_same_computers(admin, cit):
    """Decision 3: a Sunday 8-10 batch and a Mon-Sat 9-10 batch use the same 9-10 computers."""
    sunday = batch(admin, cit, "08:00", "10:00", days="Sunday")
    limit(admin, 1, 9)
    admit(admin, cit, sunday)
    assert left(admin, cit["b"]) == [0]
    assert error(try_admit(admin, cit, cit["b"])) == (409, "BATCH_FULL")


def test_course_seat_numbers_are_not_used(admin, cit):
    """Decision 1: a course row from earlier local data does not count, and the API no longer takes one."""
    with engine.begin() as c:
        c.execute(text("INSERT INTO seat_limits (course_id, hour, seats) VALUES (:c, 8, 0)"), {"c": cit["id"]})
    assert left(admin, cit["a"]) == [50]
    admit(admin, cit, cit["a"])
    assert admin.put("/seats", json={"course_id": cit["id"], "hours": [{"hour": 8, "seats": 1}]}).status_code == 422


def test_capacity_not_set_is_shown_as_pending(admin, cit):
    """Decision 4: no number is made up. Until the Admin enters one, only the batch capacity counts and the answer says so."""
    seats = ok(admin.get("/seats"))
    assert seats["configured"] == {"hours_set": 0, "all_hours": False}
    assert all(h["seats"] is None and not h["configured"] and h["left"] is None for h in seats["hours"])
    assert seats["totals"] == {"hours_set": 0, "seats": 0, "used": 0, "left": 0}
    assert [s["capacity_configured"] for s in (cit["a"], cit["ab"])] == [False, False]
    limit(admin, 5, 8)
    rows = {s["id"]: s for s in ok(admin.get("/time-slots"))}
    assert rows[cit["a"]["id"]]["capacity_configured"] and not rows[cit["ab"]["id"]]["capacity_configured"]  # 9-10 still not set
    assert ok(admin.get("/seats"))["configured"] == {"hours_set": 1, "all_hours": False}
    limit(admin, 5, *range(8, 22))
    assert ok(admin.get("/seats"))["configured"] == {"hours_set": 14, "all_hours": True}


def test_staff_cannot_admit_into_a_full_batch(admin, cit, make_staff):
    """Decision 2: no override for anyone; the Admin is refused in the tests above with the same check."""
    staff = make_staff(["students.view", "students.create", "students.edit"])
    limit(admin, 1, 8)
    admit(admin, cit, cit["a"])
    assert error(try_admit(staff, cit, cit["ab"], enquiry(admin, cit))) == (409, "BATCH_FULL")
    [code] = admit(admin, cit, cit["b"])
    assert error(staff.post(f"/students/{code}/change-time-slot", json={"time_slot_id": cit["ab"]["id"]})) == (409, "BATCH_FULL")
    assert error(admin.post(f"/students/{code}/change-time-slot", json={"time_slot_id": cit["ab"]["id"]})) == (409, "BATCH_FULL")


def test_who_holds_a_seat(admin, cit):
    a, b, c, d = admit(admin, cit, cit["a"], 4)  # fees and payment play no part
    assert left(admin, cit["a"]) == [46]
    ok(admin.post(f"/students/{a}/mark-completed", json={"reason": "Course finished"}))  # Module 06: every status change has a reason
    ok(admin.post(f"/students/{b}/status", json={"status": "Dropout", "reason": "Moved to another city"}))
    ok(admin.post(f"/students/{c}/archive", json={"reason": "Duplicate record"}))
    assert left(admin, cit["a"]) == [49]
    limit(admin, 1, 8)
    ok(admin.post(f"/time-slots/{cit['a']['id']}/deactivate"))  # the batch stops taking students, its own student stays seated
    assert error(try_admit(admin, cit, cit["ab"])) == (409, "BATCH_FULL")


def test_a_limit_below_the_students_removes_nobody(admin, cit):
    admit(admin, cit, cit["a"], 3)
    out = limit(admin, 2, 8)
    assert (out["hours"][0]["used"], out["hours"][0]["left"], out["hours"][0]["over_by"]) == (3, 0, 1)
    assert left(admin, cit["a"]) == [0] and q("SELECT count(*) FROM students WHERE status = 'Active'") == 3


def test_full_admission_leaves_nothing_behind(admin, cit):
    limit(admin, 0, 9)
    person = enquiry(admin, cit)
    tables = ("students", "student_installments", "student_payments", "fee_receipts")
    before = [q(f"SELECT count(*) FROM {t}") for t in tables]
    assert error(try_admit(admin, cit, cit["ab"], person)) == (409, "BATCH_FULL")
    assert [q(f"SELECT count(*) FROM {t}") for t in tables] == before
    assert ok(admin.get(f"/enquiries/{person[0]}"))["status"] != "Converted"
    ok(try_admit(admin, cit, cit["a"], person), 201)  # the same enquiry can go on with another batch


def test_retry_of_a_saved_admission_is_not_refused_when_the_batch_is_full(admin, cit):
    limit(admin, 1, 8)
    code, name, mobile = enquiry(admin, cit)
    body = {"full_name": name, "dob": "2005-04-10", "gender": "Male", "mobile": mobile, "address": "12 Civil Lines", "course_id": cit["id"],
            "time_slot_id": cit["a"]["id"], "discount": "0", "paid_now": "5000", "payment_mode": "Cash", "installments": []}
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    first = ok(admin.post(f"/enquiries/{code}/convert", json=body, headers=headers), 201)
    again = admin.post(f"/enquiries/{code}/convert", json=body, headers=headers)
    assert again.status_code in (200, 201) and again.json()["student"]["code"] == first["student"]["code"] and again.json()["replayed"]


# ----------------------------------------------------------------- simultaneous requests


@pytest.mark.parametrize("slots", [("a",) * 6, ("ab",) * 6, ("a", "ab", "b", "ab", "a", "b")], ids=["single", "double", "mixed"])
def test_simultaneous_admissions_never_exceed_the_hour(admin, cit, slots):
    limit(admin, 2, 8, 9)
    people = [enquiry(admin, cit) for _ in slots]
    with ThreadPoolExecutor(len(slots)) as pool:
        results = list(pool.map(lambda x: try_admit(admin, cit, cit[x[0]], x[1]), zip(slots, people)))
    assert {r.status_code for r in results} <= {201, 409}
    assert all(error(r) == (409, "BATCH_FULL") for r in results if r.status_code == 409)
    hours = ok(admin.get("/seats"))["hours"][:2]
    assert all(h["used"] <= 2 for h in hours) and hours[0]["used" if "a" in slots or "ab" in slots else "left"] == 2
    if len(set(slots)) == 1:
        assert sum(r.status_code == 201 for r in results) == 2


def test_the_last_seat_across_two_courses(admin, cit):
    other = new_course(admin, "Data Entry")
    slot = batch(admin, other, "08:00", "09:00")
    limit(admin, 1, 8)
    jobs = [(cit, cit["ab"], enquiry(admin, cit)), (other, slot, enquiry(admin, other))]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda j: try_admit(admin, *j).status_code, jobs))
    assert sorted(results) == [201, 409]


def test_simultaneous_moves_take_the_last_seat_once(admin, cit):
    evening = batch(admin, cit, "17:00", "18:00")
    codes = admit(admin, cit, cit["a"], 3)
    limit(admin, 1, 17)
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda c: admin.post(f"/students/{c}/change-time-slot", json={"time_slot_id": evening["id"]}).status_code, codes))
    assert sorted(results) == [200, 409, 409] and left(admin, evening) == [0]


def test_lowering_the_computers_while_admitting_never_overbooks(admin, cit):
    """Decision 4: a change of the computers waits for admissions in those hours and the other way round."""
    limit(admin, 3, 8)
    people = [enquiry(admin, cit) for _ in range(4)]
    jobs = [("seats", None)] + [("admit", p) for p in people]
    def run(job):
        kind, person = job
        return admin.put("/seats", json={"hours": [{"hour": 8, "seats": 1}]}) if kind == "seats" else try_admit(admin, cit, cit["a"], person)
    with ThreadPoolExecutor(len(jobs)) as pool:
        results = list(pool.map(run, jobs))
    assert results[0].status_code == 200 and {r.status_code for r in results[1:]} <= {201, 409}
    hour = ok(admin.get("/seats"))["hours"][0]
    assert hour["seats"] == 1 and hour["used"] <= 3 and hour["left"] == 0  # nobody removed; any extra came in before the change
    assert error(try_admit(admin, cit, cit["a"])) == (409, "BATCH_FULL")


def test_students_swapping_batches_at_the_same_time_do_not_block_each_other(admin, cit):
    evening = batch(admin, cit, "17:00", "19:00")
    ones, twos = admit(admin, cit, cit["ab"], 3), admit(admin, cit, evening, 3)
    jobs = [(c, evening["id"]) for c in ones] + [(c, cit["ab"]["id"]) for c in twos]
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda j: admin.post(f"/students/{j[0]}/change-time-slot", json={"time_slot_id": j[1]}).status_code, jobs))
    assert results == [200] * 6


# ----------------------------------------------------------------- batch change


def test_moving_between_overlapping_batches_keeps_the_shared_seat(admin, cit):
    limit(admin, 1, 8, 9)
    [code] = admit(admin, cit, cit["a"])
    path = f"/students/{code}/change-time-slot"
    ok(admin.post(path, json={"time_slot_id": cit["ab"]["id"], "reason": "Needs two hours"}))  # its own 8-9 seat is not in its way
    assert left(admin, cit["a"], cit["b"]) == [0, 0]
    ok(admin.post(path, json={"time_slot_id": cit["b"]["id"]}))  # 8-9 is free again
    assert left(admin, cit["a"], cit["b"]) == [1, 0]


def test_a_refused_move_changes_nothing(admin, cit):
    [code], _ = admit(admin, cit, cit["a"]), admit(admin, cit, cit["b"])
    limit(admin, 1, 9)
    r = admin.post(f"/students/{code}/change-time-slot", json={"time_slot_id": cit["ab"]["id"]})
    assert error(r) == (409, "BATCH_FULL")
    assert ok(admin.get(f"/students/{code}"))["time_slot"]["id"] == cit["a"]["id"]
    assert ok(admin.get(f"/students/{code}/time-slot-history")) == []
    assert q("SELECT count(*) FROM audit_logs WHERE action = 'STUDENT_TIME_SLOT_CHANGED'") == 0


def test_new_times_for_a_batch_need_seats_for_its_students(admin, cit):
    admit(admin, cit, cit["a"], 3)
    limit(admin, 2, 17)
    path = f"/time-slots/{cit['a']['id']}"
    assert error(admin.patch(path, json={"start_time": "17:00", "end_time": "18:00"})) == (409, "SEATS_NOT_AVAILABLE")
    assert ok(admin.get(path))["start_time"] == "08:00"
    limit(admin, 3, 17)
    assert ok(admin.patch(path, json={"start_time": "17:00", "end_time": "18:00"}))["seats_left"] == 0


# ----------------------------------------------------------------- permissions, validation, audit, reports


def test_only_the_admin_changes_the_computers(admin, cit, make_staff, client):
    """Decision 4: Staff see the numbers, even Staff who manage batches and courses can't change them."""
    body = {"hours": [{"hour": 8, "seats": 15}]}
    viewer, manager = make_staff(["students.create"]), make_staff(["batches.manage", "courses.manage"])
    for staff in (viewer, manager):
        assert error(staff.put("/seats", json=body)) == (403, "ADMIN_ONLY")
    assert ok(viewer.get("/seats"))["hours"][0]["seats"] is None and viewer.get("/time-slots").status_code == 200  # needed to admit
    assert ok(manager.post(f"/time-slots/{cit['a']['id']}/deactivate"))["is_active"] is False  # batches stay theirs
    assert ok(admin.put("/seats", json=body))["hours"][0]["seats"] == 15
    assert ok(viewer.get("/seats"))["hours"][0]["seats"] == 15
    assert client.get("/api/v1/seats").status_code == 401


@pytest.mark.parametrize("hours", [[], [{"hour": 7, "seats": 1}], [{"hour": 22, "seats": 1}], [{"hour": 8, "seats": -1}], [{"hour": 8, "seats": 1001}], [{"hour": 8}],
                                   [{"hour": 8, "seats": 1}, {"hour": 8, "seats": 2}]])
def test_bad_seat_numbers_are_refused(admin, hours):
    assert admin.put("/seats", json={"hours": hours}).status_code == 422


def test_seat_changes_are_in_the_audit_log(admin):
    limit(admin, 15, 8, 9)
    limit(admin, 15, 8, 9)  # nothing new, nothing logged
    limit(admin, 14, 8)
    with engine.connect() as c:
        rows = c.execute(text("SELECT before_data, after_data FROM audit_logs WHERE action = 'SEATS_PER_HOUR_CHANGED' ORDER BY id")).all()
    assert [tuple(r) for r in rows] == [({"8:00 AM – 9:00 AM": None, "9:00 AM – 10:00 AM": None}, {"8:00 AM – 9:00 AM": 15, "9:00 AM – 10:00 AM": 15}),
                                        ({"8:00 AM – 9:00 AM": 15}, {"8:00 AM – 9:00 AM": 14})]
    assert q("SELECT entity_id FROM audit_logs WHERE action = 'SEATS_PER_HOUR_CHANGED' ORDER BY id DESC LIMIT 1") == "INSTITUTE"


def test_batch_report_shows_the_same_seats(admin, cit):
    limit(admin, 2, 8)
    admit(admin, cit, cit["ab"])
    rows = {r["time_slot"]: r for r in ok(admin.get("/reports/batch-wise"))["items"]}
    assert [rows[n]["seats_left"] for n in ("08:00-09:00", "08:00-10:00", "09:00-10:00")] == [1, 1, 50]


# ----------------------------------------------------------------- migration


OLD_ROWS = """
INSERT INTO courses (code, name, fee) VALUES ('ZZ', 'ZZ', 100);
INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, n, s::time, e::time, 'Mon', 5
  FROM courses, (VALUES ('S', '08:00', '09:00'), ('Odd', '08:00', '09:30'), ('Last', '20:00', '21:00')) AS v(n, s, e);
"""


@pytest.mark.parametrize("role", ["ims_api", "knowit_ims_api"])
def test_fresh_install_and_migrations_for_both_api_roles(role, tmp_path):
    """Fresh-init schema + rights, then Modules 01-04 in order: old rows intact, the models match, the role can do exactly
    what the API needs (Module 02 rights included), the security file can run again, then the guarded rollback."""
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    psql = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    if not pg_bin or not psql.exists():
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "module 04 migration test")
    name = f"ims_m04_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        for r in ("ims_api", "knowit_ims_api"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,)).fetchone():
                c.execute(f"CREATE ROLE {r} NOLOGIN NOINHERIT")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "module 04 migration test")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}

    def run(*a):
        return subprocess.run([str(psql), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *map(str, a)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)

    def apply(*files):
        for f in files:
            r = run("-f", f)
            assert r.returncode == 0, f"{f.name}: {r.stderr[-800:]}"

    m01, m02, m03, m04, back = (SQL / n for n in ("2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql", "2026-12-16_admission_module_03.sql",
                                                  "2026-12-17_academics_module_04.sql", "2026-12-17_academics_module_04_ROLLBACK.sql"))
    security = SQL / "2026-11-23_lock_down_data_api.sql" if role == "ims_api" else SQL / "fresh-init" / "20_security.sql"
    rows = tmp_path / "rows.sql"
    rows.write_text(OLD_ROWS, encoding="utf-8")
    old = "SELECT t.*, c.code FROM time_slots t JOIN courses c ON c.id = t.course_id ORDER BY t.id"
    try:
        apply(SQL / "fresh-init" / "10_schema.sql", security, rows, m01, m02)
        with psycopg.connect(target) as c:
            before = c.execute(old).fetchall()
        r = run("-f", m04)  # refused before Module 03, and nothing is half-applied
        assert r.returncode != 0 and "IMS_M04_REFUSED" in r.stderr
        apply(m03, m04, m04)
        if role == "ims_api":
            apply(security)  # run again later, it must keep the rights of the newer tables
        eng = create_engine(target.replace("postgresql://", "postgresql+psycopg://", 1))
        try:
            assert [p for p in without(drift(eng), LATER_M08, LATER_PWRESET) if "batch_removed_at" not in p and "corrects_payment_id" not in p] == []  # added later: Modules 06/07
        finally:
            eng.dispose()
        with psycopg.connect(target) as c:
            assert len(before) == 3 and c.execute(old).fetchall() == before
            assert c.execute("SELECT count(*) FROM seat_limits").fetchone() == (0,)  # no invented numbers
            c.execute(f"SET ROLE {role}")
            c.execute("INSERT INTO seat_limits (hour, seats) VALUES (8, 10)")
            c.execute("UPDATE seat_limits SET seats = 12")
            assert c.execute("SELECT seats FROM seat_limits").fetchall() == [(12,)]
            c.execute("INSERT INTO message_templates (name, body_en) VALUES ('t', 'x')")  # Module 02 rights are still there
            assert c.execute("SELECT count(*) FROM message_templates").fetchone() == (1,)
            c.execute("INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, 'Night', '21:00', '22:00', 'Mon', 5 FROM courses")
            c.execute("RESET ROLE")
            c.commit()
            for bad, why in (("DELETE FROM seat_limits", psycopg.errors.InsufficientPrivilege),
                             ("INSERT INTO seat_limits (hour, seats) VALUES (8, 1)", psycopg.errors.UniqueViolation),
                             ("INSERT INTO seat_limits (hour, seats) VALUES (22, 1)", psycopg.errors.CheckViolation),
                             ("UPDATE time_slots SET end_time = '22:30' WHERE name = 'Night'", psycopg.errors.CheckViolation)):
                c.execute(f"SET ROLE {role}")
                with pytest.raises(why):
                    c.execute(bad)
                c.rollback()
        approve = ("-c", "SET ims.academics_m04_rollback_approval = 'LOCAL-TEST'")
        assert "IMS_M04_ROLLBACK_NOT_APPROVED" in run("-f", back).stderr
        assert "IMS_M04_ROLLBACK_BLOCKED" in run(*approve, "-f", back).stderr
        assert run("-c", "DELETE FROM time_slots WHERE name = 'Night'").returncode == 0
        r = run(*approve, "-f", back)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute(old).fetchall() == before and c.execute("SELECT to_regclass('public.seat_limits')").fetchone() == (None,)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
