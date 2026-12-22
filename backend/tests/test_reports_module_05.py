"""Module 05 – Reports and integration (client final change list, pages 1, 2, 9, 14 and 15, Dec 2026).

Covers the admission, batch, computer-utilization and course-performance reports of the registry (/reports), the enquiry
report corrections and additions (/enquiry-reports), exports (Excel, the JSON behind PDF/print), limits, permissions and
that no report changes data. Capacity figures must be those of app/seats.py (Module 04). Synthetic data only, in the suite's
throwaway local PostgreSQL.
"""
import io
from datetime import timedelta

import pytest
from openpyxl import load_workbook
from sqlalchemy import event, text

from app.common import day_start, now, today
from app.db import engine
from app.routers import reports as reports_module
from conftest import ok
from test_academics_module_04 import batch, error, limit, new_course, q
from test_enquiry_module_02 import follow

_n = iter(range(5000, 9999))


def person(api, course, source="Friends", name=None):
    """A new enquiry; returns (code, name, mobile)."""
    n = next(_n)
    name = name or "Test " + "".join(chr(65 + int(d)) for d in f"{n:04d}")
    mobile = f"8{n:09d}"
    body = {"student_name": name, "mobile": mobile, "course_id": course["id"] if course else None} | ({"source": source} if source else {})
    return ok(api.post("/enquiries", json=body), 201)["code"], name, mobile


def convert(api, who, course, slot):
    code, name, mobile = who
    return ok(api.post(f"/enquiries/{code}/convert", json={
        "full_name": name, "dob": "2005-04-10", "gender": "Male", "mobile": mobile, "address": "12 Civil Lines", "course_id": course["id"],
        "time_slot_id": slot["id"], "discount": "0", "paid_now": "5000", "payment_mode": "Cash", "installments": []}), 201)["student"]["code"]


def fill(api, course, slot, n, source="Friends"):
    return [convert(api, person(api, course, source), course, slot) for _ in range(n)]


def row(sql, **kw):
    with engine.connect() as c:
        return tuple(c.execute(text(sql), kw).one())


def rep(api, slug, **params):
    return ok(api.get(f"/reports/{slug}", params={"page_size": 100} | params))


def erep(api, slug, **params):
    return ok(api.get(f"/enquiry-reports/{slug}", params=params))


def by(rows, key):
    return {r[key]: r for r in rows}


def summary(res):
    return {s["label"]: s["value"] for s in res["summary"]}


@pytest.fixture
def three(admin):
    """The brief's example (section 22): 10 computers; MS-CIT 8-9 with 4, Tally 8-10 with 5, Advance Excel 9-10 with 3."""
    cit, tally, excel = new_course(admin, "MS-CIT"), new_course(admin, "Tally Prime"), new_course(admin, "Advance Excel")
    a, ab, b = batch(admin, cit, "08:00", "09:00"), batch(admin, tally, "08:00", "10:00"), batch(admin, excel, "09:00", "10:00")
    limit(admin, 10, 8, 9)
    fill(admin, cit, a, 4), fill(admin, tally, ab, 5), fill(admin, excel, b, 3)
    return {"cit": cit, "tally": tally, "excel": excel, "a": a, "ab": ab, "b": b}


# ----------------------------------------------------------------- computers and batches (Module 04 service)


def test_computer_utilization_follows_the_brief_example(admin, three):
    res = rep(admin, "computer-utilization")
    hours = res["items"]
    assert [h["hour"] for h in hours][:3] == ["8:00 AM – 9:00 AM", "9:00 AM – 10:00 AM", "10:00 AM – 11:00 AM"] and len(hours) == 14
    h8, h9 = hours[0], hours[1]
    assert (h8["computers"], h8["single"], h8["double"], h8["other"], h8["occupied"], h8["available"], h8["utilization"], h8["status"]) == (10, 4, 5, 0, 9, 1, 90.0, "Available")
    assert (h9["computers"], h9["single"], h9["double"], h9["occupied"], h9["available"], h9["utilization"]) == (10, 3, 5, 8, 2, 80.0)
    s = summary(res)
    assert s["Students holding a seat"] == 12 and s["Student-hours in use"] == 17  # 17 is hours in use, never 17 students
    assert s["Hours with computers set"] == "2 of 14" and s["Busiest hour"] == "8:00 AM – 9:00 AM"
    seats = {h["label"]: (h["used"], h["left"]) for h in ok(admin.get("/seats"))["hours"]}
    assert all(seats[h["hour"]] == (h["occupied"], h["available"]) for h in hours)  # the same numbers as the Batches page
    narrowed = rep(admin, "computer-utilization", course_id=three["cit"]["id"])["items"]
    assert [(h["occupied"], h["available"]) for h in narrowed[:2]] == [(9, 1), (8, 2)]  # a course filter never changes the hours
    assert [h["course_share"] for h in narrowed[:2]] == [4, 0] and hours[0]["course_share"] is None


def test_batch_report_uses_the_shared_seats(admin, three):
    rows = by(rep(admin, "batch-wise")["items"], "time_slot")
    assert [rows[n]["seats_left"] for n in ("08:00-09:00", "08:00-10:00", "09:00-10:00")] == [1, 1, 2]  # the double batch: the fewer of its hours
    tally = rows["08:00-10:00"]
    assert (tally["course"], tally["duration"], tally["part"], tally["registered"], tally["assigned"], tally["capacity"], tally["computers"], tally["seat_status"]) == (
        "Tally Prime", "Double hour", "Morning", 5, 5, 50, "Set", "Free")
    slots = {s["id"]: s["seats_left"] for s in ok(admin.get("/time-slots"))}
    assert all(slots[three[k]["id"]] == rows[three[k]["name"]]["seats_left"] for k in ("a", "ab", "b"))  # = the admission form
    only = rep(admin, "batch-wise", course_id=three["cit"]["id"])["items"]
    assert [(r["time_slot"], r["seats_left"]) for r in only] == [("08:00-09:00", 1)]  # still counts Tally's students in 8-9
    assert [r["time_slot"] for r in rep(admin, "batch-wise", kind="double")["items"]] == ["08:00-10:00"]
    assert rep(admin, "batch-wise", part="Evening")["items"] == []
    s = summary(rep(admin, "batch-wise"))
    assert s["Batches"] == 3 and s["Full"] == 0 and s["Computer capacity pending"] == 0


def test_pending_capacity_is_never_shown_as_free_computers(admin):
    c = new_course(admin)
    fill(admin, c, batch(admin, c, "08:00", "10:00"), 2)
    hours = rep(admin, "computer-utilization")["items"]
    assert all(h["computers"] is None and h["available"] is None and h["utilization"] is None and h["status"] == "Computer capacity pending" for h in hours)
    assert hours[0]["occupied"] == 2 and summary(rep(admin, "computer-utilization"))["Hours with computers set"] == "0 of 14"
    [row] = rep(admin, "batch-wise")["items"]
    assert row["computers"] == "Pending" and row["seats_left"] == 48 and summary(rep(admin, "batch-wise"))["Computer capacity pending"] == 1


def test_over_capacity_and_zero_computers_stay_visible(admin):
    c = new_course(admin)
    slot = batch(admin, c, "08:00", "09:00")
    fill(admin, c, slot, 3)
    limit(admin, 2, 8)  # fewer computers than students: nobody is moved
    limit(admin, 0, 10)  # an hour with no computers
    hours = rep(admin, "computer-utilization")["items"]
    assert (hours[0]["occupied"], hours[0]["available"], hours[0]["utilization"], hours[0]["status"]) == (3, 0, 150.0, "Over capacity by 1")
    assert (hours[2]["computers"], hours[2]["utilization"], hours[2]["status"]) == (0, None, "Full")  # never a division by zero
    [row] = rep(admin, "batch-wise", seats_state="over")["items"]
    assert row["seat_status"] == "Over capacity" and row["seats_left"] == 0 and rep(admin, "batch-wise", seats_state="free")["items"] == []


def test_every_day_counts_in_the_same_hour(admin):
    c = new_course(admin)
    fill(admin, c, batch(admin, c, "08:00", "10:00", days="Sunday"), 2)
    fill(admin, c, batch(admin, c, "09:00", "10:00"), 1)
    assert [h["occupied"] for h in rep(admin, "computer-utilization")["items"][:2]] == [2, 3]


# ----------------------------------------------------------------- admissions


@pytest.fixture
def mixed(admin, make_staff):
    """MS-CIT enquiry admitted to Tally (course change), by a desk user; one custom source; one older and one archived admission."""
    desk = make_staff(["students.view", "students.create"], "desk")
    cit, tally = new_course(admin, "MS-CIT"), new_course(admin, "Tally Prime with GST")
    a, t = batch(admin, cit, "08:00", "09:00"), batch(admin, tally, "11:00", "13:00")
    moved = convert(desk, person(admin, cit, "Local newspaper"), tally, t)
    stay = convert(admin, person(admin, cit, "Friends"), cit, a)
    old = convert(admin, person(admin, cit, None), cit, a)
    gone = convert(admin, person(admin, cit, "Friends"), cit, a)
    with engine.begin() as c:
        c.execute(text("UPDATE students SET admission_date = :d WHERE student_code = :s"), {"d": today() - timedelta(days=40), "s": old})
    ok(admin.post(f"/students/{gone}/archive", json={"reason": "Duplicate record"}))
    return {"cit": cit, "tally": tally, "a": a, "t": t, "moved": moved, "stay": stay, "old": old, "gone": gone, "desk": desk}


def test_admissions_keep_the_enquiry_course_and_the_admitted_course(admin, mixed):
    rows = by(rep(admin, "admissions")["items"], "code")
    assert set(rows) == {mixed["moved"], mixed["stay"]}  # last 30 days by default; archived admissions are not listed
    m = rows[mixed["moved"]]
    assert (m["interested"], m["admitted"], m["changed"], m["batch"], m["duration"], m["source"], m["confirmed_by"]) == (
        "MS-CIT", "Tally Prime with GST", "Yes", "11:00-13:00", "Double hour", "Local newspaper", "Desk")
    assert rows[mixed["stay"]]["changed"] == "No" and rows[mixed["stay"]]["confirmed_by"] != "Desk"
    with engine.connect() as c:  # the enquiry still says what was asked for
        assert c.execute(text("SELECT c.name FROM enquiries e JOIN students s ON s.enquiry_id = e.id JOIN courses c ON c.id = e.course_id "
                              "WHERE s.student_code = :s"), {"s": mixed["moved"]}).scalar() == "MS-CIT"
    s = summary(rep(admin, "admissions"))
    assert s == {"Admissions": 2, "Courses": 2, "Batches": 2, "Course changed at admission": 1}
    longer = rep(admin, "admissions", date_from=(today() - timedelta(days=60)).isoformat())["items"]
    assert by(longer, "code")[mixed["old"]]["source"] == "Not recorded"


@pytest.mark.parametrize("params,expect", [
    ({"course_id": "tally"}, {"moved"}), ({"time_slot_id": "a"}, {"stay"}), ({"source": "Local newspaper"}, {"moved"}), ({"source": "Other"}, {"moved"}),
    ({"source": "Friends"}, {"stay"}), ({"staff_id": "desk"}, {"moved"}), ({"student_status": "Left"}, set()), ({"q": "stay"}, {"stay"}),
])
def test_admission_filters_combine(admin, mixed, params, expect):
    ids = {"tally": mixed["tally"]["id"], "a": mixed["a"]["id"], "desk": q("SELECT id FROM users WHERE username = 'desk'")}
    p = {k: ids.get(v, v) for k, v in params.items()}
    if p.get("q") == "stay":
        p["q"] = mixed["stay"]
    got = {r["code"] for r in rep(admin, "admissions", **p)["items"]}
    assert got == {mixed[k] for k in expect}
    assert rep(admin, "admissions", course_id=mixed["cit"]["id"], source="Local newspaper")["items"] == []  # combined filters narrow together


def test_admission_groupings(admin, mixed):
    since = {"date_from": (today() - timedelta(days=60)).isoformat()}
    course = by(rep(admin, "admissions-course", **since)["items"], "course")
    assert (course["MS-CIT"]["admissions"], course["MS-CIT"]["active"], course["MS-CIT"]["changed_in"]) == (2, 2, 0)
    assert (course["Tally Prime with GST"]["admissions"], course["Tally Prime with GST"]["changed_in"]) == (1, 1)
    batches = by(rep(admin, "admissions-batch")["items"], "batch")  # last 30 days: the older admission is not in the period ...
    assert batches["08:00-09:00"]["admissions"] == 1 and batches["08:00-09:00"]["seat_holders_now"] == 2  # ... but it holds a seat now
    sources = {(r["source"], r["type"]): r["admissions"] for r in rep(admin, "admissions-source", **since)["items"]}
    assert sources == {("Local newspaper", "Custom"): 1, ("Friends", "Listed"): 1, ("Not recorded", "Not recorded"): 1}
    staff = by(rep(admin, "admissions-staff", **since)["items"], "staff")
    assert staff["Desk"]["admissions"] == 1 and sum(r["admissions"] for r in staff.values()) == 3


def test_student_status_counts_the_existing_statuses_only(admin, mixed):
    ok(admin.post(f"/students/{mixed['stay']}/mark-completed", json={"reason": "Course finished"}))
    rows = {r["status"]: r["students"] for r in rep(admin, "student-status")["items"]}
    assert rows == {"Active (holds a seat)": 2, "Inactive": 0, "Completed": 1, "Dropout": 0, "Left (legacy)": 0, "Archived (deleted history)": 1}


def test_admission_dates_include_the_whole_day(admin, mixed):
    d = (today() - timedelta(days=40)).isoformat()
    assert [r["code"] for r in rep(admin, "admissions", date_from=d, date_to=d)["items"]] == [mixed["old"]]
    assert error(admin.get("/reports/admissions", params={"date_from": today().isoformat(), "date_to": d})) == (400, "INVALID_RANGE")


# ----------------------------------------------------------------- conversion and course performance


def test_course_performance_separates_the_enquiry_cohort_from_admissions(admin):
    """Enquiry made last month, admitted this month: converted in last month's cohort, an admission of this month."""
    c = new_course(admin, "MS-CIT")
    slot = batch(admin, c, "08:00", "09:00")
    who = person(admin, c)
    first = today().replace(day=1)
    with engine.begin() as x:
        x.execute(text("UPDATE enquiries SET created_at = :t WHERE enquiry_code = :c"), {"t": day_start(first) - timedelta(days=3), "c": who[0]})
    convert(admin, who, c, slot)
    last_month = {"date_from": (first - timedelta(days=20)).replace(day=1).isoformat(), "date_to": (first - timedelta(days=1)).isoformat()}
    this_month = {"date_from": first.isoformat(), "date_to": today().isoformat()}
    before = by(rep(admin, "course-performance", **last_month)["items"], "course")["MS-CIT"]
    now = by(rep(admin, "course-performance", **this_month)["items"], "course")["MS-CIT"]
    assert (before["enquiries"], before["converted"], before["conversion"], before["admissions"]) == (1, 1, 100.0, 0)
    assert (now["enquiries"], now["converted"], now["conversion"], now["admissions"], now["active_students"], now["active_batches"]) == (0, 0, None, 1, 1, 1)
    assert summary(rep(admin, "course-performance", **this_month))["Conversion %"] == "Not applicable"  # no enquiries: never a division by zero
    monthly = {r["key"]: r for r in erep(admin, "monthly")["items"]}  # the Module 02 trend says the same
    assert monthly[last_month["date_from"][:7]]["conversion"] == 100.0 and monthly[first.isoformat()[:7]]["admissions"] == 1


def test_conversion_needs_a_linked_admission(admin, mixed):
    with engine.begin() as c:  # a status text alone is not an admission
        c.execute(text("UPDATE enquiries SET status = 'Converted' WHERE id = (SELECT max(id) FROM enquiries WHERE id NOT IN (SELECT enquiry_id FROM students))"))
        c.execute(text("INSERT INTO enquiries (enquiry_code, student_name, mobile, status) VALUES ('EQ-TEST-STATUS', 'Status Only', '8999999999', 'Converted')"))
    perf = rep(admin, "course-performance")
    cit = by(perf["items"], "course")["MS-CIT"]
    assert (cit["enquiries"], cit["converted"]) == (4, 3)  # moved, stay, old and gone asked for MS-CIT; gone's admission is archived
    assert by(perf["items"], "course")["Undecided"] == {"course": "Undecided", "enquiries": 1, "converted": 0, "conversion": 0.0, "admissions": 0,
                                                        "changed_in": 0, "active_students": None, "active_batches": None}  # 'Converted' text only
    change = {(r["interested"], r["admitted"]): r["admissions"] for r in erep(admin, "course-change")["items"]}
    assert change == {("MS-CIT", "Tally Prime with GST"): 1, ("MS-CIT", "MS-CIT"): 2}


# ----------------------------------------------------------------- enquiry reports (Module 02 screen)


def sql(statement, **kw):
    with engine.begin() as c:
        r = c.execute(text(statement), kw)
        return r.all() if r.returns_rows else None


NEWSPAPER = [("Local newspaper", 2, 1), ("Local Newspaper", 3, 2), ("LOCAL NEWSPAPER", 1, 1), ("Local  newspaper", 1, 0)]  # brief, section 5


@pytest.fixture
def sources(admin):
    """Decision N3 example: 7 enquiries, 4 admitted, spelled four ways; one more saved with outer spaces and a tab. Unrelated
    sources around them must stay apart."""
    c = new_course(admin)
    slot = batch(admin, c, "08:00", "09:00")
    codes = []
    for label, n, admitted in NEWSPAPER:
        for i in range(n):
            who = person(admin, c, label)
            codes.append(who[0])
            if i < admitted:
                convert(admin, who, c, slot)
    # The form already trims and squeezes spaces when saving, so spellings an older client could store are written directly.
    sql("UPDATE enquiries SET reference = :r WHERE enquiry_code = :c", r="  Local newspaper\t", c=codes[1])  # not admitted
    sql("UPDATE enquiries SET reference = :r WHERE enquiry_code = :c", r="Local  newspaper", c=codes[6])
    for label in ("Local magazine", "Facebook", "facebook", "Instagram"):
        person(admin, c, label)
    return c


def test_n3_sources_differing_in_case_or_spacing_are_one_row(admin, sources):
    report = erep(admin, "source")
    rows = {(r["source"].lower(), r["type"]): r for r in report["items"]}
    paper = rows[("local newspaper", "Custom")]
    assert (paper["enquiries"], paper["confirmed"], paper["conversion"], paper["variants"]) == (7, 4, 57.1, 3)
    assert paper["source"] in ("Local newspaper", "Local Newspaper")  # the most used spelling; never a new text
    assert [r["source"] for r in report["items"]].count(paper["source"]) == 1
    # different sources, or the same word as a listed and as a typed source, are never merged
    assert {k: r["enquiries"] for k, r in rows.items() if k[0] != "local newspaper"} == {
        ("local magazine", "Custom"): 1, ("facebook", "Listed"): 1, ("facebook", "Custom"): 1, ("instagram", "Listed"): 1}
    assert report["totals"]["enquiries"] == 11 and report["totals"]["confirmed"] == 4


def test_n3_source_filter_selects_every_spelling(admin, sources):
    for value in ("Local newspaper", "LOCAL NEWSPAPER", "  local   newspaper "):
        assert ok(admin.get("/enquiries", params={"source": value}))["total"] == 7, value
        filtered = erep(admin, "source", source=value)["items"]
        assert [(r["enquiries"], r["confirmed"]) for r in filtered] == [(7, 4)], value
        assert len(rep(admin, "admissions", source=value)["items"]) == 4, value
    assert ok(admin.get("/enquiries", params={"source": "Facebook"}))["total"] == 1  # the listed one only
    assert ok(admin.get("/enquiries", params={"source": "facebook"}))["total"] == 1  # the typed one only
    assert ok(admin.get("/enquiries", params={"source": "Local"}))["total"] == 0  # no partial or fuzzy match
    assert ok(admin.get("/enquiries", params={"source": "Other"}))["total"] == 9  # every typed source, as before


def test_n3_admission_source_report_and_exports_agree(admin, sources):
    rows = rep(admin, "admissions-source")["items"]
    assert [(r["type"], r["admissions"], r["variants"]) for r in rows] == [("Custom", 4, 3)]  # admitted spellings: Local newspaper, Local Newspaper, LOCAL NEWSPAPER
    assert ok(admin.get("/reports/admissions-source/export"))["items"] == rows
    for path, label in (("/enquiry-reports/source/export.xlsx", "Source"), ("/reports/admissions-source/export.xlsx", "Enquiry source")):
        ws = load_workbook(io.BytesIO(admin.get(path).content)).active
        values = [[c.value for c in r] for r in ws.iter_rows()]
        at = next(i for i, r in enumerate(values) if r[0] == label)
        assert sum(1 for r in values[at + 1:] if str(r[0]).lower() == "local newspaper") == 1, path
    assert ok(admin.get("/enquiry-reports/source/export"))["items"] == erep(admin, "source")["items"]
    # details keep what was typed
    assert {r["source"] for r in rep(admin, "admissions")["items"]} == {"Local newspaper", "Local Newspaper", "LOCAL NEWSPAPER"}


def test_n3_stored_sources_are_never_changed(admin, sources):
    stored = lambda: sorted(r[0] for r in sql("SELECT reference FROM enquiries WHERE reference ILIKE '%newspaper%'"))  # noqa: E731
    before = stored()
    assert before == sorted(["Local newspaper", "  Local newspaper\t", "Local Newspaper", "Local Newspaper", "Local Newspaper", "LOCAL NEWSPAPER",
                             "Local  newspaper"])
    erep(admin, "source"), rep(admin, "admissions-source"), ok(admin.get("/enquiries", params={"source": "local newspaper"}))
    assert stored() == before


def test_n1_conversion_credit_goes_to_the_confirmer(admin, make_staff):
    """Brief, decision N1: A creates, B follows up twice, C confirms the admission."""
    a, b, c_ = (make_staff(["students.view", "students.create"], u) for u in ("maker", "caller", "closer"))
    c = new_course(admin)
    who = person(a, c)
    follow(b, who[0], "Follow-Up", note="Asked about fees")
    follow(b, who[0], "Follow-Up", note="Will visit on Monday")
    student = convert(c_, who, c, batch(admin, c, "08:00", "09:00"))
    rows = by(erep(admin, "staff")["items"], "staff")
    got = {n: (r["created"], r["followups_done"], r["followup_enquiries"], r["admissions_confirmed"]) for n, r in rows.items() if n in ("Maker", "Caller", "Closer")}
    assert got == {"Maker": (1, 0, 0, 0), "Caller": (0, 2, 1, 0), "Closer": (0, 0, 0, 1)}
    assert sum(r["admissions_confirmed"] for r in rows.values()) == 1  # converted once, institute-wide
    assert erep(admin, "source")["totals"]["confirmed"] == 1
    columns = [col["key"] for col in erep(admin, "staff")["columns"]]
    assert "conversion" not in columns and "confirmed" not in columns  # no per-person % over mixed populations
    assert not any("conversion" in r or "confirmed" in r for r in rows.values())
    assert by(rep(admin, "admissions-staff")["items"], "staff")["Closer"]["admissions"] == 1
    assert by(rep(admin, "admissions")["items"], "code")[student]["confirmed_by"] == "Closer"
    assert ok(admin.get("/enquiry-reports/staff/export"))["items"] == erep(admin, "staff")["items"]
    ws = load_workbook(io.BytesIO(admin.get("/enquiry-reports/staff/export.xlsx").content)).active
    values = [[x.value for x in r] for r in ws.iter_rows()]
    head = next(r for r in values if r[0] == "Staff")
    closer = next(r for r in values if r[0] == "Closer")
    assert closer[head.index("Admissions confirmed (conversion credit)")] == 1


def test_n1_missing_actors_are_not_recorded_not_guessed(admin, make_staff):
    c = new_course(admin)
    who = person(admin, c)
    student = convert(admin, who, c, batch(admin, c, "08:00", "09:00"))
    sql("UPDATE students SET created_by = NULL WHERE student_code = :s", s=student)  # an older record without the person
    sql("UPDATE enquiries SET created_by = NULL WHERE enquiry_code = :c", c=who[0])
    rows = by(erep(admin, "staff")["items"], "staff")
    assert (rows["Not recorded"]["created"], rows["Not recorded"]["admissions_confirmed"]) == (1, 1)
    me = q("SELECT full_name FROM users WHERE username = 'admin'")
    assert me not in rows or (rows[me]["admissions_confirmed"], rows[me]["created"]) == (0, 0)  # nothing guessed for the admin
    assert by(rep(admin, "admissions-staff")["items"], "staff")["Not recorded"]["admissions"] == 1
    assert by(rep(admin, "admissions")["items"], "code")[student]["confirmed_by"] == "Not recorded"


def test_follow_up_history_keeps_every_event(admin, make_staff):
    caller = make_staff(["students.view", "students.create"], "caller")
    c = new_course(admin)
    one, two, gone = person(admin, c)[0], person(admin, c)[0], person(admin, c)[0]
    for n, note in enumerate(("First call", "Second call", "Third call")):
        follow(caller, one, "Follow-Up", note=note, contact_mode="Call", outcome="Call back later",
               contacted_at=(now() - timedelta(minutes=3 - n)).isoformat(), next_follow_up_date=(today() + timedelta(days=n + 1)).isoformat())
    follow(caller, two, "Pending", note="Will visit")
    follow(admin, two, "Follow-Up", note="Visited")
    follow(admin, gone, "Follow-Up", note="Deleted later")
    assert admin.delete(f"/enquiries/{gone}", json={"reason": "Duplicate entry"}).status_code == 204
    h = erep(admin, "follow-up-history")
    assert h["total"] == 5 and [r["note"] for r in h["items"] if r["code"] == one] == ["Third call", "Second call", "First call"]
    first = [r for r in h["items"] if r["note"] == "First call"][0]
    assert (first["old_status"], first["new_status"], first["mode"], first["outcome"], first["staff"]) == ("New", "Follow-Up", "Call", "Call back later", "Caller")
    assert first["next_date"] == (today() + timedelta(days=1)).isoformat()  # the next date saved then, not today's
    activity = erep(admin, "follow-up-activity")
    rows = by(activity["items"], "staff")
    me = q("SELECT full_name FROM users WHERE username = 'admin'")
    assert (rows["Caller"]["events"], rows["Caller"]["enquiries"]) == (4, 2) and (rows[me]["events"], rows[me]["enquiries"]) == (1, 1)
    assert activity["totals"] == {"events": 5, "enquiries": 2}  # two people called enquiry two: counted once
    yesterday = (today() - timedelta(days=1)).isoformat()
    assert erep(admin, "follow-up-history", created_from=yesterday, created_to=yesterday)["total"] == 0  # dated by the follow-up


def test_upcoming_follow_ups_match_the_dashboard(admin):
    c = new_course(admin)
    for n in (2, 5):
        code = person(admin, c)[0]
        follow(admin, code, "Follow-Up", note="call later", next_follow_up_date=(today() + timedelta(days=n)).isoformat())
    r = erep(admin, "follow-ups-upcoming")
    listed = [x["code"] for x in ok(admin.get("/enquiries", params={"view": "follow_up_upcoming"}))["items"]]
    assert [x["code"] for x in r["items"]] == listed and r["total"] == ok(admin.get("/enquiries/summary"))["cards"]["follow_up_upcoming"] == 2


# ----------------------------------------------------------------- exports, limits, sorting, permissions


def test_exports_hold_every_matching_row_in_the_screen_order(admin, mixed):
    since = (today() - timedelta(days=60)).isoformat()
    shown = rep(admin, "admissions", date_from=since, sort="name", dir="desc", page_size=2)
    out = ok(admin.get("/reports/admissions/export", params={"date_from": since, "sort": "name", "dir": "desc"}))
    assert shown["total"] == out["total"] == len(out["items"]) == 3 and out["items"][:2] == shown["items"]
    assert [r["name"] for r in out["items"]] == sorted((r["name"] for r in out["items"]), key=str.lower, reverse=True)
    assert "Course" not in out["filter_text"] and out["summary"] == shown["summary"]
    ws = load_workbook(io.BytesIO(admin.get("/reports/admissions/export.xlsx", params={"date_from": since, "sort": "name", "dir": "desc"}).content)).active
    values = [[c.value for c in row] for row in ws.iter_rows()]
    head = [c["label"] for c in shown["columns"]]
    at = next(i for i, row in enumerate(values) if row[:len(head)] == head)
    assert [row[1] for row in values[at + 1:]] == [r["name"] for r in out["items"]]
    assert ["Records", 3] in [row[:2] for row in values]


def test_excel_keeps_text_marathi_and_never_formulas(admin):
    c = new_course(admin, "MS-CIT")
    who = person(admin, c, "+Promo stall", name="आर्या पाटील")
    code = convert(admin, who, c, batch(admin, c, "08:00", "09:00"))
    ws = load_workbook(io.BytesIO(admin.get("/reports/admissions/export.xlsx").content)).active
    cells = {c.value: c for row in ws.iter_rows() for c in row if c.value is not None}
    assert "आर्या पाटील" in cells and cells[code].data_type == "s"
    assert cells["+Promo stall"].data_type == "s" and cells["+Promo stall"].quotePrefix  # typed text that Excel could read as a formula
    util = load_workbook(io.BytesIO(admin.get("/reports/computer-utilization/export.xlsx").content)).active
    occupied = next(row for row in util.iter_rows(values_only=True) if row[0] == "8:00 AM – 9:00 AM")
    assert occupied[5] == 1 and isinstance(occupied[5], int)  # numbers stay numbers


def test_too_many_rows_are_refused_not_cut(admin, mixed, monkeypatch):
    monkeypatch.setattr(reports_module, "EXPORT_MAX_ROWS", 1)
    for path in ("/reports/admissions/export.xlsx", "/reports/admissions/export"):
        assert error(admin.get(path)) == (400, "EXPORT_TOO_LARGE")
    assert len(rep(admin, "admissions")["items"]) == 2  # the screen still pages


def test_exports_are_audited(admin, mixed):
    ok(admin.get("/reports/admissions/export"))
    assert admin.get("/reports/batch-wise/export.xlsx").status_code == 200
    assert q("SELECT count(*) FROM audit_logs WHERE action = 'REPORT_EXPORTED'") == 2


def test_permissions_hold_for_screen_and_exports(admin, make_staff, client, mixed):
    reports_only, desk = make_staff(["reports.view"]), make_staff(["students.view", "students.create"])
    for slug in ("admissions", "admissions-course", "admissions-batch", "admissions-source", "admissions-staff", "student-status"):
        for path in (f"/reports/{slug}", f"/reports/{slug}/export", f"/reports/{slug}/export.xlsx"):
            assert reports_only.get(path).status_code == 403, path  # names of students need students.view as well
            assert desk.get(path).status_code == 403, path  # and reports need reports.view
    for slug in ("batch-wise", "computer-utilization", "course-performance"):
        assert reports_only.get(f"/reports/{slug}").status_code == 200 and desk.get(f"/reports/{slug}").status_code == 403
    for slug in ("follow-up-history", "follow-up-activity", "follow-ups-upcoming", "course-change"):
        assert reports_only.get(f"/enquiry-reports/{slug}").status_code == 403 and desk.get(f"/enquiry-reports/{slug}/export").status_code == 403
    assert client.get("/api/v1/reports/admissions/export").status_code == 401
    sensitive = ("password", "token", "recovery", "photo", "key")
    for slug in ("admissions", "batch-wise"):
        assert not any(w in col["key"] for col in rep(admin, slug)["columns"] for w in sensitive)


def test_reports_change_nothing(admin, mixed):
    tables = ("students", "enquiries", "enquiry_activities", "time_slots", "seat_limits", "student_payments", "fee_receipts")
    before = [row(f"SELECT count(*), max(updated_at) FROM {t}") if t in ("students", "enquiries") else row(f"SELECT count(*) FROM {t}") for t in tables]
    for slug in ("admissions", "admissions-course", "admissions-batch", "admissions-source", "admissions-staff", "student-status", "batch-wise",
                 "computer-utilization", "course-performance"):
        rep(admin, slug)
        ok(admin.get(f"/reports/{slug}/export"))
        assert admin.get(f"/reports/{slug}/export.xlsx").status_code == 200
    for slug in ("follow-up-history", "follow-up-activity", "follow-ups-upcoming", "course-change", "source", "staff"):
        erep(admin, slug)
    after = [row(f"SELECT count(*), max(updated_at) FROM {t}") if t in ("students", "enquiries") else row(f"SELECT count(*) FROM {t}") for t in tables]
    assert after == before


def test_admission_report_queries_do_not_grow_with_rows(admin):
    c = new_course(admin)
    slot = batch(admin, c, "08:00", "10:00")
    counts = []
    for n in (1, 6):
        fill(admin, c, slot, n - (1 if counts else 0))
        seen = []
        listener = lambda *a: seen.append(1)  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            rep(admin, "admissions")
            rep(admin, "batch-wise")
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        counts.append(len(seen))
    assert counts[0] == counts[1], counts
