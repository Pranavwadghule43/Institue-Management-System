"""Module 08 - Communication: WhatsApp templates (categories, English / Marathi, placeholders), wa.me links, the "WhatsApp opened"
log, one fee reminder per student and day, Module 06 lifecycle rules, communication settings and the notification bell.

Run as the owner and with IMS_TEST_API_ROLE=1 (every request as the limited ims_api role). The migration test runs the SQL
for both runtime roles (ims_api, knowit_ims_api) with IMS_TEST_PG_BIN set.
"""
import os
import subprocess
import uuid
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import db_target
from app.common import today
from app.db import engine
from app.routers import communication as cm
from app.routers import message_templates as mt
from conftest import TEST_DATABASE_URL, admission_body, ok
from test_academics_module_04 import SQL
from test_schema_drift import LATER_PWRESET, drift, without

STAFF = ["students.view", "fees.view", "reminders.view", "receipts.view_print", "service_bill.create"]
MR = "नमस्कार {Student Name}, {Amount} रक्कम {Due Date} पर्यंत भरावी. शिल्लक {Balance}."
EN = "Dear {Student Name} ({Student ID}), {Amount} is due on {Due Date}. Balance {Balance}. {Institute Name} & co #1 + more?"


def err(r, status):
    assert r.status_code == status, f"{r.status_code}: {r.text}"
    return r.json()["error"]["code"] if status >= 400 and status != 422 else r.json()


def tpl(api, category="fee_reminder", name=None, **over):
    body = {"name": name or f"T {category}", "category": category, "body_en": EN, "body_mr": MR} | over
    return ok(api.post("/message-templates", json=body), 201)


def set_status(code, status):
    with engine.begin() as c:
        c.execute(text("UPDATE students SET status = :s WHERE student_code = :c"), {"s": status, "c": code})


def q(sql, **p):
    with engine.begin() as c:
        r = c.execute(text(sql), p)
        return r.fetchall() if r.returns_rows else r.rowcount


def render(api, t, code, context="student", **kw):
    return api.post("/communication/render", json={"template_id": t["id"], "context": context, "code": code} | kw)


# ----------------------------------------------------------------- templates: categories, permissions, languages


def test_template_categories_and_admin_only_management(admin, make_staff):
    staff = make_staff(STAFF + ["templates.manage"])  # Admin-only: the grant gives nothing
    assert staff.post("/message-templates", json={"name": "x", "category": "fee_reminder", "body_en": "Hi"}).status_code == 403
    fee = tpl(admin)
    enq = ok(admin.post("/message-templates", json={"name": "Old client", "body_en": "Hello {Student Name}"}), 201)
    assert enq["category"] == "enquiry_follow_up" and fee["category"] == "fee_reminder"  # clients before Module 08 still work
    assert staff.patch(f"/message-templates/{fee['id']}", json={"is_active": False}).status_code == 403
    listed = ok(staff.get("/message-templates", params={"category": "fee_reminder"}))
    assert [t["name"] for t in listed["items"]] == ["T fee_reminder"] and "{Amount}" not in listed["placeholders"] and "Amount" in listed["placeholders"]
    assert {c["value"] for c in listed["categories"]} == set(mt.CATEGORIES)
    ok(admin.patch(f"/message-templates/{fee['id']}", json={"is_active": False}))
    ok(admin.patch(f"/message-templates/{fee['id']}", json={"is_active": True}))
    ok(admin.patch(f"/message-templates/{fee['id']}", json={"name": "Fee reminder EN/MR"}))
    actions = [a for (a,) in q("SELECT action FROM audit_logs WHERE entity_type = 'Message Template' AND entity_id = :i ORDER BY id", i=str(fee["id"]))]
    assert actions == ["TEMPLATE_CREATED", "TEMPLATE_DEACTIVATED", "TEMPLATE_ACTIVATED", "TEMPLATE_UPDATED"]
    ok(admin.patch(f"/message-templates/{fee['id']}", json={"is_active": False}))
    assert ok(staff.get("/message-templates", params={"category": "fee_reminder"}))["items"] == []


@pytest.mark.parametrize("category, body, ok_", [
    ("enquiry_follow_up", "Hello {Amount}", False),  # fee placeholders don't belong to an enquiry
    ("enquiry_follow_up", "Hello {Parent Name}, {Follow-up Date}", True),
    ("fee_reminder", "Pay {Amount} by {Due Date}, balance {Balance}", True),
    ("fee_reminder", "Bill {Bill Number}", False),
    ("payment_receipt", "Receipt {Receipt Number}: {Amount}", True),
    ("batch_reminder", "{Batch Name} at {Batch Time}", True),
    ("batch_reminder", "{Amount}", False),
    ("service_bill", "{Customer Name}, bill {Bill Number}: {Amount}", True),
    ("service_bill", "{Student Name}", False),
    ("admission_confirmation", "Welcome {Student Name}, {Course Name}, {Batch Name}, {Admission Date}", True),
    ("fee_reminder", "Hi {Aadhaar}", False), ("fee_reminder", "Your password {Password}", False),  # never placeholders
])
def test_placeholders_depend_on_category(admin, category, body, ok_):
    r = admin.post("/message-templates", json={"name": "T", "category": category, "body_en": body})
    assert r.status_code == (201 if ok_ else 422), r.text


def test_marathi_and_english_texts_are_validated(admin):
    post = lambda **b: admin.post("/message-templates", json={"name": "L", "category": "fee_reminder"} | b)  # noqa: E731
    for body in ({"body_mr": "Namaskar {Student Name}"},  # Marathi needs Devanagari
                 {"body_en": "नमस्कार {Student Name}"},  # Marathi in the English box
                 {"body_mr": "{Student Name} {Amount}"},  # no Marathi words at all
                 {"body_en": "Hi\x07 there"}):
        r = post(**body)
        assert r.status_code == 422 and list(body)[0] in r.text, r.text
    t = ok(post(body_mr="नमस्कार {Student Name}, {Amount} भरा."), 201)
    assert t["body_en"] is None
    # changing the category checks the stored texts again
    assert err(admin.patch(f"/message-templates/{t['id']}", json={"category": "service_bill"}), 400) == "TEMPLATE_TEXT_INVALID"
    ok(admin.patch(f"/message-templates/{t['id']}", json={"category": "fee_reminder", "body_en": "Pay {Amount}"}))


def test_preview_by_category_uses_sample_values_and_footer(admin):
    ok(admin.patch("/communication/settings", json={"whatsapp_footer_en": "– {Institute Name}, {Institute Mobile Number}"}))
    r = ok(admin.post("/message-templates/preview", json={"body": "{Customer Name}: {Bill Number} {Amount}", "category": "service_bill", "language": "en"}))
    assert r["text"] == "Sunita Patil: SB-2026-0001 ₹1,500.00\n\n– Updaate Computers, +91 90000 00000" and r["missing"] == []
    assert admin.post("/message-templates/preview", json={"body": "{Bill Number}", "category": "fee_reminder"}).status_code == 422
    assert admin.post("/message-templates/preview", json={"body": "नमस्कार", "category": "fee_reminder", "language": "en"}).status_code == 422


# ----------------------------------------------------------------- rendering for a student, receipt and bill


def test_fee_reminder_renders_amounts_dates_and_encoded_link(admin, make_staff, student):
    staff = make_staff(STAFF)
    t = tpl(admin)
    code = student["student"]["code"]
    fs = ok(admin.get(f"/fees/students/{code}/summary"))
    due = fs["next_due"]
    r = ok(render(staff, t, code))
    amount = cm._rupees(float(due["amount"]))
    due_s = date.fromisoformat(str(due["due_date"])).strftime("%d/%m/%Y")
    expect = f"Dear Aarav Sharma ({code}), {amount} is due on {due_s}. Balance {cm._rupees(float(fs['balance']))}. Updaate Computers & co #1 + more?"
    assert r["text"] == expect and r["missing"] == [] and r["number_last4"] == "3210"
    link = urlparse(r["link"])
    assert link.netloc == "wa.me" and link.path == "/919876543210"
    assert set(parse_qs(link.query)) == {"text"} and parse_qs(link.query)["text"] == [r["text"]]  # & # + ? can't break the link
    assert " " not in r["link"] and "#" not in r["link"] and "&co" not in r["link"]
    assert unquote(r["app_link"].split("&text=")[1]) == r["text"] and r["app_link"].startswith("whatsapp://send?phone=919876543210&text=")
    mr = ok(render(staff, t, code, language="mr"))
    assert mr["text"].startswith("नमस्कार ") and "रक्कम" in mr["text"] and parse_qs(urlparse(mr["link"]).query)["text"] == [mr["text"]]
    assert ok(render(staff, t, code, recipient="other", number="+91 91234 56789"))["link"].startswith("https://wa.me/919123456789?text=")
    assert err(render(staff, t, code, recipient="other", number="12345"), 400) == "INVALID_NUMBER"
    assert err(render(staff, t, code, recipient="parent"), 400) == "NO_NUMBER"  # no parent number recorded
    assert err(render(staff, t, code, recipient="customer"), 400) == "RECIPIENT_NOT_AVAILABLE"
    assert err(render(staff, t, code, context="receipt"), 400) == "TEMPLATE_WRONG_CATEGORY"


def test_render_permissions_follow_the_record(admin, make_staff, student):
    t = tpl(admin)
    assert render(make_staff(["students.view"]), t, student["student"]["code"]).status_code == 403  # a fee reminder needs reminders.view
    assert render(make_staff(["reminders.view"]), t, student["student"]["code"]).status_code == 200
    batch = tpl(admin, "batch_reminder", body_en="{Student Name}: {Batch Name} {Batch Time}", body_mr=None)
    r = ok(render(make_staff(["students.view"]), batch, student["student"]["code"]))
    assert r["text"].endswith("DCA Morning A 8:00 AM – 9:30 AM, Mon - Sat")
    inactive = tpl(admin, "batch_reminder", name="off", body_en="{Batch Name}", body_mr=None, is_active=False)
    assert err(render(make_staff(["students.view"]), inactive, student["student"]["code"]), 404) == "TEMPLATE_NOT_FOUND"


@pytest.mark.parametrize("status", ["Inactive", "Dropout", "Completed", "Left"])
def test_lifecycle_only_active_students_get_reminders(admin, make_staff, student, status):
    staff = make_staff(STAFF)
    code = student["student"]["code"]
    fee, batch = tpl(admin), tpl(admin, "batch_reminder", body_en="{Batch Name}", body_mr=None)
    ok(staff.post(f"/fees/reminders/{code}/opened-whatsapp", json={}), 201)
    set_status(code, status)
    for t in (fee, batch):
        assert err(render(staff, t, code), 409) == "STUDENT_NOT_ACTIVE"
    assert err(staff.post("/communication/opened", json={"context": "student", "code": code, "category": "fee_reminder"}), 409) == "STUDENT_NOT_ACTIVE"
    assert err(staff.post(f"/fees/reminders/{code}/opened-whatsapp", json={}), 409) == "STUDENT_NOT_ACTIVE"
    assert code not in {r["student"]["code"] for r in ok(staff.get("/fees/reminders", params={"tab": "pending"}))["items"]}
    assert len(ok(staff.get(f"/fees/reminders/{code}/history"))["items"]) == 1  # history is kept
    receipt = q("SELECT receipt_code FROM fee_receipts r JOIN students s ON s.id = r.student_id WHERE s.student_code = :c", c=code)[0][0]
    rt = tpl(admin, "payment_receipt", body_en="Receipt {Receipt Number} for {Amount}", body_mr=None)
    assert ok(render(staff, rt, receipt, context="receipt"))["text"] == f"Receipt {receipt} for ₹500.00"  # a receipt can still be shared


def test_receipt_and_bill_messages(admin, make_staff, student, job, catalog):
    receipt = q("SELECT receipt_code FROM fee_receipts r JOIN students s ON s.id = r.student_id WHERE s.student_code = :c", c=student["student"]["code"])[0][0]
    rt = tpl(admin, "payment_receipt", body_en="{Student Name}: {Receipt Number}, {Amount}, balance {Balance}", body_mr=None)
    r = ok(render(make_staff(["receipts.view_print"]), rt, receipt, context="receipt"))
    assert r["text"].endswith(f"{receipt}, ₹500.00, balance ₹7,000.00")
    assert render(make_staff(["students.view"]), rt, receipt, context="receipt").status_code == 403
    bill = ok(admin.post("/service-bills", json={"job_code": job["code"], "items": [{"service_id": catalog["pan"]["id"], "quantity": 1}]}), 201)["code"]
    bt = tpl(admin, "service_bill", body_en="Dear {Customer Name}, bill {Bill Number}: {Amount}, due {Balance}.", body_mr="नमस्कार {Customer Name}, बिल {Bill Number}.")
    desk = make_staff(["service_bill.create"])
    r = ok(render(desk, bt, bill, context="bill", recipient="customer"))
    assert r["text"] == f"Dear Sunita Devi, bill {bill}: ₹250.00, due ₹250.00." and r["number_last4"] == "2334"
    assert render(make_staff(["students.view"]), bt, bill, context="bill", recipient="customer").status_code == 403
    ok(desk.post("/communication/opened", json={"context": "bill", "code": bill, "category": "service_bill", "template_id": bt["id"], "recipient": "customer"}), 201)
    assert [(h["category"], h["number_last4"]) for h in ok(desk.get("/communication/history", params={"context": "bill", "code": bill}))["items"]] == [("service_bill", "2334")]


def test_enquiry_dialog_refuses_templates_of_other_categories(admin, make_staff, enquiry):
    staff = make_staff(["students.view"])
    fee = tpl(admin)
    assert err(staff.post(f"/enquiries/{enquiry['code']}/messages", json={"recipient": "student", "template_id": fee["id"]}), 400) == "TEMPLATE_NOT_AVAILABLE"
    assert err(staff.get(f"/message-templates/{fee['id']}/render", params={"enquiry": enquiry["code"]}), 400) == "TEMPLATE_WRONG_CATEGORY"
    e = ok(admin.post("/message-templates", json={"name": "E", "body_en": "Hi {Student Name}"}), 201)
    ok(staff.post(f"/enquiries/{enquiry['code']}/messages", json={"recipient": "student", "template_id": e["id"]}), 201)
    r = ok(render(staff, e, enquiry["code"], context="enquiry"))
    assert r["text"] == "Hi Aarav Sharma" and r["number_last4"] == "3210"


# ----------------------------------------------------------------- "opened" log and duplicate prevention


def test_opened_is_recorded_once_and_never_as_sent(admin, make_staff, student):
    staff = make_staff(STAFF)
    t = tpl(admin)
    code = student["student"]["code"]
    body = {"context": "student", "code": code, "category": "fee_reminder", "template_id": t["id"], "language": "mr"}
    first = ok(staff.post("/communication/opened", json=body), 201)
    again = ok(staff.post("/communication/opened", json=body), 201)
    assert first["status"] == "opened" and not first["duplicate"] and again["duplicate"] and again["reminder"]["duplicate"]
    old = ok(staff.post(f"/fees/reminders/{code}/opened-whatsapp", json={}), 201)  # the older button: the same reminder of today
    assert set(old) == {"student_code", "opened_at", "channel"} and old["opened_at"] == again["reminder"]["opened_at"]
    assert q("SELECT count(*) FROM fee_reminder_events")[0][0] == 1
    assert q("SELECT count(*) FROM whatsapp_open_events")[0][0] == 1
    assert q("SELECT count(*) FROM audit_logs WHERE action = 'WHATSAPP_OPENED'")[0][0] == 1
    (summary,) = q("SELECT summary FROM audit_logs WHERE action = 'WHATSAPP_OPENED'")[0]
    assert "3210" in summary and "9876543210" not in summary and "sent" in summary and "can't confirm" in summary
    row = q("SELECT number_last4, recipient, language FROM whatsapp_open_events")[0]
    assert tuple(row) == ("3210", "student", "mr")
    # yesterday's reminder does not block today's; history keeps both
    q("UPDATE fee_reminder_events SET dedupe_key = replace(dedupe_key, :t, :y), opened_at = opened_at - interval '1 day'",
      t=today().isoformat(), y=(today() - timedelta(days=1)).isoformat())
    ok(staff.post(f"/fees/reminders/{code}/opened-whatsapp", json={}), 201)
    assert len(ok(staff.get(f"/fees/reminders/{code}/history"))["items"]) == 2
    rows = ok(staff.get("/fees/reminders", params={"tab": "pending"}))["items"]
    assert next(r for r in rows if r["student"]["code"] == code)["last_reminded_at"] is not None


def test_opened_validates_category_template_and_number(admin, make_staff, student):
    staff = make_staff(STAFF)
    fee, batch = tpl(admin), tpl(admin, "batch_reminder", body_en="{Batch Name}", body_mr=None)
    base = {"context": "student", "code": student["student"]["code"]}
    assert err(staff.post("/communication/opened", json=base | {"category": "service_bill"}), 400) == "TEMPLATE_WRONG_CATEGORY"
    assert err(staff.post("/communication/opened", json=base | {"category": "fee_reminder", "template_id": batch["id"]}), 400) == "TEMPLATE_WRONG_CATEGORY"
    assert err(staff.post("/communication/opened", json=base | {"category": "fee_reminder", "recipient": "other", "number": "123"}), 400) == "INVALID_NUMBER"
    assert staff.post("/communication/opened", json={"context": "enquiry", "code": "EQ-1", "category": "enquiry_follow_up"}).status_code == 422
    assert make_staff(["students.view"]).post("/communication/opened", json=base | {"category": "fee_reminder", "template_id": fee["id"]}).status_code == 403
    assert q("SELECT count(*) FROM whatsapp_open_events")[0][0] == 0


def test_fully_paid_student_has_no_fee_reminder(admin, make_staff, course, enquiry):
    body = {k: v for k, v in admission_body(course, paid_now="7500").items() if k not in ("installment_count", "first_due_date")}
    s = ok(admin.post(f"/enquiries/{enquiry['code']}/convert", json=body), 201)
    t = tpl(admin)
    assert err(render(make_staff(STAFF), t, s["student"]["code"]), 409) == "NOTHING_DUE"


# ----------------------------------------------------------------- settings


def test_communication_settings_are_admin_only_and_validated(admin, make_staff):
    staff = make_staff(STAFF + ["settings.manage", "templates.manage"])
    assert staff.get("/communication/settings").status_code == 403
    assert staff.patch("/communication/settings", json={"whatsapp_footer_en": "x"}).status_code == 403
    s = ok(admin.patch("/communication/settings", json={"name": "Updaate Computers", "phone": "9000000000", "email": "office@example.com",
                                                         "whatsapp_footer_en": "Regards, {Institute Name}", "whatsapp_footer_mr": "धन्यवाद, {Institute Name}"}))
    assert s["whatsapp_footer_mr"] == "धन्यवाद, {Institute Name}" and s["phone"] == "9000000000"
    assert ok(admin.patch("/communication/settings", json={"phone": "7888280807 / 8690328080"}))["phone"] == "7888280807 / 8690328080"  # free text, as in Settings
    for body, code in (({"whatsapp_footer_mr": "Thanks"}, "FOOTER_INVALID"), ({"whatsapp_footer_en": "धन्यवाद"}, "FOOTER_INVALID"),
                       ({"whatsapp_footer_en": "Hi {Student Name}"}, "FOOTER_INVALID"), ({"whatsapp_footer_en": "Hi {x"}, "FOOTER_INVALID"),
                       ({"email": "not-an-email"}, "INVALID_EMAIL")):
        assert err(admin.patch("/communication/settings", json=body), 400) == code, body
    assert admin.patch("/communication/settings", json={"whatsapp_footer_en": "x" * 301}).status_code == 422
    assert q("SELECT count(*) FROM audit_logs WHERE action = 'SETTINGS_UPDATED' AND entity_id = 'communication'")[0][0] == 2  # the two saves above
    assert ok(admin.get("/communication/settings"))["whatsapp_footer_en"] == "Regards, {Institute Name}"


def test_footer_is_added_in_the_message_language(admin, make_staff, student):
    ok(admin.patch("/communication/settings", json={"whatsapp_footer_en": "Regards, {Institute Name}", "whatsapp_footer_mr": "धन्यवाद, {Institute Name}"}))
    t = tpl(admin, "batch_reminder", body_en="{Batch Name}", body_mr="बॅच {Batch Name}")
    staff = make_staff(STAFF)
    assert ok(render(staff, t, student["student"]["code"]))["text"] == "DCA Morning A\n\nRegards, Updaate Computers"
    assert ok(render(staff, t, student["student"]["code"], language="mr"))["text"] == "बॅच DCA Morning A\n\nधन्यवाद, Updaate Computers"


# ----------------------------------------------------------------- notification bell


def _enq(api, name, due_days, course=None):
    body = {"student_name": name, "mobile": "9876500000", "next_follow_up_date": (today() + timedelta(days=due_days)).isoformat()}
    return ok(api.post("/enquiries", json=body), 201)["code"]


def test_bell_items_are_unique_and_keep_read_state(admin, make_staff):
    staff = make_staff(["students.view", "enquiries.edit"])
    other = make_staff(["students.view"])
    a, b = _enq(admin, "Due Today", 0), _enq(admin, "Late One", 0)
    _enq(admin, "Later", 3)
    q("UPDATE enquiries SET next_follow_up_date = next_follow_up_date - 2 WHERE enquiry_code = :c", c=b)
    bell = ok(staff.get("/communication/notifications"))
    assert bell["unread_count"] == 2 and bell["total"] == 2
    assert [(i["ref_code"], i["overdue"]) for i in bell["items"]] == [(b, True), (a, False)]
    assert bell["items"][0]["title"] == "Follow-up overdue: Late One" and "9876500000" not in str(bell)
    for _ in range(3):  # refresh: no duplicates
        assert ok(staff.get("/communication/notifications"))["total"] == 2
    assert q("SELECT count(*) FROM user_notifications WHERE user_id = (SELECT id FROM users WHERE username = :u)", u=staff_name(staff))[0][0] == 2
    ok(staff.post(f"/communication/notifications/{bell['items'][0]['id']}/read"))
    assert err(other.post(f"/communication/notifications/{bell['items'][1]['id']}/read"), 404) == "NOTIFICATION_NOT_FOUND"  # not theirs
    bell = ok(staff.get("/communication/notifications"))
    assert bell["unread_count"] == 1 and [i["read"] for i in bell["items"]] == [False, True]  # unread first
    assert ok(other.get("/communication/notifications"))["unread_count"] == 2  # read state is per user
    ok(staff.post("/communication/notifications/read-all"))
    assert ok(staff.get("/communication/notifications"))["unread_count"] == 0
    # a new follow-up date is a new item; the old one is resolved (kept, not deleted)
    q("UPDATE enquiries SET next_follow_up_date = CURRENT_DATE WHERE enquiry_code = :c", c=b)
    bell = ok(staff.get("/communication/notifications"))
    assert bell["total"] == 2 and bell["unread_count"] == 1
    q("UPDATE enquiries SET next_follow_up_date = CURRENT_DATE + 5 WHERE enquiry_code = :c", c=a)
    assert ok(staff.get("/communication/notifications"))["total"] == 1
    assert q("SELECT count(*) FROM user_notifications WHERE resolved_at IS NOT NULL AND user_id = (SELECT id FROM users WHERE username = :u)", u=staff_name(staff))[0][0] == 2
    sidebar = ok(staff.get("/meta/sidebar"))
    assert sidebar["enquiry_followups"] == 1


def staff_name(api) -> str:
    return ok(api.get("/auth/me"))["username"]


def test_bell_is_empty_without_enquiry_access(admin, make_staff):
    _enq(admin, "Due Today", 0)
    nobody = make_staff(["service_jobs.view"])
    assert ok(nobody.get("/communication/notifications")) == {"items": [], "unread_count": 0, "total": 0}
    assert ok(admin.get("/communication/notifications"))["unread_count"] == 1


def test_rupees_use_indian_grouping():
    assert [cm._rupees(v) for v in (0, 7.5, 1500, 125000, 10000000)] == ["₹0.00", "₹7.50", "₹1,500.00", "₹1,25,000.00", "₹1,00,00,000.00"]
    assert cm.wa_number("+91 98765-43210") == "9876543210" and cm.wa_number("09876543210") == "9876543210"
    assert cm.wa_number("5876543210") is None and cm.wa_number("98765abc10") is None and cm.wa_number(None) is None


# ----------------------------------------------------------------- migration, both runtime roles

OLD_ROWS = """
INSERT INTO courses (code, name, fee) VALUES ('ZZ', 'ZZ', 100);
INSERT INTO time_slots (course_id, name, start_time, end_time, days_of_week, capacity) SELECT id, 'S', '08:00', '09:00', 'Mon', 5 FROM courses;
INSERT INTO enquiries (enquiry_code, student_name, mobile, status) VALUES ('EQ-1', 'Old', '9000000001', 'Converted');
INSERT INTO students (student_code, enquiry_id, full_name, guardian_name, dob, mobile, address, course_id, time_slot_id, admission_date, agreed_fee, net_fee)
  SELECT 'UC-1', e.id, 'Old', 'G', '2000-01-01', e.mobile, 'A', c.id, t.id, '2026-01-01', 100, 100 FROM enquiries e, courses c, time_slots t;
INSERT INTO fee_reminder_events (student_id, channel, note) SELECT id, 'WhatsApp', 'old' FROM students;
INSERT INTO fee_reminder_events (student_id, channel, note) SELECT id, 'WhatsApp', 'old, same day' FROM students;
"""


@pytest.mark.parametrize("role", ["ims_api", "knowit_ims_api"])
def test_migration_is_additive_repeat_safe_for_both_roles(role, tmp_path):
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    psql = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    if not pg_bin or not psql.exists():
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "module 08 migration test")
    name = f"ims_m08_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        for r in ("ims_api", "knowit_ims_api"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,)).fetchone():
                c.execute(f"CREATE ROLE {r} NOLOGIN NOINHERIT")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "module 08 migration test")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}

    def run(*a):
        return subprocess.run([str(psql), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *map(str, a)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=180)

    def apply(*files):
        for f in files:
            r = run("-f", f)
            assert r.returncode == 0, f"{f.name}: {r.stderr[-800:]}"

    earlier = [SQL / n for n in ("2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql", "2026-12-16_admission_module_03.sql",
                                 "2026-12-17_academics_module_04.sql", "2026-12-22_student_lifecycle_module_06.sql")]
    m07, m08, back = (SQL / n for n in ("2026-12-23_finance_module_07.sql", "2026-12-24_communication_module_08.sql", "2026-12-24_communication_module_08_ROLLBACK.sql"))
    lockdown = SQL / "2026-11-23_lock_down_data_api.sql"
    security = lockdown if role == "ims_api" else SQL / "fresh-init" / "20_security.sql"
    rows = tmp_path / "rows.sql"
    rows.write_text(OLD_ROWS, encoding="utf-8")
    old = ("SELECT (to_jsonb(e) - 'dedupe_key')::text FROM fee_reminder_events e UNION ALL SELECT (to_jsonb(t) - 'category')::text FROM message_templates t "
           "UNION ALL SELECT (to_jsonb(s) - 'whatsapp_footer_en' - 'whatsapp_footer_mr' - 'updated_at')::text FROM institute_settings s ORDER BY 1")
    try:
        apply(SQL / "fresh-init" / "10_schema.sql", security, rows, *earlier)
        run("-c", "INSERT INTO message_templates (name, body_en) VALUES ('Old', 'Hello {Student Name}')")
        r = run("-f", m08)
        assert r.returncode != 0 and "IMS_M08_REFUSED" in r.stderr  # refused before Module 07, nothing half-applied
        apply(m07)
        with psycopg.connect(target) as c:
            before = c.execute(old).fetchall()
            assert len(before) >= 3
        apply(m08, m08)
        if role == "ims_api":
            apply(lockdown)  # a later re-run of the lock-down keeps the new rights (and doesn't refuse the new tables)
        eng = create_engine(target.replace("postgresql://", "postgresql+psycopg://", 1))
        try:
            assert without(drift(eng), LATER_PWRESET) == []  # the password reset (Module 09) is a separate migration
        finally:
            eng.dispose()
        with psycopg.connect(target) as c:
            assert c.execute(old).fetchall() == before  # nothing existing changed
            assert c.execute("SELECT category FROM message_templates").fetchall() == [("enquiry_follow_up",)]
            assert c.execute("SELECT count(dedupe_key), count(*) FROM fee_reminder_events").fetchone() == (0, 2)  # old history kept, no key
            c.execute(f"SET ROLE {role}")
            c.execute("INSERT INTO fee_reminder_events (student_id, channel, dedupe_key) SELECT id, 'WhatsApp', id || ':WhatsApp:2026-12-24' FROM students")
            c.execute("INSERT INTO whatsapp_open_events (category, context_type, context_code, recipient, number_last4, dedupe_key)"
                      " VALUES ('fee_reminder', 'student', 'UC-1', 'student', '0001', 'k1')")
            c.execute("INSERT INTO user_notifications (user_id, kind, ref_code, due_date) SELECT id, 'enquiry_follow_up', 'EQ-1', CURRENT_DATE FROM users LIMIT 1") \
                if c.execute("SELECT count(*) FROM users").fetchone()[0] else None
            c.execute("UPDATE user_notifications SET read_at = now()")
            c.execute("UPDATE message_templates SET category = 'fee_reminder'")
            c.execute("RESET ROLE")
            c.commit()
            for bad, why in (("INSERT INTO fee_reminder_events (student_id, channel, dedupe_key) SELECT id, 'WhatsApp', id || ':WhatsApp:2026-12-24' FROM students", psycopg.errors.UniqueViolation),
                             ("INSERT INTO whatsapp_open_events (category, context_type, context_code, recipient, number_last4, dedupe_key) VALUES ('fee_reminder', 'student', 'UC-1', 'student', '0001', 'k1')", psycopg.errors.UniqueViolation),
                             ("UPDATE message_templates SET category = 'sms'", psycopg.errors.CheckViolation),
                             ("UPDATE whatsapp_open_events SET number_last4 = '9999'", psycopg.errors.InsufficientPrivilege),
                             ("DELETE FROM whatsapp_open_events", psycopg.errors.InsufficientPrivilege),
                             ("DELETE FROM user_notifications", psycopg.errors.InsufficientPrivilege),
                             ("DELETE FROM fee_reminder_events", psycopg.errors.InsufficientPrivilege)):
                c.execute(f"SET ROLE {role}")
                with pytest.raises(why):
                    c.execute(bad)
                c.rollback()
            for public in ("whatsapp_open_events", "user_notifications"):
                assert c.execute("SELECT relrowsecurity FROM pg_class WHERE relname = %s", (public,)).fetchone() == (True,)
                assert c.execute("SELECT has_table_privilege('public', %s, 'SELECT')", (public,)).fetchone() == (False,)
        approve = ("-c", "SET ims.communication_m08_rollback_approval = 'LOCAL-TEST'")
        assert "IMS_M08_ROLLBACK_NOT_APPROVED" in run("-f", back).stderr
        r = run(*approve, "-f", back)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute("SELECT to_regclass('public.whatsapp_open_events'), to_regclass('public.user_notifications')").fetchone() == (None, None)
            assert c.execute("SELECT count(*) FROM fee_reminder_events").fetchone() == (3,)  # history kept by the rollback
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
