"""Module 02 – Enquiry dashboard & follow-up management (client final change list, Dec 2026).

Covers the dashboard cards and their lists, follow-up recording and history, Not Interested / reopen, India-time day
boundaries, WhatsApp templates, enquiry reports and exports, permissions, admission compatibility and the migration.
All data is synthetic; the database is the suite's throwaway local PostgreSQL.
"""
import io
import os
import subprocess
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from openpyxl import load_workbook
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app import db_target
from app.common import day_start, today
from app.config import settings
from app.db import SessionLocal, engine
from app.models import AuditLog, Enquiry, EnquiryActivity, MessageTemplate
from app.routers import message_templates as mt
from app.routers.enquiry_reports import REPORTS
from conftest import TEST_DATABASE_URL, admission_body, ok

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic picture" * 20
VIEWS = ("total", "today", "follow_up_pending", "follow_up_today", "follow_up_overdue", "follow_up_upcoming", "follow_up_none",
         "confirmed", "pending_admission", "not_interested")


def day(n: int) -> str:
    return (today() + timedelta(days=n)).isoformat()


def new(api, course=None, name="Aarav Sharma", **over):
    body = {"title": "Mr.", "student_name": name, "mobile": "9876543210", "source": "Friends"} | ({"course_id": course["id"]} if course else {})
    return ok(api.post("/enquiries", json=body | over), 201)


def follow(api, code, status="Follow-Up", expect=201, **body):
    r = api.post(f"/enquiries/{code}/followups", json={"status": status} | body)
    return ok(r, expect) if expect < 400 else (r.status_code, r.json()["error"]["code"])


def put(code, sql):
    """Direct change of one stored row (dates the API itself refuses, such as a past follow-up date)."""
    with engine.begin() as c:
        c.execute(text(f"UPDATE enquiries SET {sql} WHERE enquiry_code = :c"), {"c": code})


def listed(api, view, **params):
    return [x["code"] for x in ok(api.get("/enquiries", params={"view": view, "page_size": 100} | params))["items"]]


def cards(api, **params):
    return ok(api.get("/enquiries/summary", params=params))["cards"]


@pytest.fixture
def board(admin, course):
    """One enquiry for every state the dashboard shows."""
    e = {}
    for key in ("overdue", "today", "upcoming", "none", "lost", "converted", "deleted", "old"):
        e[key] = new(admin, course, name=f"Student {key.capitalize()}")["code"]
    put(e["overdue"], f"next_follow_up_date = '{day(-3)}'")
    put(e["today"], f"next_follow_up_date = '{day(0)}'")
    put(e["upcoming"], f"next_follow_up_date = '{day(4)}'")
    put(e["old"], "created_at = created_at - interval '40 days', course_id = NULL, reference = 'Newspaper advert'")
    follow(admin, e["lost"], "Not Interested", lost_reason="Fees too high", note="Comparing institutes")
    put(e["converted"], f"next_follow_up_date = '{day(0)}'")  # its reminder must disappear with the admission
    e["student"] = ok(admin.post(f"/enquiries/{e['converted']}/convert", json=admission_body(course, full_name="Student Converted")), 201)["student"]["code"]
    put(e["deleted"], f"next_follow_up_date = '{day(-1)}'")
    assert admin.delete(f"/enquiries/{e['deleted']}", json={"reason": "Duplicate entry"}).status_code == 204
    return e


# ----------------------------------------------------------------- dashboard cards


def test_every_card_count_matches_its_list(admin, board):
    got = cards(admin)
    b = board
    want = {"total": {"overdue", "today", "upcoming", "none", "lost", "converted", "old"}, "today": {"overdue", "today", "upcoming", "none", "lost", "converted"},
            "follow_up_pending": {"overdue", "today"}, "follow_up_today": {"today"}, "follow_up_overdue": {"overdue"}, "follow_up_upcoming": {"upcoming"},
            "follow_up_none": {"none", "old"}, "confirmed": {"converted"}, "pending_admission": {"overdue", "today", "upcoming", "none", "old"},
            "not_interested": {"lost"}}
    assert set(got) == set(VIEWS) == set(want)
    for view, names in want.items():
        codes = listed(admin, view)
        assert set(codes) == {b[n] for n in names} and len(codes) == got[view] == len(set(codes)), view
    assert got["total"] == got["confirmed"] + got["pending_admission"] + got["not_interested"]


def test_cards_and_lists_stay_equal_under_every_filter(admin, course, board):
    for params in ({"course_id": course["id"]}, {"source": "Other"}, {"q": "Student O"}, {"created_from": day(-5)}, {"created_to": day(-1)},
                   {"staff_id": 1}, {"status": "New"}, {"follow_up_from": day(0), "follow_up_to": day(10)}, {"batch_id": course["slot"]["id"]}):
        got = cards(admin, **params)
        for view in VIEWS:
            assert got[view] == len(listed(admin, view, **params)), (params, view)


def test_follow_up_lists_are_ordered_by_date(admin):
    a, b, c = (new(admin)["code"] for _ in range(3))
    put(a, f"next_follow_up_date = '{day(-1)}'"), put(b, f"next_follow_up_date = '{day(-9)}'"), put(c, f"next_follow_up_date = '{day(-4)}'")
    assert listed(admin, "follow_up_overdue") == [b, c, a]
    rows = ok(admin.get("/enquiries", params={"view": "follow_up_overdue"}))["items"]
    assert [r["overdue_days"] for r in rows] == [9, 4, 1] and {r["follow_up_state"] for r in rows} == {"overdue"}


def test_today_follows_india_time_not_utc(admin):
    last_night, midnight, tomorrow = (new(admin)["code"] for _ in range(3))
    start = day_start(today())  # 00:00 in Asia/Kolkata = 18:30 UTC of the day before
    assert settings.tz.key == "Asia/Kolkata"
    put(last_night, f"created_at = '{(start - timedelta(seconds=1)).isoformat()}'")
    put(midnight, f"created_at = '{start.isoformat()}'")
    put(tomorrow, f"created_at = '{(start + timedelta(days=1)).isoformat()}'")
    assert listed(admin, "today") == [midnight] and cards(admin)["today"] == 1
    rows = {r["code"]: r["enquiry_date"] for r in ok(admin.get("/enquiries"))["items"]}
    assert rows[last_night] == day(-1) and rows[midnight] == day(0)


def test_confirmed_needs_a_real_admission_not_a_status(admin, course, board):
    faked = new(admin, course)["code"]
    put(faked, "status = 'Converted'")  # a status alone, no student
    assert cards(admin)["confirmed"] == 1 and faked not in listed(admin, "confirmed") and faked not in listed(admin, "pending_admission")
    ok(admin.post(f"/students/{board['student']}/archive", json={"reason": "Wrong admission"}))
    assert cards(admin)["confirmed"] == 0
    rows = {r["status"]: r["enquiries"] for r in ok(admin.get("/enquiry-reports/status"))["items"]}
    assert rows["Admission confirmed"] == 0 and rows["Admission archived"] == 2
    assert sum(rows.values()) == cards(admin)["total"]


def test_reminders_exclude_deleted_converted_and_closed(admin, board, make_staff):
    n = ok(admin.get("/meta/notifications"))
    assert (n["followups_today"], n["followups_overdue"]) == (1, 1)
    assert ok(admin.get("/meta/sidebar"))["enquiry_followups"] == 2
    other = make_staff(["fees.view"])
    n = ok(other.get("/meta/notifications"))
    assert n["followups_today"] is None and n["followups_overdue"] is None and ok(other.get("/meta/sidebar"))["enquiry_followups"] is None


# ----------------------------------------------------------------- follow-ups


def test_record_follow_up_with_all_details(admin, make_staff):
    staff = make_staff(["students.view", "students.create"], "deska")
    me = ok(staff.get("/auth/me"))
    code = new(admin)["code"]
    at = (datetime.now(settings.tz) - timedelta(minutes=10)).replace(second=0, microsecond=0)
    e = follow(staff, code, "Pending", contacted_at=at.replace(tzinfo=None).isoformat(), contact_mode="Call", outcome="Call back later",
               note="पालकांशी बोलणे बाकी", next_follow_up_date=day(2))
    assert e["status"] == "Pending" and e["next_follow_up_date"] == day(2) and e["follow_up_state"] == "upcoming"
    assert e["handling_staff"]["id"] == me["id"] and e["last_follow_up"]["note"] == "पालकांशी बोलणे बाकी"
    a = ok(admin.get(f"/enquiries/{code}/activities"))[0]
    assert (a["action"], a["old_status"], a["status"], a["contact_mode"], a["outcome"], a["next_follow_up_date"]) == (
        "Follow-up recorded", "New", "Pending", "Call", "Call back later", day(2))
    assert datetime.fromisoformat(a["contacted_at"]) == at and a["by"]["id"] == me["id"]  # local time without a zone = India time


def test_history_keeps_every_entry_in_order(admin):
    code = new(admin)["code"]
    follow(admin, code, "Pending", note="first", next_follow_up_date=day(1))
    follow(admin, code, "Follow-Up", note="second", next_follow_up_date=day(2))
    ok(admin.patch(f"/enquiries/{code}", json={"next_follow_up_date": day(5)}))
    follow(admin, code, "Not Interested", lost_reason="Moved to another city", note="third")
    ok(admin.post(f"/enquiries/{code}/reopen", json={"reason": "Called back, wants to join", "next_follow_up_date": day(1)}))
    acts = ok(admin.get(f"/enquiries/{code}/activities"))[::-1]
    assert [a["action"] for a in acts] == ["Enquiry created", "Follow-up recorded", "Follow-up recorded", "Follow-up date changed",
                                           "Marked not interested", "Enquiry reopened"]
    assert [a["next_follow_up_date"] for a in acts] == [None, day(1), day(2), day(5), None, day(1)]
    assert acts[4]["lost_reason"] == "Moved to another city"


def test_older_clients_and_quick_status_changes_still_work(admin):
    code = new(admin, next_follow_up_date=day(3))["code"]
    e = follow(admin, code, "Pending", note="old client")
    assert e["next_follow_up_date"] == day(3)  # a field that is not sent stays
    e = follow(admin, code, "Follow-Up", handling_staff_id=1)
    assert e["status"] == "Follow-Up" and e["last_follow_up"]["note"] == "old client"  # a bare status change is no contact
    assert ok(admin.get(f"/enquiries/{code}/activities"))[0]["action"] == "Status updated"


def test_not_interested_needs_a_reason_and_only_admin_reopens(admin, course, make_staff):
    staff = make_staff(["students.view", "students.create", "enquiries.edit"])
    code = new(admin, course, next_follow_up_date=day(0))["code"]
    for body in ({}, {"lost_reason": "Other"}, {"lost_reason": "  "}, {"lost_reason": "Distance", "next_follow_up_date": day(1)}):
        assert follow(staff, code, "Not Interested", 422, **body)[0] == 422
    assert follow(staff, code, "Pending", 422, lost_reason="Distance")[0] == 422
    assert follow(staff, code, "Pending", 422, outcome="Not interested")[0] == 422
    e = follow(staff, code, "Not Interested", outcome="Not interested", lost_reason="Distance")
    assert e["status"] == "Not Interested" and e["lost_reason"] == "Distance" and e["next_follow_up_date"] is None and e["follow_up_state"] is None
    # closed: no follow-up, no back door through edit, no admission, until the Admin reopens it
    assert follow(staff, code, "Pending", 409) == (409, "ENQUIRY_CLOSED")
    assert staff.patch(f"/enquiries/{code}", json={"status": "New"}).json()["error"]["code"] == "ENQUIRY_CLOSED"
    assert staff.patch(f"/enquiries/{code}", json={"next_follow_up_date": day(1)}).status_code == 409
    assert ok(staff.patch(f"/enquiries/{code}", json={"remark": "Corrected"}))["status"] == "Not Interested"
    r = admin.post(f"/enquiries/{code}/convert", json=admission_body(course))
    assert r.status_code == 409 and r.json()["error"]["code"] == "ENQUIRY_CLOSED"
    r = staff.post(f"/enquiries/{code}/reopen", json={"reason": "Changed their mind"})
    assert r.status_code == 403
    assert admin.post(f"/enquiries/{code}/reopen", json={"reason": "no"}).status_code == 422
    e = ok(admin.post(f"/enquiries/{code}/reopen", json={"reason": "Changed their mind"}))
    assert e["status"] == "Follow-Up" and e["lost_reason"] is None
    r = admin.post(f"/enquiries/{code}/reopen", json={"reason": "Again please"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ENQUIRY_NOT_CLOSED"
    with SessionLocal() as db:
        log = db.scalars(select(AuditLog).where(AuditLog.action == "ENQUIRY_REOPENED")).one()
        assert log.reason == "Changed their mind" and log.before_data["lost_reason"] == "Distance"
    assert ok(admin.post(f"/enquiries/{code}/convert", json=admission_body(course)), 201)["student"]


def test_follow_up_dates_are_checked(admin):
    code = new(admin)["code"]
    ahead = (datetime.now(settings.tz) + timedelta(hours=2)).isoformat()
    assert follow(admin, code, expect=400, contacted_at=ahead) == (400, "CONTACT_TIME_IN_FUTURE")
    assert follow(admin, code, expect=400, contacted_at=f"{day(-1)}T23:59:00") == (400, "CONTACT_TIME_TOO_EARLY")
    assert follow(admin, code, expect=400, next_follow_up_date=day(-1)) == (400, "NEXT_FOLLOW_UP_IN_PAST")
    assert follow(admin, code, expect=400, next_follow_up_date=day(800)) == (400, "FOLLOW_UP_DATE_TOO_FAR")
    assert follow(admin, code, next_follow_up_date=day(0))["follow_up_state"] == "today"
    assert follow(admin, code, next_follow_up_date=None)["next_follow_up_date"] is None
    with SessionLocal() as db:  # refused requests leave no history
        assert len(db.scalars(select(EnquiryActivity)).all()) == 3


def test_responsible_person(admin, make_staff):
    staff = make_staff(["students.view"], "deskb")
    uid = ok(staff.get("/auth/me"))["id"]
    code = new(admin)["code"]
    assert follow(admin, code, handling_staff_id=uid, note="Please call")["handling_staff"]["id"] == uid
    assert listed(admin, "total", staff_id=uid) == [code]
    assert follow(admin, code, expect=400, handling_staff_id=999) == (400, "STAFF_NOT_FOUND")
    with engine.begin() as c:
        c.execute(text("UPDATE users SET is_active = false WHERE id = :i"), {"i": uid})
    assert follow(admin, code, expect=400, handling_staff_id=uid) == (400, "STAFF_NOT_FOUND")


def test_the_same_follow_up_twice_is_saved_once(admin):
    code = new(admin)["code"]
    body = {"status": "Pending", "note": "double click", "contacted_at": datetime.now(settings.tz).replace(microsecond=0).isoformat(), "next_follow_up_date": day(1)}
    results = []
    threads = [threading.Thread(target=lambda: results.append(admin.post(f"/enquiries/{code}/followups", json=body))) for _ in range(3)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert [r.status_code for r in results] == [201] * 3 and sum(bool(r.json().get("replayed")) for r in results) == 2
    assert len(ok(admin.get(f"/enquiries/{code}/activities"))) == 2


def test_converted_and_deleted_enquiries_take_no_follow_up(admin, board):
    assert follow(admin, board["converted"], expect=409) == (409, "ENQUIRY_CONVERTED")
    assert follow(admin, board["deleted"], expect=404)[0] == 404
    assert admin.post(f"/enquiries/{board['deleted']}/messages", json={"recipient": "student"}).status_code == 404
    e = ok(admin.get(f"/enquiries/{board['converted']}"))
    assert e["status"] == "Converted" and e["follow_up_state"] is None and e["next_follow_up_date"] == day(0)  # the date stays as history


def test_database_enforces_reason_with_status(admin):
    code = new(admin)["code"]
    for change in ("status = 'Not Interested'", "lost_reason = 'Distance'", "status = 'Lost'"):
        with pytest.raises(IntegrityError):
            put(code, change)


# ----------------------------------------------------------------- permissions


def test_permissions_are_enforced_by_the_api(admin, make_staff, board):
    viewer, desk, nobody = make_staff(["students.view"]), make_staff(["students.view", "students.create", "reports.view"]), make_staff([])
    code = board["none"]
    assert ok(viewer.get("/enquiries/summary"))["total"] == 7
    assert viewer.post(f"/enquiries/{code}/followups", json={"status": "Pending"}).status_code == 403
    assert viewer.get("/enquiry-reports/course").status_code == 403
    assert desk.get("/enquiry-reports/course").status_code == 200
    assert desk.delete(f"/enquiries/{code}", json={"reason": "Not allowed"}).status_code == 403
    for api in (viewer, desk):
        assert api.post("/message-templates", json={"name": "x", "body_en": "y"}).status_code == 403
        assert api.post("/message-templates/preview", json={"body": "y"}).status_code == 403
    for path in ("/enquiries/summary", "/enquiries", "/enquiry-reports", "/enquiry-reports/course/export.xlsx", "/message-templates"):
        assert nobody.get(path).status_code == 403, path


def test_templates_permission_cannot_be_granted_to_staff(admin, make_staff):
    staff = make_staff(["students.view", "templates.manage"])  # even a row in the database gives nothing
    assert "templates.manage" not in ok(staff.get("/auth/me"))["permissions"]
    assert staff.post("/message-templates", json={"name": "x", "body_en": "y"}).status_code == 403


# ----------------------------------------------------------------- WhatsApp templates


def template(admin, **over):
    body = {"name": "Follow-up", "body_en": "Hello {Student Name}, {Course Name} at {Institute Name}, call {Institute Mobile Number}. {Follow-up Date} {Enquiry ID}",
            "body_mr": "नमस्कार {Student Name}, {Course Name} कोर्ससाठी संपर्क करा."}
    return ok(admin.post("/message-templates", json=body | over), 201)


def test_template_is_personalised_in_both_languages(admin, course, make_staff):
    staff = make_staff(["students.view"])
    t = template(admin)
    code = new(admin, course, name="आर्या पाटील", title="Miss", next_follow_up_date=day(2))["code"]
    due = (today() + timedelta(days=2)).strftime("%d/%m/%Y")
    r = ok(staff.get(f"/message-templates/{t['id']}/render", params={"enquiry": code}))
    assert r == {"text": f"Hello Miss आर्या पाटील, Diploma in Computer Applications at Updaate Computers, call +91 90000 00000. {due} {code}", "missing": []}
    r = ok(staff.get(f"/message-templates/{t['id']}/render", params={"enquiry": code, "language": "mr"}))
    assert r["text"] == "नमस्कार Miss आर्या पाटील, Diploma in Computer Applications कोर्ससाठी संपर्क करा."
    bare = new(admin)["code"]  # no course, no follow-up date: reported, not silently left as {…}
    r = ok(staff.get(f"/message-templates/{t['id']}/render", params={"enquiry": bare}))
    assert r["missing"] == ["Course Name", "Follow-up Date"] and "{" not in r["text"]


def test_template_validation(admin):
    post = lambda **b: admin.post("/message-templates", json={"name": "T"} | b)  # noqa: E731
    assert post().status_code == 422 and post(body_en="   ").status_code == 422
    for body in ("Hi {Student}", "Hi {student name}", "Hi {Student Name", "Hi } there", "{{Student Name}}", "{}"):
        assert post(body_en=body).status_code == 422, body
    assert post(body_en="x" * (mt.BODY_MAX + 1)).status_code == 422
    t = template(admin)
    r = post(name="Follow-up", body_en="x")
    assert r.status_code == 409 and r.json()["error"]["code"] == "TEMPLATE_NAME_EXISTS"
    assert admin.patch(f"/message-templates/{t['id']}", json={"body_en": None, "body_mr": None}).status_code == 400
    t = ok(admin.patch(f"/message-templates/{t['id']}", json={"body_mr": None}))
    assert t["body_mr"] is None
    code = new(admin)["code"]
    assert admin.get(f"/message-templates/{t['id']}/render", params={"enquiry": code, "language": "mr"}).status_code == 400


def test_values_are_plain_text_and_never_expanded_again():
    out, missing = mt.render("A {Student Name} B {Course Name}", {"Student Name": "{Enquiry ID} <b>", "Course Name": "x", "Enquiry ID": "SECRET"})
    assert out == "A {Enquiry ID} <b> B x" and missing == []


def test_preview_with_sample_and_real_enquiry(admin, course):
    r = ok(admin.post("/message-templates/preview", json={"body": "{Student Name} / {Enquiry ID}"}))
    assert r["text"] == "Aarav Sharma / EQ-2026-0001"
    code = new(admin, course, name="Neha Joshi", title="Miss")["code"]
    assert ok(admin.post("/message-templates/preview", json={"body": "{Student Name}", "enquiry_code": code}))["text"] == "Miss Neha Joshi"


def test_inactive_template_is_admin_only(admin, make_staff):
    staff = make_staff(["students.view"])
    t = template(admin)
    assert len(ok(staff.get("/message-templates"))["items"]) == 1
    ok(admin.patch(f"/message-templates/{t['id']}", json={"is_active": False}))
    assert ok(staff.get("/message-templates", params={"include_inactive": True}))["items"] == []
    assert ok(admin.get("/message-templates"))["items"] == [] and len(ok(admin.get("/message-templates", params={"include_inactive": True}))["items"]) == 1
    code = new(admin)["code"]
    assert staff.get(f"/message-templates/{t['id']}/render", params={"enquiry": code}).status_code == 404
    assert staff.post(f"/enquiries/{code}/messages", json={"recipient": "student", "template_id": t["id"]}).status_code == 400


def test_template_picture(admin, make_staff, monkeypatch):
    staff = make_staff(["students.view"])
    t = template(admin)
    url = f"/message-templates/{t['id']}/image"
    up = lambda data, name="offer.png", api=admin: api.post(url, files={"file": (name, data)})  # noqa: E731
    assert up(PNG, api=staff).status_code == 403 and staff.get(url).status_code == 404
    for data in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<html></html>", b"GIF89a....", b""):
        assert up(data).json()["error"]["code"] == "FILE_TYPE_NOT_ALLOWED"
    assert up(PNG + b"x" * mt.IMAGE_MAX_BYTES).json()["error"]["code"] == "FILE_TOO_LARGE"
    assert up(PNG, "aadhaar.png").json()["error"]["code"] == "AADHAAR_NOT_COLLECTED"
    got = ok(up(PNG, "../../evil.jpg"))
    assert got["image"]["mime_type"] == "image/png" and "/" not in got["image"]["name"]  # type from the content, path removed
    r = staff.get(url)
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png" and r.headers["x-content-type-options"] == "nosniff"
    root = Path(settings.file_storage_root)
    stored = [p for p in (root / "templates").rglob("*") if p.is_file()]
    assert stored and all(p.read_bytes().startswith(b"gAAAAA") for p in stored)  # encrypted on disk
    second = b"\xff\xd8\xff\xe0" + b"jpeg" * 10
    ok(up(second))
    assert staff.get(url).content == second
    ok(admin.delete(url))
    assert staff.get(url).status_code == 404 and ok(admin.get("/message-templates"))["items"][0]["image"] is None


def test_opening_whatsapp_is_logged_without_claiming_delivery(admin, make_staff):
    staff = make_staff(["students.view"])
    t = template(admin)
    code = new(admin, parent_mobile="9123456780")["code"]
    ok(staff.post(f"/enquiries/{code}/messages", json={"recipient": "parent", "template_id": t["id"], "language": "mr"}), 201)
    a = ok(admin.get(f"/enquiries/{code}/activities"))[0]
    assert a["action"] == "WhatsApp opened" and "6780" in a["note"] and "9123456780" not in a["note"] and "can't confirm" in a["note"]
    e = ok(admin.get(f"/enquiries/{code}"))
    assert e["last_follow_up"] is None and e["status"] == "New"  # opening a chat is not a follow-up
    bare = new(admin)["code"]
    assert staff.post(f"/enquiries/{bare}/messages", json={"recipient": "parent"}).json()["error"]["code"] == "NO_PARENT_NUMBER"


# ----------------------------------------------------------------- reports and exports


def report(api, slug, **params):
    return ok(api.get(f"/enquiry-reports/{slug}", params=params))


def test_grouped_reports_add_up_to_the_dashboard(admin, course, board):
    c = cards(admin)
    for slug in ("course", "monthly", "source"):
        t = report(admin, slug)["totals"]
        assert (t["enquiries"], t["confirmed"], t["pending"], t["not_interested"]) == (c["total"], c["confirmed"], c["pending_admission"], c["not_interested"]), slug
        assert t["conversion"] == round(100 * c["confirmed"] / c["total"], 1)
    # Module 05, decision N1: the staff report credits each admission to the person who confirmed it and gives no per-person %
    t = report(admin, "staff")["totals"]
    assert (t["enquiries"], t["admissions_confirmed"], t["pending"], t["not_interested"]) == (c["total"], c["confirmed"], c["pending_admission"], c["not_interested"])
    assert "conversion" not in t
    assert report(admin, "status")["totals"]["enquiries"] == c["total"]
    rows = {r["course"]: r for r in report(admin, "course")["items"]}
    assert rows["Undecided"]["enquiries"] == 1 and rows[course["name"]]["conversion"] == round(100 / 6, 1)
    # Module 05: a typed source is its own row (it was merged into "Other"); decision N3 only joins case and spacing variants
    assert {(r["source"], r["type"]): r["enquiries"] for r in report(admin, "source")["items"]} == {("Friends", "Listed"): 6, ("Newspaper advert", "Custom"): 1}
    b = report(admin, "batch")
    assert b["items"] == [{"batch": "DCA Morning A", "course": course["name"], "confirmed": 1}]
    for slug, view in (("follow-ups-today", "follow_up_today"), ("follow-ups-overdue", "follow_up_overdue")):
        r = report(admin, slug)
        assert [x["code"] for x in r["items"]] == listed(admin, view) and r["total"] == c[view]


def test_report_filters_match_the_list(admin, course, board):
    for params in ({"course_id": course["id"]}, {"created_from": day(0)}, {"created_to": day(-1)}, {"source": "Other"}, {"status": "Not Interested"},
                   {"view": "follow_up_overdue"}, {"batch_id": course["slot"]["id"]}, {"staff_id": 1}):
        total = ok(admin.get("/enquiries", params=params))["total"]
        for slug in ("course", "monthly", "staff", "source", "status"):
            assert report(admin, slug, **params)["totals"].get("enquiries", 0) == total, (slug, params)
    assert admin.get("/enquiry-reports/course", params={"created_from": day(0), "created_to": day(-1)}).status_code == 400
    assert admin.get("/enquiry-reports/nope").status_code == 404


def test_monthly_trend_uses_india_months_and_admission_dates(admin, course):
    a, b = new(admin, course)["code"], new(admin, course)["code"]
    first = today().replace(day=1)
    put(a, f"created_at = '{(day_start(first) - timedelta(minutes=1)).isoformat()}'")  # 23:59 on the last day of the month before
    put(b, f"created_at = '{(day_start(first) - timedelta(days=70)).isoformat()}'")
    ok(admin.post(f"/enquiries/{a}/convert", json=admission_body(course)), 201)
    rows = report(admin, "monthly")["items"]
    prev = (first - timedelta(days=1)).strftime("%Y-%m")
    by = {r["key"]: r for r in rows}
    assert [r["key"] for r in rows] == sorted(by) and len(rows) >= 3  # months without enquiries are filled in
    assert by[prev]["enquiries"] == 1 and by[prev]["conversion"] == 100.0 and by[prev]["admissions"] == 0
    assert by[today().strftime("%Y-%m")] | {"enquiries": 0, "admissions": 1} == by[today().strftime("%Y-%m")]


def test_staff_report_counts_who_recorded_the_follow_up(admin, make_staff):
    staff = make_staff(["students.view", "students.create"], "deskc")
    code = new(admin)["code"]
    follow(staff, code, "Pending", note="called", next_follow_up_date=day(0))
    follow(staff, code, "Follow-Up")  # quick status change: not a contact
    rows = {r["staff"]: r for r in report(admin, "staff")["items"]}
    assert rows["Deskc"]["followups_done"] == 1 and rows["Deskc"]["enquiries"] == 1 and rows["Deskc"]["due_today"] == 1
    assert report(admin, "staff", created_to=day(-1))["items"] == []


def test_exports_hold_the_same_rows(admin, board):
    for slug in REPORTS:
        shown, out = report(admin, slug), ok(admin.get(f"/enquiry-reports/{slug}/export"))
        assert out["items"] == shown["items"] and out["totals"] == shown["totals"], slug
        r = admin.get(f"/enquiry-reports/{slug}/export.xlsx")
        assert r.status_code == 200, r.text
        ws = load_workbook(io.BytesIO(r.content)).active
        values = [[c.value for c in row] for row in ws.iter_rows()]
        head = [c["label"] for c in shown["columns"]]
        at = next(i for i, row in enumerate(values) if row[:len(head)] == head)
        assert len(values) - at - 1 == len(shown["items"]) + (1 if shown["totals"] and shown["items"] else 0), slug
    with SessionLocal() as db:
        assert len(db.scalars(select(AuditLog).where(AuditLog.action == "ENQUIRY_REPORT_EXPORTED")).all()) == 2 * len(REPORTS)


def test_export_never_writes_a_formula(admin):
    code = new(admin)["code"]
    follow(admin, code, note="=HYPERLINK(1)", next_follow_up_date=day(0))
    ws = load_workbook(io.BytesIO(admin.get("/enquiry-reports/follow-ups-today/export.xlsx").content)).active
    cell = next(c for row in ws.iter_rows() for c in row if c.value == "=HYPERLINK(1)")
    assert cell.data_type == "s" and cell.quotePrefix


def test_list_export_uses_the_card_filter(admin, board):
    out = ok(admin.get("/enquiries/export", params={"view": "follow_up_pending"}))
    assert {r["code"] for r in out["items"]} == {board["overdue"], board["today"]} and out["filters"]["view"] == "follow_up_pending"
    assert admin.get("/enquiries/export.xlsx", params={"view": "not_interested"}).status_code == 200


# ----------------------------------------------------------------- migration


def _psql():
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    exe = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    return str(exe) if pg_bin and exe.exists() else None


def test_migration_on_module_01_data(tmp_path):
    """Module 01 schema with rows -> migration twice -> data intact, new rules active, API role rights, guarded rollback."""
    psql = _psql()
    if not psql:
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "module 02 migration test")
    name = f"ims_m02_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'ims_api'").fetchone():
            c.execute("CREATE ROLE ims_api NOLOGIN NOINHERIT")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "module 02 migration test")
    before_sql = """
    CREATE TABLE users (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, full_name varchar(160));
    CREATE TABLE files (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, storage_key varchar(300));
    CREATE TABLE permissions (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, code varchar(120) UNIQUE NOT NULL, description text, admin_only boolean DEFAULT false NOT NULL);
    CREATE TABLE user_permissions (user_id bigint REFERENCES users(id), permission_id bigint REFERENCES permissions(id), PRIMARY KEY (user_id, permission_id));
    CREATE TABLE enquiries (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, enquiry_code varchar(40) UNIQUE NOT NULL, student_name varchar(160) NOT NULL,
      status varchar(20) DEFAULT 'New' NOT NULL, created_at timestamptz DEFAULT now() NOT NULL, course_id bigint, reference text, parent_mobile varchar(20),
      CONSTRAINT enquiries_status_check CHECK (status IN ('New','Pending','Follow-Up','Converted')));
    CREATE TABLE enquiry_activities (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, enquiry_id bigint NOT NULL REFERENCES enquiries(id), actor_id bigint,
      old_status varchar(20), new_status varchar(20), note text, created_at timestamptz DEFAULT now() NOT NULL);
    INSERT INTO enquiries (enquiry_code, student_name, status) VALUES ('EQ-1', 'Rahul', 'New'), ('EQ-2', 'आर्या', 'Converted'), ('EQ-3', 'Old', 'Follow-Up');
    INSERT INTO enquiry_activities (enquiry_id, old_status, new_status, note) VALUES (1, NULL, 'New', NULL), (3, 'New', 'Follow-Up', 'जुनी नोंद');
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    run = lambda *a: subprocess.run([psql, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *a], env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)  # noqa: E731
    sql = Path(__file__).resolve().parents[1] / "sql"
    m01, m02, back = (str(sql / n) for n in ("2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql", "2026-12-15_enquiry_module_02_ROLLBACK.sql"))
    rows = "SELECT e.enquiry_code, e.student_name, e.status, a.old_status, a.new_status, a.note FROM enquiries e LEFT JOIN enquiry_activities a ON a.enquiry_id = e.id ORDER BY e.id, a.id"
    try:
        (tmp_path / "before.sql").write_text(before_sql, encoding="utf-8")
        r = run("-f", str(tmp_path / "before.sql"))
        assert r.returncode == 0, r.stderr
        r = run("-f", m02)  # refused before Module 01, and nothing is half-applied
        assert r.returncode != 0 and "IMS_M02_REFUSED" in r.stderr
        assert run("-f", m01).returncode == 0
        with psycopg.connect(target) as c:
            before = c.execute(rows).fetchall()
        for _ in range(2):
            r = run("-f", m02)
            assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute(rows).fetchall() == before
            assert c.execute("SELECT admin_only FROM permissions WHERE code = 'templates.manage'").fetchone() == (True,)
            rights = c.execute("SELECT has_table_privilege('ims_api', 'message_templates', v) FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE']) v").fetchall()
            assert [x[0] for x in rights] == [True, True, True, False]
            assert c.execute("SELECT relrowsecurity FROM pg_class WHERE oid = 'message_templates'::regclass").fetchone()[0]
            c.execute("UPDATE enquiries SET status = 'Not Interested', lost_reason = 'Distance' WHERE id = 1")
            c.commit()
            for bad in ("UPDATE enquiries SET lost_reason = NULL WHERE id = 1", "UPDATE enquiries SET status = 'Gone' WHERE id = 3",
                        "INSERT INTO message_templates (name) VALUES ('empty')", "UPDATE enquiry_activities SET activity_kind = 'X'"):
                with pytest.raises(psycopg.errors.CheckViolation):
                    c.execute(bad)
                c.rollback()
        approve = ("-c", "SET ims.enquiry_m02_rollback_approval = 'LOCAL-TEST'")
        assert "IMS_M02_ROLLBACK_NOT_APPROVED" in run("-f", back).stderr
        assert "IMS_M02_ROLLBACK_BLOCKED" in run(*approve, "-f", back).stderr
        with psycopg.connect(target) as c:
            c.execute("UPDATE enquiries SET status = 'New', lost_reason = NULL WHERE id = 1")
        r = run(*approve, "-f", back)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute(rows).fetchall() == before
            assert c.execute("SELECT to_regclass('public.message_templates')").fetchone() == (None,)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_template_row_needs_a_text():
    with SessionLocal() as db, pytest.raises(IntegrityError):
        db.add(MessageTemplate(name="empty"))
        db.commit()
    assert Enquiry.__table__.c.lost_reason.nullable
