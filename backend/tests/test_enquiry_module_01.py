"""Module 01 – Enquiry management (client final change list, Dec 2026).

Covers ENQ-01 names, ENQ-02 two numbers, ENQ-03 no guardian/email, ENQ-04 education, ENQ-05 source, ENQ-06 edit/delete,
ENQ-07 title -> gender, ENQ-08 exports, ENQ-13 field set, list filters/search, and the migration on legacy data.
All data is synthetic; the database is the suite's throwaway local PostgreSQL.
"""
import io
import os
import subprocess
import uuid
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from openpyxl import load_workbook
from sqlalchemy import select, text
from sqlalchemy.engine import make_url

from app import db_target
from app.common import today
from app.db import SessionLocal, engine
from app.models import AuditLog, Enquiry, EnquiryActivity
from conftest import TEST_DATABASE_URL, admission_body, ok

MARATHI = "आर्या पाटील"


def new(admin, course=None, **over):
    body = {"title": "Mr.", "student_name": "Aarav Sharma", "mobile": "98765 43210", "parent_mobile": "+91 91234 56780",
            "education_qualification": "SSC", "source": "Friends", "remark": "Wants evening batch", "address": "12 Civil Lines"}
    if course:
        body["course_id"] = course["id"]
    return admin.post("/enquiries", json=body | over)


def audits(action):
    with SessionLocal() as db:
        return db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)).all()


# ----------------------------------------------------------------- creation


def test_full_enquiry_without_guardian_or_email(admin, course):
    e = ok(new(admin, course, next_follow_up_date=(today() + timedelta(days=3)).isoformat(), status="Pending"), 201)
    assert e["title"] == "Mr." and e["gender"] == "Male"
    assert e["mobile"] == "9876543210" and e["parent_mobile"] == "9123456780"  # normalized, stored separately
    assert e["education_qualification"] == "SSC" and e["source"] == "Friends" and e["source_kind"] == "Friends"
    assert e["guardian_name"] is None and e["email"] is None
    assert e["status"] == "Pending" and e["enquiry_date"] == today().isoformat()
    assert e["next_follow_up_date"] == (today() + timedelta(days=3)).isoformat() and e["remark"] == "Wants evening batch"
    acts = ok(admin.get(f"/enquiries/{e['code']}/activities"))
    assert [a["status"] for a in acts] == ["Pending"]


def test_marathi_and_punctuated_names_are_accepted(admin):
    for name in (MARATHI, "ज्ञानेश्वर देशमुख", "Mary-Ann D'Souza", "O’Neil", "Dr. Ravi  Kumar "):
        e = ok(new(admin, student_name=name), 201)
        assert e["student_name"] == " ".join(name.split())  # trimmed, inner spaces collapsed
    ok(new(admin, student_name="श्री. सुर्‍या"), 201)  # ZWJ (eyelash ra) used in Marathi spelling


@pytest.mark.parametrize("name", ["Rahul1", "Ravi 2nd", "R@hul", "Riya 😀", "١٢٣", "१२३ पाटील", "   ", "", "...", "<b>X</b>", "Ra_hul"])
def test_invalid_names_are_rejected(admin, name):
    r = new(admin, student_name=name)
    assert r.status_code == 422 and "student_name" in r.json()["error"]["field_errors"], r.text


def test_name_length_limit_is_kept(admin):
    assert new(admin, student_name="A" * 160).status_code == 201
    assert new(admin, student_name="A" * 161).status_code == 422


@pytest.mark.parametrize("field,value", [("mobile", "12345"), ("mobile", "5876543210"), ("parent_mobile", "98765"), ("parent_mobile", "abcdefghij")])
def test_invalid_contact_numbers(admin, field, value):
    r = new(admin, **{field: value})
    assert r.status_code == 422 and field in r.json()["error"]["field_errors"]


def test_parent_number_optional_and_may_equal_student_number(admin):
    assert ok(new(admin, parent_mobile=""), 201)["parent_mobile"] is None
    e = ok(new(admin, parent_mobile="9876543210"), 201)
    assert e["mobile"] == e["parent_mobile"] == "9876543210"  # no automatic overwrite either way, no ban on equal numbers


def test_custom_education_and_source(admin):
    e = ok(new(admin, education_qualification="B.Sc. (Computer Science)", source="Local newspaper"), 201)
    assert e["education_qualification"] == "B.Sc. (Computer Science)"
    assert e["source"] == "Local newspaper" and e["source_kind"] == "Other"
    r = new(admin, education_qualification="Other", source="  other ")
    assert r.status_code == 422 and {"education_qualification", "source"} <= set(r.json()["error"]["field_errors"])
    r = new(admin, source="   ")  # whitespace-only = no source
    assert ok(r, 201)["source"] is None
    assert new(admin, source="=HYPERLINK(1)😀").status_code == 422


def test_legacy_reference_field_still_accepted(admin):
    e = ok(admin.post("/enquiries", json={"student_name": "Old Client", "mobile": "9876543210", "reference": "Walk-in"}), 201)
    assert e["source"] == e["reference"] == "Walk-in"
    assert admin.post("/enquiries", json={"student_name": "Old Client", "mobile": "9876543210", "reference": "A", "source": "B"}).status_code == 400


def test_title_sets_gender_and_mismatch_is_refused(admin):
    assert ok(new(admin, title="Mrs."), 201)["gender"] == "Female"
    assert ok(new(admin, title="Miss", gender="Female"), 201)["gender"] == "Female"
    r = new(admin, title="Mr.", gender="Female")
    assert r.status_code == 400 and r.json()["error"]["code"] == "GENDER_TITLE_MISMATCH"
    assert new(admin, title="Dr.").status_code == 422
    assert new(admin, title="Mr.", gender="Other").status_code == 422  # 'Other' waits for decision R2
    legacy = ok(admin.post("/enquiries", json={"student_name": "No Title", "mobile": "9876543210"}), 201)
    assert legacy["title"] is None and legacy["gender"] is None


def test_follow_up_date_rules(admin):
    assert new(admin, next_follow_up_date=(today() - timedelta(days=1)).isoformat()).json()["error"]["code"] == "FOLLOW_UP_DATE_IN_PAST"
    assert new(admin, next_follow_up_date=(today() + timedelta(days=800)).isoformat()).json()["error"]["code"] == "FOLLOW_UP_DATE_TOO_FAR"
    assert ok(new(admin, next_follow_up_date=today().isoformat()), 201)["next_follow_up_date"] == today().isoformat()
    assert new(admin, status="Converted").status_code == 422  # only conversion makes an enquiry Converted


def test_repeated_submission_with_same_key_creates_one_enquiry(admin, make_staff):
    key = str(uuid.uuid4())
    first = admin.post("/enquiries", json={"student_name": "Double Click", "mobile": "9876543210"}, headers={"Idempotency-Key": key})
    again = admin.post("/enquiries", json={"student_name": "Double Click", "mobile": "9876543210"}, headers={"Idempotency-Key": key})
    assert first.status_code == 201 and again.status_code == 201
    assert first.json()["code"] == again.json()["code"] and again.json()["replayed"] is True
    assert ok(admin.get("/enquiries", params={"q": "Double Click"}))["total"] == 1
    staff = make_staff(["students.view", "students.create"])
    r = staff.post("/enquiries", json={"student_name": "Other User", "mobile": "9876543210"}, headers={"Idempotency-Key": key})
    assert r.status_code == 409 and r.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_concurrent_requests_with_same_key_create_one_enquiry(admin):
    """API retries that arrive together: the unique key lets one insert win; the others replay or get 409, never a 2nd row."""
    from concurrent.futures import ThreadPoolExecutor
    key = str(uuid.uuid4())
    body = {"student_name": "Parallel Retry", "mobile": "9876543299"}
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: admin.post("/enquiries", json=body, headers={"Idempotency-Key": key}), range(4)))
    assert {r.status_code for r in results} <= {201, 409}
    assert all(r.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED" for r in results if r.status_code == 409)
    codes = {r.json()["code"] for r in results if r.status_code == 201}
    assert len(codes) == 1
    assert ok(admin.get("/enquiries", params={"q": "Parallel Retry"}))["total"] == 1
    # the losing transactions roll back their number reservation, so the next enquiry follows without a gap
    nxt = ok(admin.post("/enquiries", json={"student_name": "After Retry", "mobile": "9876543298"}), 201)["code"]
    assert int(nxt.rsplit("-", 1)[1]) == int(codes.pop().rsplit("-", 1)[1]) + 1


def test_enquiry_codes_keep_their_sequence(admin):
    codes = [ok(new(admin), 201)["code"] for _ in range(3)]
    year = today().year
    assert codes == [f"EQ-{year}-0001", f"EQ-{year}-0002", f"EQ-{year}-0003"]
    assert admin.delete(f"/enquiries/{codes[1]}", json={"reason": "Entered twice"}).status_code == 204
    assert ok(new(admin), 201)["code"] == f"EQ-{year}-0004"  # a deleted code is never reused


def test_options_endpoint_lists_client_values(admin):
    o = ok(admin.get("/enquiries/options"))
    assert o["education"][0] == "5th Std." and o["education"][-1] == "Other" and len(o["education"]) == 14
    assert o["sources"][-2:] == ["X (Twitter)", "Other"] and len(o["sources"]) == 13
    assert o["titles"] == [{"title": "Mr.", "gender": "Male"}, {"title": "Mrs.", "gender": "Female"}, {"title": "Miss", "gender": "Female"}]


# ----------------------------------------------------------------- edit


def test_admin_edits_enquiry_with_audit_and_history_kept(admin, course):
    e = ok(new(admin), 201)
    ok(admin.post(f"/enquiries/{e['code']}/followups", json={"status": "Follow-Up", "note": "Called, call back Monday"}), 201)
    out = ok(admin.patch(f"/enquiries/{e['code']}", json={
        "title": "Miss", "student_name": MARATHI, "course_id": course["id"], "parent_mobile": "9000000001",
        "education_qualification": "HSC (Science)", "source": "Instagram", "status": "Pending", "remark": "Corrected",
        "next_follow_up_date": (today() + timedelta(days=1)).isoformat()}))
    assert out["gender"] == "Female" and out["student_name"] == MARATHI and out["course"]["id"] == course["id"]
    assert out["status"] == "Pending" and out["source"] == "Instagram"
    acts = ok(admin.get(f"/enquiries/{e['code']}/activities"))
    assert [a["status"] for a in acts] == ["Pending", "Follow-Up", "New"]  # history kept, edit's status change recorded
    assert acts[1]["note"] == "Called, call back Monday"
    a = audits("ENQUIRY_UPDATED")[-1]
    assert a.before_data["student_name"] == "Aarav Sharma" and a.after_data["student_name"] == MARATHI
    assert a.before_data["reference"] == "Friends" and a.after_data["reference"] == "Instagram"


def test_edit_validates_like_create_and_keeps_old_values(admin):
    e = ok(new(admin), 201)
    assert admin.patch(f"/enquiries/{e['code']}", json={"student_name": "Bad 9"}).status_code == 422
    assert admin.patch(f"/enquiries/{e['code']}", json={"gender": "Female"}).json()["error"]["code"] == "GENDER_TITLE_MISMATCH"
    assert admin.patch(f"/enquiries/{e['code']}", json={"status": "Converted"}).status_code == 422
    ok(admin.patch(f"/enquiries/{e['code']}", json={"remark": "Only the remark"}))
    again = ok(admin.get(f"/enquiries/{e['code']}"))
    assert again["student_name"] == "Aarav Sharma" and again["parent_mobile"] == "9123456780" and again["remark"] == "Only the remark"


def test_old_enquiry_with_digit_in_name_can_be_edited_without_renaming(admin):
    e = ok(new(admin), 201)
    with engine.begin() as c:  # data saved before the name rule existed
        c.execute(text("UPDATE enquiries SET student_name = 'Legacy Name 2' WHERE enquiry_code = :c"), {"c": e["code"]})
    assert ok(admin.patch(f"/enquiries/{e['code']}", json={"remark": "ok"}))["student_name"] == "Legacy Name 2"


def test_staff_cannot_edit_or_delete_without_permission(admin, make_staff):
    e = ok(new(admin), 201)
    staff = make_staff(["students.view", "students.create"])
    r = staff.patch(f"/enquiries/{e['code']}", json={"remark": "x"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"
    assert staff.delete(f"/enquiries/{e['code']}", json={"reason": "Staff tries"}).status_code == 403
    granted = make_staff(["students.view", "students.create", "enquiries.edit", "enquiries.delete"])  # delete is Admin-only
    assert ok(granted.patch(f"/enquiries/{e['code']}", json={"remark": "Granted edit"}))["remark"] == "Granted edit"
    assert granted.delete(f"/enquiries/{e['code']}", json={"reason": "Granted staff tries"}).status_code == 403
    assert ok(admin.get(f"/enquiries/{e['code']}"))["code"] == e["code"]


def test_converted_enquiry_cannot_be_edited_or_deleted(admin, course, enquiry):
    ok(admin.post(f"/enquiries/{enquiry['code']}/convert", json=admission_body(course)), 201)
    r = admin.patch(f"/enquiries/{enquiry['code']}", json={"course_id": None})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ENQUIRY_CONVERTED"
    r = admin.delete(f"/enquiries/{enquiry['code']}", json={"reason": "Wrong course"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ENQUIRY_CONVERTED"


# ----------------------------------------------------------------- delete


def test_admin_soft_delete(admin, course):
    keep = ok(new(admin, course, student_name="Keep Me"), 201)
    gone = ok(new(admin, course, student_name="Delete Me"), 201)
    ok(admin.post(f"/enquiries/{gone['code']}/followups", json={"status": "Pending", "note": "history"}), 201)
    assert admin.delete(f"/enquiries/{gone['code']}", json={"reason": "no"}).status_code == 422  # reason >= 5 characters
    assert admin.delete(f"/enquiries/{gone['code']}").status_code == 422  # reason required
    r = admin.delete(f"/enquiries/{gone['code']}", json={"reason": "Duplicate entry by staff"})
    assert r.status_code == 204
    assert admin.get(f"/enquiries/{gone['code']}").status_code == 404
    lst = ok(admin.get("/enquiries"))
    assert [x["code"] for x in lst["items"]] == [keep["code"]] and lst["total"] == 1
    s = ok(admin.get("/enquiries/summary"))
    assert s["total"] == 1 and s["by_status"]["New"] == 1 and s["by_status"]["Pending"] == 0
    assert admin.post(f"/enquiries/{gone['code']}/followups", json={"status": "Pending"}).status_code == 404
    assert admin.post(f"/enquiries/{gone['code']}/convert", json=admission_body(course)).status_code == 404
    assert ok(admin.get("/search", params={"q": "Delete Me"})).get("enquiries", []) == []
    with SessionLocal() as db:  # row, history and audit stay
        row = db.scalars(select(Enquiry).where(Enquiry.enquiry_code == gone["code"])).one()
        assert row.deleted_at is not None and row.deleted_by == 1 and row.delete_reason == "Duplicate entry by staff"
        assert db.scalar(select(EnquiryActivity.id).where(EnquiryActivity.enquiry_id == row.id).limit(1)) is not None
    a = audits("ENQUIRY_DELETED")
    assert len(a) == 1 and a[0].reason == "Duplicate entry by staff" and a[0].category == "Deleted"


def test_repeated_delete_changes_nothing(admin):
    e = ok(new(admin), 201)
    assert admin.delete(f"/enquiries/{e['code']}", json={"reason": "Test entry one"}).status_code == 204
    r = admin.delete(f"/enquiries/{e['code']}", json={"reason": "Test entry two"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ENQUIRY_ALREADY_DELETED"
    assert len(audits("ENQUIRY_DELETED")) == 1
    with SessionLocal() as db:
        assert db.scalars(select(Enquiry).where(Enquiry.enquiry_code == e["code"])).one().delete_reason == "Test entry one"
    assert admin.delete("/enquiries/EQ-NOPE-1", json={"reason": "Does not exist"}).status_code == 404


def test_soft_delete_shape_is_enforced_by_the_database(admin):
    e = ok(new(admin), 201)
    with pytest.raises(Exception, match="enquiries_soft_delete_check"):
        with engine.begin() as c:
            c.execute(text("UPDATE enquiries SET deleted_at = now() WHERE enquiry_code = :c"), {"c": e["code"]})


# ----------------------------------------------------------------- list, filters, search


@pytest.fixture
def listing(admin, course):
    other = ok(admin.post("/courses", json={"code": "tally", "name": "Tally Prime", "duration_months": 3, "fee": "4000"}), 201)
    rows = [("Asha Kulkarni", "9811111111", "9822222222", course, "Friends", "New"),
            ("Bhavesh Rao", "9833333333", None, other, "Instagram", "Pending"),
            (MARATHI, "9844444444", "9855555555", course, "Local fair", "Follow-Up"),
            ("Chetan Mane", "9866666666", None, other, "Friends", "New")]
    codes = []
    for name, mob, parent, c, src, status in rows:
        codes.append(ok(new(admin, c, student_name=name, mobile=mob, parent_mobile=parent, source=src, status=status), 201)["code"])
    with engine.begin() as conn:  # spread the enquiry dates: 0, 10, 20, 40 days ago
        for code, days in zip(codes, (0, 10, 20, 40)):
            conn.execute(text("UPDATE enquiries SET created_at = now() - make_interval(days => :d) WHERE enquiry_code = :c"), {"d": days, "c": code})
    return {"codes": codes, "course": course, "other": other}


def names(r):
    return [x["student_name"] for x in r["items"]]


def test_filters_individually_and_combined(admin, listing):
    t = today()
    q = lambda **p: ok(admin.get("/enquiries", params=p))  # noqa: E731
    assert q(created_from=(t - timedelta(days=15)).isoformat(), created_to=t.isoformat())["total"] == 2
    assert names(q(course_id=listing["other"]["id"])) == ["Bhavesh Rao", "Chetan Mane"]
    assert names(q(status="Follow-Up")) == [MARATHI]
    assert names(q(source="Friends")) == ["Asha Kulkarni", "Chetan Mane"]
    assert names(q(source="Other")) == [MARATHI]  # custom sources group under Other
    assert names(q(course_id=listing["other"]["id"], source="Friends", status="New",
                   created_from=(t - timedelta(days=60)).isoformat())) == ["Chetan Mane"]
    assert q(course_id=listing["course"]["id"], status="Pending")["total"] == 0
    r = admin.get("/enquiries", params={"created_from": t.isoformat(), "created_to": (t - timedelta(days=1)).isoformat()})
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_RANGE"


def test_search_by_name_numbers_and_code(admin, listing):
    q = lambda s: names(ok(admin.get("/enquiries", params={"q": s})))  # noqa: E731
    assert q("asha") == ["Asha Kulkarni"]
    assert q("पाटील") == [MARATHI]
    assert q("98444 44444") == [MARATHI]          # student mobile, spaces ignored
    assert q("+91 98555 55555") == [MARATHI]      # parent number, +91 ignored
    assert q(listing["codes"][1]) == ["Bhavesh Rao"]
    assert q("zzz") == []


def test_pagination_keeps_order_and_total(admin, listing):
    p1 = ok(admin.get("/enquiries", params={"page_size": 3}))
    p2 = ok(admin.get("/enquiries", params={"page_size": 3, "page": 2}))
    assert p1["total"] == 4 and p1["pages"] == 2 and len(p1["items"]) == 3 and len(p2["items"]) == 1
    assert names(p1) + names(p2) == ["Asha Kulkarni", "Bhavesh Rao", MARATHI, "Chetan Mane"]  # newest first


# ----------------------------------------------------------------- exports


def test_excel_export_matches_filters_across_pages(admin, listing):
    ok(new(admin, listing["course"], student_name="Deleted Row", source="Friends"), 201)
    code = ok(admin.get("/enquiries", params={"q": "Deleted Row"}))["items"][0]["code"]
    assert admin.delete(f"/enquiries/{code}", json={"reason": "Remove before export"}).status_code == 204
    r = admin.get("/enquiries/export.xlsx", params={"source": "Friends"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxmlformats")
    ws = load_workbook(io.BytesIO(r.content)).active
    rows = [[c.value for c in row] for row in ws.iter_rows()]
    header = next(i for i, row in enumerate(rows) if row[0] == "Enquiry ID")
    assert rows[header] == ["Enquiry ID", "Student name", "Student mobile", "Parent / relative WhatsApp", "Education qualification",
                            "Course interested", "Enquiry date", "Enquiry source", "Follow-up date", "Status", "Remarks", "Address"]
    data = rows[header + 1:]
    assert [d[1] for d in data] == ["Mr. Asha Kulkarni", "Mr. Chetan Mane"]  # deleted row excluded, all pages included
    assert data[0][3] == "9822222222" and data[0][4] == "SSC" and data[0][7] == "Friends"
    assert any(row[0] == "Filters" and "source=Friends" in row[1] for row in rows[:header])
    full = ok(admin.get("/enquiries/export"))
    assert full["total"] == 4 and ok(admin.get("/enquiries", params={"page_size": 1}))["total"] == 4


def test_excel_keeps_marathi_and_blocks_formulas(admin):
    ok(new(admin, student_name=MARATHI, remark="=HYPERLINK(\"http://x\")", address="+91 road, @home"), 201)
    ws = load_workbook(io.BytesIO(admin.get("/enquiries/export.xlsx").content)).active
    row = [c for c in ws[ws.max_row]]
    assert row[1].value == f"Mr. {MARATHI}"
    assert row[10].value == '=HYPERLINK("http://x")' and row[10].data_type == "s" and row[10].quotePrefix
    assert row[11].data_type == "s" and row[11].quotePrefix


def test_json_export_for_pdf(admin, listing):
    out = ok(admin.get("/enquiries/export", params={"status": "Follow-Up"}))
    assert out["total"] == 1 and out["items"][0]["student_name"] == MARATHI and out["columns"][0] == "Enquiry ID"
    assert out["filters"] == {"status": "Follow-Up"}
    assert "id" not in out["items"][0]  # public codes only
    assert len(audits("ENQUIRY_EXPORTED")) == 1


def test_export_requires_list_and_report_permission(admin, make_staff):
    ok(new(admin), 201)
    viewer = make_staff(["students.view"])
    assert viewer.get("/enquiries").status_code == 200
    assert viewer.get("/enquiries/export.xlsx").status_code == 403
    assert viewer.get("/enquiries/export").status_code == 403
    reporter = make_staff(["reports.view"])
    assert reporter.get("/enquiries/export.xlsx").status_code == 403
    both = make_staff(["students.view", "reports.view"])
    assert both.get("/enquiries/export.xlsx").status_code == 200


def test_export_size_cap(admin, monkeypatch):
    from app.routers import enquiries
    monkeypatch.setattr(enquiries, "EXPORT_MAX_ROWS", 1)
    ok(new(admin), 201)
    ok(new(admin), 201)
    r = admin.get("/enquiries/export.xlsx")
    assert r.status_code == 400 and r.json()["error"]["code"] == "EXPORT_TOO_LARGE"


# ----------------------------------------------------------------- regression: conversion still works


def test_new_style_enquiry_converts_to_admission(admin, course):
    e = ok(new(admin, course, student_name="Neha Joshi", title="Miss"), 201)
    s = ok(admin.post(f"/enquiries/{e['code']}/convert", json=admission_body(course, full_name="Neha Joshi", gender="Female")), 201)
    assert s["student"]["code"].startswith("UC-")
    after = ok(admin.get(f"/enquiries/{e['code']}"))
    assert after["status"] == "Converted" and after["student_code"] == s["student"]["code"]


# ----------------------------------------------------------------- migration on representative legacy data


def _psql():
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    exe = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    return str(exe) if pg_bin and exe.exists() else None


def test_migration_on_legacy_schema_and_data(tmp_path):
    """Old (pre-Module 01) enquiries table + legacy rows -> migration twice -> data intact, new rules active, rollback guarded."""
    psql = _psql()
    if not psql:
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "module 01 migration test")
    name = f"ims_m01_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "module 01 migration test")
    legacy = """
    CREATE TABLE users (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, full_name varchar(160));
    CREATE TABLE permissions (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, code varchar(120) UNIQUE NOT NULL, description text, admin_only boolean DEFAULT false NOT NULL);
    CREATE TABLE user_permissions (user_id bigint REFERENCES users(id), permission_id bigint REFERENCES permissions(id), PRIMARY KEY (user_id, permission_id));
    CREATE TABLE enquiries (id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, enquiry_code varchar(40) UNIQUE NOT NULL,
      student_name varchar(160) NOT NULL, guardian_name varchar(160), mobile varchar(20) NOT NULL, email varchar(255), address text,
      reference text, course_id bigint, course_subtype_id bigint, status varchar(20) DEFAULT 'New' NOT NULL, handling_staff_id bigint,
      created_by bigint, created_at timestamptz DEFAULT now() NOT NULL, updated_at timestamptz DEFAULT now() NOT NULL,
      CONSTRAINT enquiries_status_check CHECK (status IN ('New','Pending','Follow-Up','Converted')));
    INSERT INTO users (full_name) VALUES ('Admin');
    INSERT INTO permissions (code) VALUES ('students.view');
    INSERT INTO enquiries (enquiry_code, student_name, guardian_name, mobile, email, reference, status) VALUES
      ('EQ-2026-0001', 'Rahul 2', 'Suresh', '9876543210', 'r@example.com', 'Walk-in from road', 'New'),
      ('EQ-2026-0002', 'आर्या पाटील', NULL, '9811111111', NULL, 'Friends', 'Converted'),
      ('EQ-2026-0003', 'Old Row', NULL, '9822222222', NULL, NULL, 'Follow-Up');
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    run = lambda *a: subprocess.run([psql, "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *a], env=env, capture_output=True, text=True, timeout=120)  # noqa: E731
    sql = Path(__file__).resolve().parents[1] / "sql"
    try:
        assert run("-c", legacy).returncode == 0
        with psycopg.connect(target) as c:
            before = c.execute("SELECT enquiry_code, student_name, guardian_name, mobile, email, reference, status FROM enquiries ORDER BY id").fetchall()
        for _ in range(2):  # safe to run twice
            r = run("-f", str(sql / "2026-12-14_enquiry_module_01.sql"))
            assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            after = c.execute("SELECT enquiry_code, student_name, guardian_name, mobile, email, reference, status FROM enquiries ORDER BY id").fetchall()
            assert after == before  # historical values untouched, codes unchanged
            assert c.execute("SELECT count(*) FROM enquiries WHERE title IS NULL AND deleted_at IS NULL AND parent_mobile IS NULL").fetchone()[0] == 3
            assert c.execute("SELECT code, admin_only FROM permissions WHERE code LIKE 'enquiries.%' ORDER BY code").fetchall() == [
                ("enquiries.delete", True), ("enquiries.edit", False)]
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute("UPDATE enquiries SET title = 'Dr.' WHERE id = 1")
            c.rollback()
            with pytest.raises(psycopg.errors.CheckViolation):
                c.execute("UPDATE enquiries SET deleted_at = now() WHERE id = 1")
            c.rollback()
        r = run("-f", str(sql / "2026-12-14_enquiry_module_01_ROLLBACK.sql"))  # refused without the owner's approval setting
        assert r.returncode != 0 and "IMS_M01_ROLLBACK_NOT_APPROVED" in r.stderr
        r = run("-c", "SET ims.enquiry_m01_rollback_approval = 'LOCAL-TEST'", "-f", str(sql / "2026-12-14_enquiry_module_01_ROLLBACK.sql"))
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            cols = {x[0] for x in c.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'enquiries'").fetchall()}
            assert "title" not in cols and "deleted_at" not in cols
            assert c.execute("SELECT enquiry_code, student_name, guardian_name, mobile, email, reference, status FROM enquiries ORDER BY id").fetchall() == before
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
