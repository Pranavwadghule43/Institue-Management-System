"""Module 08 - Communication: WhatsApp messages from templates, the "WhatsApp opened" log, the Admin's communication
settings and the notification bell.

IMS sends nothing here. It fills a template for one record (enquiry, student, receipt or service bill), builds the wa.me
link, and records only that staff opened WhatsApp - who, for what, which template and the last four digits of the number.
Passwords, Aadhaar, service logins and documents are never placeholders, so no template can carry them.
"""
import re
from datetime import date
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, joinedload

from ..common import In, OptStr, Str, apply_changes, audit, institute, now, today, user_names, user_ref
from ..db import get_db
from ..errors import AppError, bad, conflict, not_found
from ..ledger import fee_summary
from ..models import (Enquiry, FeeReceipt, FeeReminderEvent, InstituteSettings, MessageTemplate, ServiceBill, Student, StudentPayment,
                      UserNotification, WhatsAppOpenEvent)
from ..seats import fmt_time
from ..security import CurrentUser, get_current_user, require
from .enquiries import view_condition
from .message_templates import (CATEGORIES, INSTITUTE_FIELDS, Category, check_body, check_language, institute_values, render, values_for,
                                with_footer)

router = APIRouter(prefix="/communication", tags=["communication"])

Context = Literal["enquiry", "student", "receipt", "bill"]
Recipient = Literal["student", "parent", "customer", "other"]
# Who may write a message for which record (the same permission that opens that record's page).
CONTEXT_PERMISSION = {"enquiry": "students.view", "student": "students.view", "receipt": "receipts.view_print", "bill": "service_bill.create"}
# Module 06: these messages are only for Active students (Inactive, Dropout, Completed and the older Left are left out).
ACTIVE_ONLY = {"fee_reminder", "batch_reminder", "admission_confirmation"}
FOOTER_MAX = 300


def _forbidden() -> AppError:
    return AppError(403, "FORBIDDEN", "You do not have permission for this action.")


def _allow(user: CurrentUser, context: str, category: str) -> None:
    need = "reminders.view" if category == "fee_reminder" else CONTEXT_PERMISSION[context]
    if not user.can(need):
        raise _forbidden()


def _date(d: date | None) -> str | None:
    return d.strftime("%d/%m/%Y") if d else None


def _rupees(v) -> str | None:
    """Indian grouping, as on the receipts: 1500 -> ₹1,500.00, 125000 -> ₹1,25,000.00."""
    if v is None:
        return None
    whole, paise = f"{abs(float(v)):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    grouped = ",".join(([head] if head else []) + groups + [tail])
    return f"{'-' if float(v) < 0 else ''}₹{grouped}.{paise}"


def wa_number(raw: str | None) -> str | None:
    """10-digit Indian mobile (6-9...), with or without 91 / +91 / 0 in front -> the 10 digits; anything else -> None."""
    value = (raw or "").strip()
    if not value or not re.fullmatch(r"\+?[\d\s().-]+", value):
        return None
    d = re.sub(r"\D", "", value)
    d = d[2:] if len(d) == 12 and d.startswith("91") else d[1:] if len(d) == 11 and d.startswith("0") else d
    return d if re.fullmatch(r"[6-9]\d{9}", d) else None


def wa_links(number: str, text: str) -> dict:
    """The text is percent-encoded completely (spaces, new lines, &, #, ?, +, Marathi letters), so it can't change the link."""
    encoded = quote(text, safe="")
    return {"link": f"https://wa.me/91{number}?text={encoded}", "app_link": f"whatsapp://send?phone=91{number}&text={encoded}"}


# ----------------------------------------------------------------- the record behind a message


def _student(db: Session, code: str) -> Student:
    s = db.scalars(select(Student).options(joinedload(Student.course), joinedload(Student.time_slot))
                   .where(Student.student_code == code, Student.deleted_at.is_(None))).first()
    if s is None:
        raise not_found("student")
    return s


def _student_values(s: Student) -> dict[str, str | None]:
    slot = s.time_slot
    return {"Student Name": " ".join(x for x in (s.title, s.full_name) if x), "Parent Name": s.guardian_name, "Student ID": s.student_code,
            "Course Name": s.course.name if s.course else None, "Batch Name": slot.name if slot else None,
            "Batch Time": f"{fmt_time(slot.start_time)} – {fmt_time(slot.end_time)}, {slot.days_of_week}" if slot else None,
            "Admission Date": _date(s.admission_date)}


def _source(db: Session, context: str, code: str, category: str) -> dict:
    """{values, numbers: {recipient: raw number}, names, status} for one record."""
    if context == "enquiry":
        e = db.scalars(select(Enquiry).options(joinedload(Enquiry.course)).where(Enquiry.enquiry_code == code, Enquiry.deleted_at.is_(None))).first()
        if e is None:
            raise not_found("enquiry")
        return {"values": values_for(db, e), "numbers": {"student": e.mobile, "parent": e.parent_mobile}, "code": e.enquiry_code}
    if context == "student":
        s = _student(db, code)
        if category in ACTIVE_ONLY and s.status != "Active":
            raise conflict("STUDENT_NOT_ACTIVE", f"This message is only for Active students. This student is {s.status}.")
        v = institute_values(db) | _student_values(s)
        fs = fee_summary(db, s, today())
        nxt = fs["next_due"]
        v |= {"Balance": _rupees(float(fs["balance"])), "Amount": _rupees(float(nxt["amount"])) if nxt else None,
              "Due Date": _date(nxt["due_date"]) if nxt else None}
        if category == "admission_confirmation":
            v["Amount"] = _rupees(float(s.net_fee))
        if category == "fee_reminder" and nxt is None:
            raise conflict("NOTHING_DUE", "This student has no pending installment.")
        return {"values": v, "numbers": {"student": s.whatsapp_number or s.mobile, "parent": s.parent_mobile}, "code": s.student_code, "student": s}
    if context == "receipt":
        row = db.execute(select(FeeReceipt, StudentPayment).join(StudentPayment, StudentPayment.id == FeeReceipt.payment_id)
                         .where(FeeReceipt.receipt_code == code)).first()
        if row is None:
            raise not_found("receipt")
        r, p = row
        if p.status != "Valid":
            raise conflict("RECEIPT_REVERSED", "This receipt was cancelled; send the correction instead.")
        s = db.scalars(select(Student).options(joinedload(Student.course), joinedload(Student.time_slot)).where(Student.id == r.student_id)).first()
        snap = r.snapshot or {}
        nd = snap.get("next_payment_date")
        v = institute_values(db) | (_student_values(s) if s else {}) | {
            "Amount": _rupees(float(p.amount)), "Receipt Number": r.receipt_code, "Balance": _rupees(float(snap["balance"])) if snap.get("balance") else None,
            "Due Date": _date(date.fromisoformat(nd)) if nd and re.fullmatch(r"\d{4}-\d{2}-\d{2}", nd) else None}
        return {"values": v, "numbers": {"student": (s.whatsapp_number or s.mobile) if s else None, "parent": s.parent_mobile if s else None},
                "code": r.receipt_code}
    b = db.scalars(select(ServiceBill).options(joinedload(ServiceBill.customer)).where(ServiceBill.bill_code == code)).first()
    if b is None:
        raise not_found("bill")
    if b.status == "Cancelled":
        raise conflict("BILL_CANCELLED", "This bill was cancelled.")
    v = institute_values(db) | {"Customer Name": b.customer.full_name, "Bill Number": b.bill_code, "Amount": _rupees(float(b.grand_total)),
                                "Balance": _rupees(float(b.grand_total) if b.status == "Unpaid" else 0.0)}
    return {"values": v, "numbers": {"customer": b.customer.whatsapp_number or b.customer.mobile}, "code": b.bill_code}


def _number(src: dict, recipient: str, custom: str | None) -> str:
    if recipient == "other":
        n = wa_number(custom)
        if n is None:
            raise bad("INVALID_NUMBER", "Enter a valid 10-digit Indian WhatsApp number.", "number")
        return n
    if recipient not in src["numbers"]:
        raise bad("RECIPIENT_NOT_AVAILABLE", "Choose who receives this message.", "recipient")
    raw = src["numbers"][recipient]
    if not raw:
        raise bad("NO_NUMBER", f"No {recipient} number is recorded.", "recipient")
    n = wa_number(raw)
    if n is None:
        raise bad("INVALID_NUMBER", f"The recorded {recipient} number is not a valid WhatsApp number.", "recipient")
    return n


def _template(db: Session, user: CurrentUser, tid: int, context: str) -> MessageTemplate:
    t = db.get(MessageTemplate, tid)
    if t is None or (not t.is_active and not user.can("templates.manage")):
        raise not_found("template")
    if CATEGORIES[t.category]["context"] != context:
        raise bad("TEMPLATE_WRONG_CATEGORY", f"A {CATEGORIES[t.category]['label'].lower()} template can't be used here.", "template_id")
    return t


class RenderIn(In):
    template_id: int
    context: Context
    code: Str(40)
    language: Literal["en", "mr"] = "en"
    recipient: Recipient = "student"
    number: OptStr(20) = None  # only for recipient "other"


@router.post("/render")
def render_message(body: RenderIn, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """The template filled in for one record, with the default footer, and the wa.me link for the chosen recipient.
    Staff may still edit the text before opening WhatsApp."""
    t = _template(db, user, body.template_id, body.context)
    _allow(user, body.context, t.category)
    src = _source(db, body.context, body.code, t.category)
    text_body = t.body_mr if body.language == "mr" else t.body_en
    if not text_body:
        raise bad("LANGUAGE_NOT_AVAILABLE", "This template has no text in that language.", "language")
    number = _number(src, body.recipient, body.number)
    text, missing = render(text_body, src["values"])
    text = with_footer(db, text, body.language, src["values"])
    return {"text": text, "missing": missing, "category": t.category, "number_last4": number[-4:], "number": number, **wa_links(number, text)}


# ----------------------------------------------------------------- "WhatsApp opened"


class OpenedIn(In):
    context: Literal["student", "receipt", "bill"]  # enquiries keep POST /enquiries/{code}/messages (history entry)
    code: Str(40)
    category: Category
    template_id: int | None = None
    language: Literal["en", "mr"] | None = None
    recipient: Recipient = "student"
    number: OptStr(20) = None


@router.post("/opened", status_code=201)
def opened(body: OpenedIn, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Records that the user opened WhatsApp. A repeat within the same minute (double click, retry) is the same event; a fee
    reminder is counted once per student and day. IMS can't know whether the message was sent, so it never says so."""
    if CATEGORIES[body.category]["context"] != body.context:
        raise bad("TEMPLATE_WRONG_CATEGORY", "This kind of message can't be used here.", "category")
    _allow(user, body.context, body.category)
    if body.template_id is not None:
        t = _template(db, user, body.template_id, body.context)
        if t.category != body.category:
            raise bad("TEMPLATE_WRONG_CATEGORY", "The template is of another kind.", "template_id")
    src = _source(db, body.context, body.code, body.category)
    number = _number(src, body.recipient, body.number)
    stamp = now()
    minute = stamp.strftime("%Y%m%d%H%M")
    key = f"{user.id}:{body.context}:{src['code']}:{body.recipient}:{body.template_id or 0}:{number[-4:]}:{minute}"
    new_id = db.scalar(insert(WhatsAppOpenEvent).values(
        actor_id=user.id, category=body.category, template_id=body.template_id, language=body.language, context_type=body.context,
        context_code=src["code"], recipient=body.recipient, number_last4=number[-4:], dedupe_key=key)
        .on_conflict_do_nothing(index_elements=["dedupe_key"]).returning(WhatsAppOpenEvent.id))
    reminder = None
    if body.category == "fee_reminder":
        reminder = record_reminder(db, src["student"], user, "WhatsApp")
    if new_id is not None:
        note = (f"WhatsApp opened ({CATEGORIES[body.category]['label']}) for the {body.recipient}, number ending {number[-4:]}. "
                "IMS can't confirm that it was sent.")
        audit(db, user.id, "WHATSAPP_OPENED", body.context.capitalize(), src["code"], note,
              after={"category": body.category, "template_id": body.template_id, "language": body.language, "recipient": body.recipient})
    db.commit()
    return {"status": "opened", "duplicate": new_id is None, "reminder": reminder}


def record_reminder(db: Session, s: Student, user: CurrentUser, channel: str, note: str | None = None) -> dict:
    """One fee reminder per student, channel and institute day: a refresh or a second click returns the first one."""
    key = f"{s.id}:{channel}:{today().isoformat()}"
    new_id = db.scalar(insert(FeeReminderEvent).values(student_id=s.id, opened_by=user.id, channel=channel, note=note, dedupe_key=key)
                       .on_conflict_do_nothing(index_elements=["dedupe_key"]).returning(FeeReminderEvent.id))
    e = db.scalars(select(FeeReminderEvent).where(FeeReminderEvent.dedupe_key == key)).one()
    return {"student_code": s.student_code, "opened_at": e.opened_at, "channel": e.channel, "duplicate": new_id is None}


@router.get("/history")
def history(context: Literal["student", "receipt", "bill"], code: str, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """Messages opened for one record, newest first (last four digits only)."""
    if not user.can(CONTEXT_PERMISSION[context]):
        raise _forbidden()
    rows = db.scalars(select(WhatsAppOpenEvent).where(WhatsAppOpenEvent.context_type == context, WhatsAppOpenEvent.context_code == code)
                      .order_by(WhatsAppOpenEvent.opened_at.desc(), WhatsAppOpenEvent.id.desc()).limit(100)).all()
    names = user_names(db, [r.actor_id for r in rows])
    templates = dict(db.execute(select(MessageTemplate.id, MessageTemplate.name).where(MessageTemplate.id.in_({r.template_id for r in rows if r.template_id})))
                     .all()) if rows else {}
    return {"items": [{"opened_at": r.opened_at, "category": r.category, "category_label": CATEGORIES[r.category]["label"],
                       "template": templates.get(r.template_id), "language": r.language, "recipient": r.recipient,
                       "number_last4": r.number_last4, "by": user_ref(names, r.actor_id)} for r in rows]}


# ----------------------------------------------------------------- settings (Admin)


def _check_footer(v: str | None, language: str) -> str | None:
    if v is None:
        return v
    try:
        bad_token = [x for x in re.findall(r"\{([^{}]*)\}", v) if x not in INSTITUTE_FIELDS]
        if bad_token:
            raise ValueError("The footer may only use {Institute Name} and {Institute Mobile Number}")
        check_body(v, "enquiry_follow_up")
        check_language(v, language, need_letters=False)  # a footer may be just "- {Institute Name}"
    except ValueError as x:
        raise bad("FOOTER_INVALID", str(x), f"whatsapp_footer_{language}")
    return v


class CommunicationSettingsIn(In):
    name: Str(180) | None = None
    phone: OptStr(30) = None
    email: OptStr(255) = None
    whatsapp_footer_en: OptStr(FOOTER_MAX) = None
    whatsapp_footer_mr: OptStr(FOOTER_MAX) = None


def settings_out(s: InstituteSettings) -> dict:
    return {"name": s.name, "phone": s.phone, "email": s.email, "whatsapp_footer_en": s.whatsapp_footer_en,
            "whatsapp_footer_mr": s.whatsapp_footer_mr, "footer_max": FOOTER_MAX, "footer_placeholders": list(INSTITUTE_FIELDS)}


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), _: CurrentUser = Depends(require("templates.manage"))):
    return settings_out(institute(db))


@router.patch("/settings")
def patch_settings(body: CommunicationSettingsIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("settings.manage"))):
    """Institute name, contact details and the default WhatsApp footer (English / Marathi). Admin only."""
    data = body.model_dump(exclude_unset=True)
    s = db.get(InstituteSettings, 1)
    if s is None:
        s = InstituteSettings(id=1, fee_receipt_prefix="RCP", service_bill_prefix="SB")
        db.add(s)
        db.flush()
    # the phone stays free text as in Settings (e.g. "7888280807 / 8690328080"); a changed email must look like one
    if data.get("email") and data["email"] != s.email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", data["email"]):
        raise bad("INVALID_EMAIL", "Enter a valid email address.", "email")
    _check_footer(data.get("whatsapp_footer_en"), "en")
    _check_footer(data.get("whatsapp_footer_mr"), "mr")
    before, after = apply_changes(s, data)
    if after:
        audit(db, user.id, "SETTINGS_UPDATED", "Settings", "communication", "Communication settings updated", before, after)
    db.commit()
    return settings_out(s)


# ----------------------------------------------------------------- notification bell


def sync_notifications(db: Session, user: CurrentUser) -> None:
    """Brings the user's bell up to date: one item per open enquiry whose follow-up is due today or overdue. The unique key
    (user, kind, enquiry, due date) means a refresh never adds an item twice; a new follow-up date is a new item. Items that
    are no longer due (done, closed, converted, deleted, date moved) are marked resolved, never deleted."""
    due: dict[str, date] = {}
    if user.can("students.view"):
        due = dict(db.execute(select(Enquiry.enquiry_code, Enquiry.next_follow_up_date)
                              .where(Enquiry.deleted_at.is_(None), view_condition("follow_up_pending"))
                              .order_by(Enquiry.next_follow_up_date, Enquiry.id).limit(500)).all())
    if due:
        db.execute(insert(UserNotification).values([{"user_id": user.id, "kind": "enquiry_follow_up", "ref_code": c, "due_date": d} for c, d in due.items()])
                   .on_conflict_do_nothing(constraint="user_notifications_dedupe_key"))
    open_rows = db.execute(select(UserNotification.id, UserNotification.ref_code, UserNotification.due_date)
                           .where(UserNotification.user_id == user.id, UserNotification.resolved_at.is_(None))).all()
    gone = [i for i, c, d in open_rows if due.get(c) != d]
    if gone:
        db.execute(update(UserNotification).where(UserNotification.id.in_(gone)).values(resolved_at=now()))
    db.commit()


@router.get("/notifications")
def notifications(limit: int = 30, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    """The bell: open follow-up items with read / unread state, newest due first among overdue, and the unread count."""
    sync_notifications(db, user)
    limit = max(1, min(limit, 100))
    base = select(UserNotification).where(UserNotification.user_id == user.id, UserNotification.resolved_at.is_(None))
    rows = db.scalars(base.order_by(UserNotification.read_at.is_not(None), UserNotification.due_date, UserNotification.id).limit(limit)).all()
    unread = db.scalar(select(func.count()).select_from(base.where(UserNotification.read_at.is_(None)).subquery()))
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    names = dict(db.execute(select(Enquiry.enquiry_code, Enquiry.student_name).where(Enquiry.enquiry_code.in_([r.ref_code for r in rows])))
                 .all()) if rows else {}
    t = today()
    items = []
    for r in rows:
        overdue = r.due_date < t
        items.append({"id": r.id, "kind": r.kind, "ref_code": r.ref_code, "due_date": r.due_date, "overdue": overdue, "read": r.read_at is not None,
                      "title": f"Follow-up {'overdue' if overdue else 'due today'}: {names.get(r.ref_code) or r.ref_code}",
                      "link": f"/enquiries/{r.ref_code}"})
    return {"items": items, "unread_count": unread, "total": total}


@router.post("/notifications/{nid}/read")
def mark_read(nid: int, db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    n = db.scalars(select(UserNotification).where(UserNotification.id == nid, UserNotification.user_id == user.id)).first()
    if n is None:  # another user's item looks the same as a missing one
        raise not_found("notification")
    if n.read_at is None:
        n.read_at = now()
    db.commit()
    return {"id": n.id, "read": True}


@router.post("/notifications/read-all")
def mark_all_read(db: Session = Depends(get_db), user: CurrentUser = Depends(get_current_user)):
    res = db.execute(update(UserNotification).where(UserNotification.user_id == user.id, UserNotification.resolved_at.is_(None),
                                                    UserNotification.read_at.is_(None)).values(read_at=now()))
    db.commit()
    return {"marked": res.rowcount}
