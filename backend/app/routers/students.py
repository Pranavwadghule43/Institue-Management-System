"""Admission (enquiry -> student), student list/profile, edit, status, archive, change time slot.
25 Nov 2026: Aadhaar removed (no longer collected, shown, searched or revealed).
Module 03 (Dec 2026): guardian name and email are no longer asked for; title, parent number and qualification come from the
enquiry; the course can be changed at admission (the enquiry keeps the course asked for); optional photo.
Module 06 (Dec 2026): lifecycle Active / Inactive / Completed / Dropout. Its history is the append-only audit log
(STUDENT_STATUS_CHANGED: old and new status, reason, person, time), so changes made before Module 06 are in it too."""
import re
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Header, UploadFile
from fastapi.responses import Response
from pydantic import Field, model_validator
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session, joinedload

from .. import student_photo
from ..common import (
    GENDER_BY_TITLE, STUDENT_STATUSES, ZERO, In, Mobile, Money, OptEmail, OptMobile, OptQualification, OptStr, OptText, Paging, PayMode, PersonName, Reason, Str, StudentStatus, Title,
    add_months_clamped, apply_changes, audit, like, local_date, money, next_code, now, paginate,
    paging, today, user_names, user_ref,
)
from ..db import get_db
from ..errors import AppError, bad, conflict, not_found
from ..ledger import INSTALLMENT_NO_OFFSET, fee_cols, fee_summary, pct, reallocate, summarize_installments
from ..models import (
    Course, CourseSubtype, Enquiry, EnquiryActivity, FeeReceipt, FeeReminderEvent, AuditLog, Student, StudentInstallment, StudentPayment,
    StudentPaymentAllocation,
    StudentTimeSlotHistory, TimeSlot,
)
from ..ratelimit import limited
from ..seats import Seats, take_seat
from ..security import CurrentUser, require, require_admin
from .academics import fmt_time, get_course, slot_status
from .fees import payment_out, receipt_out, record_payment

router = APIRouter(tags=["students"])


# ----------------------------------------------------------------- installment schedules

# 17 Dec 2026 (client): 10, was 8. Counts the installments still to be paid; the initial payment is not one of them.
MAX_INSTALLMENTS = 10


def build_schedule(net: Decimal, paid_now: Decimal, count: int, first_due: date | None, admission: date) -> list[tuple[int, date, Decimal]]:
    """Row 0 is the admission payment. The other rows follow the frontend split in rupees and paise."""
    rest = net - paid_now
    rows = [(0, admission, paid_now)]
    if not count:
        return rows
    share = rest / count
    for unit in (Decimal(50), Decimal(1), Decimal("0.01")):
        per = (share / unit).to_integral_value(ROUND_FLOOR) * unit
        if per > 0:
            break
    for k in range(1, count + 1):
        rows.append((k, add_months_clamped(first_due, k - 1), rest - per * (count - 1) if k == count else per))
    return rows


class InstallmentIn(In):
    due_date: date
    amount: Money


def check_plan(rows: list[InstallmentIn], total: Decimal, earliest: date, field: str = "installments") -> None:
    """16 Nov (client): installment dates and amounts are set by hand. Rules: 1 to MAX_INSTALLMENTS rows, each amount above zero,
    dates in order and not before the admission date, and together exactly the amount still to be paid."""
    if not 1 <= len(rows) <= MAX_INSTALLMENTS:
        raise bad("INSTALLMENTS_REQUIRED", f"Choose 1 to {MAX_INSTALLMENTS} installments for the outstanding balance.", field)
    if any(r.amount <= 0 for r in rows):
        raise bad("INSTALLMENT_AMOUNT_INVALID", "Every installment needs an amount above zero.", field)
    if any(r.due_date < earliest for r in rows):
        raise bad("INSTALLMENT_DATE_INVALID", f"Installment dates can't be before {earliest.strftime('%d %b %Y')}.", field)
    if any(b.due_date < a.due_date for a, b in zip(rows, rows[1:])):
        raise bad("INSTALLMENT_DATES_ORDER", "Put the installments in date order.", field)
    got = sum((r.amount for r in rows), ZERO)
    if got != total:
        raise bad("INSTALLMENTS_TOTAL_MISMATCH", f"Installments add up to {money(got)} but {money(total)} is still to be paid.", field)


# ----------------------------------------------------------------- admission


FullName = Annotated[PersonName(160), Field(min_length=3)]  # Module 01 name rule; at least 3 characters as before


class AdmissionIn(In):
    """title, parent_mobile and education_qualification are taken from the enquiry when they are not sent (null clears them)."""
    full_name: FullName
    title: Title | None = None
    guardian_name: OptStr(160) = None  # no longer on the form; accepted from older clients
    dob: date
    gender: Literal["Male", "Female"]  # 'Other' waits for decision R2 (ADM-08)
    mobile: Mobile
    parent_mobile: OptMobile = None
    whatsapp_number: OptMobile = None  # omitted -> same as mobile
    email: OptEmail = None  # no longer on the form; accepted from older clients
    address: Str(2000)
    education_qualification: OptQualification = None
    remark: OptText = None
    course_id: int
    course_subtype_id: int | None = None  # older clients: one sub-type
    course_subtype_ids: list[int] | None = Field(None, max_length=20)  # 16 Nov: any number of sub-types (checkboxes)
    time_slot_id: int
    discount: Money = ZERO
    paid_now: Money = ZERO
    payment_mode: PayMode | None = None
    payment_reference: OptStr(150) = None
    installment_count: int = Field(0, ge=0, le=MAX_INSTALLMENTS)
    first_due_date: date | None = None
    installments: list[InstallmentIn] | None = Field(None, max_length=MAX_INSTALLMENTS)  # hand-set plan; replaces count + first date
    # QA-08 (approved 26 Nov 2026): the Admin confirms a second admission with the same mobile in the same course
    duplicate_override_reason: Reason | None = None

    @model_validator(mode="after")
    def _rules(self):
        if self.dob >= today():
            raise ValueError("Date of birth must be in the past")
        if self.paid_now > 0 and not self.payment_mode:
            raise ValueError("Payment mode is required when an amount is paid now")
        return self


def wanted_subtypes(ids: list[int] | None, single: int | None) -> list[int]:
    """The list wins; otherwise the single sub-type older screens send. Duplicates dropped, order kept."""
    return list(dict.fromkeys(ids if ids is not None else ([single] if single else [])))


def check_subtypes(db: Session, course_id: int | None, ids: list[int], *, existing_ids: frozenset[int] = frozenset()) -> list[CourseSubtype]:
    if not ids:
        return []
    if not course_id:
        raise bad("SUBTYPE_WITHOUT_COURSE", "Choose a course before a sub-type.", "course_subtype_id")
    if not get_course(db, course_id).is_active:
        raise bad("COURSE_INACTIVE", "Choose an active course.", "course_id")
    offered = {s.id: s for s in db.scalars(
        select(CourseSubtype).where(CourseSubtype.course_id == course_id, CourseSubtype.id.in_(ids)).with_for_update(read=True)
    )}
    if any(i not in offered or (not offered[i].is_active and i not in existing_ids) for i in ids):
        raise bad("SUBTYPE_MISMATCH", "Choose an active sub-type of the selected course.", "course_subtype_id")
    return [offered[i] for i in ids]


def subtypes_out(items: list[CourseSubtype]) -> list[dict]:
    return [{"id": st.id, "name": st.name} for st in items]


def _check_slot_subtype(slot: TimeSlot, subtype_ids: list[int], field: str) -> None:
    if slot.course_subtype_id is not None and slot.course_subtype_id not in subtype_ids:
        raise bad("TIME_SLOT_SUBTYPE_MISMATCH", "Choose a batch and sub-types that match each other.", field)


def valid_slot(db: Session, slot_id: int, course_id: int, subtype_ids: list[int]) -> TimeSlot:
    # Shared locks allow concurrent enrolments and serialize assignment changes to the slot.
    slot = db.get(TimeSlot, slot_id, with_for_update={"read": True}, populate_existing=True)
    if slot is None or slot.course_id != course_id or not slot.is_active or slot_status(slot, today()) == "Completed":
        raise bad("INVALID_TIME_SLOT", "Choose a valid time slot for the course.", "time_slot_id")
    _check_slot_subtype(slot, subtype_ids, "time_slot_id")
    return slot


def admission_fee(course: Course, chosen: list[CourseSubtype]) -> Decimal:
    priced = {st.id: st.fee for st in chosen if st.fee is not None}
    return sum(priced.values(), ZERO) if priced else course.fee


PAUSED = ("Inactive", "Dropout")  # Module 06: no new admission or batch without the Admin


def duplicate_admissions(db: Session, mobile: str, course_id: int, dob: date) -> list[dict]:
    """QA-08: existing admissions with the same (normalized) mobile in the same course; Module 06: also an Inactive or Dropout
    student of any course with the same mobile and date of birth (the same person, not a sibling). A transaction-scoped advisory lock on
    (mobile, course) makes two admissions from different enquiries see each other, so concurrent requests behave like
    one-after-the-other: the second one gets the warning. No uniqueness constraint: siblings may share a parent's number."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"ims-admission:{mobile}:{course_id}", 0))))
    rows = db.execute(select(Student.student_code, Student.full_name, Student.admission_date, Student.status)
                      .where(Student.mobile == mobile, Student.deleted_at.is_(None),
                             or_(Student.course_id == course_id, and_(Student.dob == dob, Student.status.in_(PAUSED))))
                      .order_by(Student.admission_date, Student.id)).all()
    return [{"code": c, "name": n, "admission_date": d.isoformat(), "status": st} for c, n, d, st in rows]


def admit(db: Session, enquiry_code: str, body: AdmissionIn, user: CurrentUser, idempotency_key: str | None = None,
          photo: student_photo.Photo | None = None) -> dict:
    # Module 01: a soft-deleted enquiry can't be admitted (the row lock re-checks deleted_at against a concurrent delete).
    e = db.scalars(select(Enquiry).where(Enquiry.enquiry_code == enquiry_code, Enquiry.deleted_at.is_(None)).with_for_update()).first()
    if e is None:
        raise not_found("enquiry")
    if idempotency_key:  # QA-07: a retried admission (same key) returns the original instead of "already converted"
        prior = db.scalars(select(StudentPayment).where(StudentPayment.idempotency_key == idempotency_key)).first()
        if prior is not None:
            s = db.get(Student, prior.student_id)
            if s is None or s.enquiry_id != e.id:
                raise conflict("IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was already used for another request.")
            receipt = db.scalars(select(FeeReceipt).where(FeeReceipt.payment_id == prior.id)).first()
            return {"student": student_out(s), "fees": fee_summary(db, s, today()), "capacity_warning": False,
                    "payment": payment_out(prior, receipt.receipt_code if receipt else None, s, user_names(db, [prior.collected_by])),
                    "receipt": receipt_out(receipt, prior, s) if receipt else None, "replayed": True}
    if e.status == "Converted" or db.scalar(select(Student.id).where(Student.enquiry_id == e.id)):
        raise conflict("ENQUIRY_ALREADY_CONVERTED", "This enquiry is already converted to a student.")
    if e.status == "Not Interested":  # Module 02: a closed enquiry is reopened by the Admin before it can be admitted
        raise conflict("ENQUIRY_CLOSED", "This enquiry is closed as Not Interested. Ask the Admin to reopen it first.")
    if body.title and GENDER_BY_TITLE[body.title] != body.gender:
        raise bad("GENDER_TITLE_MISMATCH", f"{body.title} means {GENDER_BY_TITLE[body.title]}.", "gender")
    # Module 03 (client, ADM-04): any active course may be chosen here. The enquiry keeps the course asked for.
    course = get_course(db, body.course_id)
    if not course.is_active:
        raise bad("COURSE_INACTIVE", "Choose an active course.", "course_id")
    chosen = check_subtypes(db, course.id, wanted_subtypes(body.course_subtype_ids, body.course_subtype_id))
    slot = valid_slot(db, body.time_slot_id, course.id, [st.id for st in chosen])
    fee = admission_fee(course, chosen)
    if fee > Decimal("9999999999.99"):
        raise bad("ADMISSION_FEE_TOO_HIGH", "The combined subtype fees exceed the maximum admission fee.", "course_subtype_ids")
    if body.discount > fee:
        raise bad("DISCOUNT_EXCEEDS_FEE", "Discount can't exceed the admission fee.", "discount")
    net = fee - body.discount
    if body.paid_now > net:
        raise bad("PAID_EXCEEDS_NET_FEE", f"Can't exceed net fee of {money(net)}.", "paid_now")
    rest = net - body.paid_now
    t = today()
    if body.installments is not None:  # hand-set dates and amounts
        if rest == 0 and body.installments:
            raise bad("INSTALLMENTS_NOT_NEEDED", "No installments are needed when the full fee is paid now.", "installments")
        if rest > 0:
            check_plan(body.installments, rest, t)
    elif rest > 0 and not 1 <= body.installment_count <= MAX_INSTALLMENTS:
        raise bad("INSTALLMENTS_REQUIRED", f"Choose 1 to {MAX_INSTALLMENTS} installments for the outstanding balance.", "installment_count")
    if rest == 0 and body.installment_count:
        raise bad("INSTALLMENTS_NOT_NEEDED", "No installments are needed when the full fee is paid now.", "installment_count")
    if body.installments is not None:
        plan = [(0, t, body.paid_now)] + [(k, r.due_date, r.amount) for k, r in enumerate(body.installments, 1)]
    else:
        count = body.installment_count
        first_due = body.first_due_date
        if rest > 0:
            if first_due is None:
                raise bad("FIRST_DUE_DATE_REQUIRED", "Choose a valid first due date.", "first_due_date")
            if first_due < t:
                raise bad("INSTALLMENT_DATE_INVALID", f"Installment dates can't be before {t.strftime('%d %b %Y')}.", "first_due_date")
            if rest < count * Decimal("0.01"):
                raise bad("INSTALLMENT_AMOUNT_INVALID", "Choose fewer installments so each can have at least ₹0.01.", "installment_count")
        try:
            plan = build_schedule(net, body.paid_now, count, first_due, t)
        except ValueError as exc:
            raise bad("INSTALLMENT_DATE_INVALID", "Choose a first due date that fits the entire plan.", "first_due_date") from exc
    if body.paid_now > 0 and body.payment_mode == "Bank" and not body.payment_reference:
        raise bad("REFERENCE_REQUIRED", "Transaction / UTR reference is required for bank transfers.", "payment_reference")
    # QA-08: checked last, so the warning only appears for an admission that is otherwise valid
    duplicates = duplicate_admissions(db, body.mobile, body.course_id, body.dob)
    if duplicates and not body.duplicate_override_reason:
        paused = next((d for d in duplicates if d["status"] in PAUSED), None)
        raise AppError(409, "DUPLICATE_ADMISSION_WARNING",
                       f"{paused['code']} with this mobile number is {paused['status']}. The Admin can restore that student, or confirm a new "
                       "admission with a reason." if paused else
                       f"{len(duplicates)} student(s) with this mobile number are already admitted to this course. Siblings may share a "
                       "number: the Admin can confirm this admission with a reason.", details={"matches": duplicates})
    if duplicates and not user.is_admin:
        raise AppError(403, "DUPLICATE_OVERRIDE_ADMIN_ONLY", "Only the Admin can confirm an admission that matches an existing one.")

    take_seat(db, slot)  # Module 04: a full batch is refused; the seats of its hours stay locked until this admission is saved

    sent = body.model_fields_set  # not sent by an older client: keep what the enquiry already holds
    title = body.title if "title" in sent else e.title if GENDER_BY_TITLE.get(e.title) == body.gender else None
    parent_mobile = body.parent_mobile if "parent_mobile" in sent else e.parent_mobile
    qualification = body.education_qualification if "education_qualification" in sent else e.education_qualification
    s = Student(
        title=title, parent_mobile=parent_mobile, student_code=next_code(db, "STUDENT"), enquiry_id=e.id, full_name=body.full_name, guardian_name=body.guardian_name, dob=body.dob,
        gender=body.gender, mobile=body.mobile, whatsapp_number=body.whatsapp_number or body.mobile, email=body.email, address=body.address,
        education_qualification=qualification, remark=body.remark, reference=e.reference, course=course,
        course_subtype_id=chosen[0].id if chosen else None, time_slot=slot, admission_date=t, status="Active", agreed_fee=fee,
        discount=body.discount, net_fee=net, created_by=user.id)  # an enquiry's old Aadhaar is never copied (25 Nov)
    s.subtypes = chosen
    db.add(s)
    db.flush()
    installments = [StudentInstallment(student_id=s.id, installment_no=no + INSTALLMENT_NO_OFFSET,
                                       due_date=due, amount=amount, paid_amount=ZERO) for no, due, amount in plan]
    db.add_all(installments)
    old = e.status
    e.status, e.handling_staff_id = "Converted", user.id
    asked = e.course.name if e.course_id else None
    changed = e.course_id is not None and e.course_id != course.id
    note = (f"Course changed at admission: {asked} (enquiry) to {course.name} (admitted)" if changed
            else f"Admitted to {course.name}" + ("" if asked else " (the enquiry had no course)"))
    db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=old, new_status="Converted", note=f"Student {s.student_code} created. {note}"))
    audit(db, user.id, "ENQUIRY_CONVERTED", "Enquiry", e.enquiry_code, f"{e.enquiry_code} converted to {s.student_code}",
          {"course_asked": asked}, {"course_admitted": course.name, "student": s.student_code})
    if changed:
        audit(db, user.id, "ADMISSION_COURSE_CHANGED", "Student", s.student_code, f"Course changed at admission from {asked} to {course.name}",
              {"course": asked}, {"course": course.name, "enquiry": e.enquiry_code})
    if duplicates:
        audit(db, user.id, "ADMISSION_DUPLICATE_OVERRIDE", "Student", s.student_code,
              f"Admin confirmed {s.student_code} despite {len(duplicates)} admission(s) with the same mobile in {course.code}",
              after={"matches": [m["code"] for m in duplicates], "enquiry": e.enquiry_code}, reason=body.duplicate_override_reason)
    audit(db, user.id, "STUDENT_CREATED", "Student", s.student_code, f"Admission confirmed - {s.full_name} ({course.code})",
          after={"net_fee": money(net), "paid_now": money(body.paid_now), "installments": len(plan) - 1})
    payment = receipt = None
    if body.paid_now > 0:
        payment, receipt, fees = record_payment(db, s, body.paid_now, body.payment_mode, body.payment_reference, "Admission payment", user,
                                                idempotency_key, new_installments=installments)
    else:
        fees = summarize_installments(s, t, installments)
    with student_photo.saved(db, photo, user.id) as file_id:  # last step: a failed admission leaves no file behind
        if file_id:
            s.photo_file_id = file_id
            audit(db, user.id, "STUDENT_PHOTO_ADDED", "Student", s.student_code, f"Photo added for {s.full_name}")
        db.commit()
    return {"student": student_out(s), "fees": fees, "capacity_warning": False,  # always false since Module 04, kept for older clients
            "payment": payment_out(payment, receipt.receipt_code, s, {user.id: user.full_name}) if payment else None,
            "receipt": receipt_out(receipt, payment, s) if receipt else None, "replayed": False}


class StudentCreateIn(AdmissionIn):
    enquiry_code: Str(40)


@router.post("/students", status_code=201)
def create_student(body: StudentCreateIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
                   db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.create"))):
    """Admission always starts from an enquiry (students.enquiry_id is NOT NULL UNIQUE)."""
    return admit(db, body.enquiry_code, AdmissionIn(**body.model_dump(exclude={"enquiry_code"}, exclude_unset=True)), user, idempotency_key)


# ----------------------------------------------------------------- read


def student_out(s: Student) -> dict:
    slot = s.time_slot
    return {
        "code": s.student_code, "title": s.title, "full_name": s.full_name, "guardian_name": s.guardian_name, "dob": s.dob, "gender": s.gender,
        "photo_version": s.photo_file_id,  # null = no photo; changes when the photo is replaced (GET /students/{code}/photo)
        "mobile": s.mobile, "parent_mobile": s.parent_mobile, "whatsapp_number": s.whatsapp_number, "email": s.email, "address": s.address,
        "education_qualification": s.education_qualification,
        "reference": s.reference, "remark": s.remark, "status": s.status, "admission_date": s.admission_date,
        "course": {"id": s.course.id, "code": s.course.code, "name": s.course.name,
                   "duration_months": int(s.course.duration) if (s.course.duration or "").isdigit() else None},
        "course_subtype": subtypes_out(s.subtypes[:1])[0] if s.subtypes else None,  # first one, for older screens
        "course_subtypes": subtypes_out(s.subtypes),
        "time_slot": {"id": slot.id, "name": slot.name, "timing": f"{fmt_time(slot.start_time)} – {fmt_time(slot.end_time)}",
                      "days": slot.days_of_week, "faculty": slot.faculty_name},
        "batch_removed_at": s.batch_removed_at,  # set: no longer in a batch, time_slot is the last one
        "agreed_fee": money(s.agreed_fee), "discount": money(s.discount), "net_fee": money(s.net_fee),
        "archived": s.deleted_at is not None, "created_at": s.created_at, "updated_at": s.updated_at,
    }


def sees_fees(user: CurrentUser) -> bool:
    return user.can("fees.view") or user.can("fees.collect")


def student_view(s: Student, user: CurrentUser) -> dict:
    """student_out() without the fee amounts for people who may not see fees."""
    return student_out(s) if sees_fees(user) else student_out(s) | {"agreed_fee": None, "discount": None, "net_fee": None}


def get_student(db: Session, code: str, lock: bool = False, archived_ok: bool = False, *, detail: bool = False) -> Student:
    stmt = select(Student).where(Student.student_code == code)
    if detail:
        stmt = stmt.options(joinedload(Student.course), joinedload(Student.time_slot), joinedload(Student.subtypes))
    s = db.scalars(stmt.with_for_update(of=Student) if lock else stmt).unique().first()
    if s is None or (s.deleted_at is not None and not archived_ok):
        raise not_found("student")
    return s


def search_filter(q: str):
    """Name, guardian, mobile, parent number, Student ID. (Aadhaar search removed 25 Nov 2026.)"""
    conds = [Student.full_name.ilike(like(q)), Student.guardian_name.ilike(like(q)), Student.student_code.ilike(like(q))]
    digits = re.sub(r"\D", "", q)
    if digits:
        conds += [Student.mobile.like(like(digits)), Student.parent_mobile.like(like(digits))]
    return or_(*conds)


@router.get("/students")
def list_students(q: str | None = None, course_id: int | None = None, time_slot_id: int | None = None,
                  status: StudentStatus | None = None, state: Literal["active", "inactive"] | None = None,
                  admitted_from: date | None = None, admitted_to: date | None = None,
                  fee_status: Literal["Fully Paid", "Overdue", "Due Today", "Due Tomorrow", "On Track", "Pending"] | None = None,
                  sort: Literal["newest", "oldest", "name", "code"] = "newest",
                  include_archived: bool = False, p: Paging = Depends(paging), db: Session = Depends(get_db),
                  user: CurrentUser = Depends(require("students.view"))):
    """state: active = status Active, inactive = every other status. Fee figures only for people who may see fees."""
    fees = sees_fees(user)
    if fee_status and not fees:
        raise AppError(403, "FORBIDDEN", "You do not have permission to filter by fees.")
    if admitted_from and admitted_to and admitted_to < admitted_from:
        raise bad("INVALID_RANGE", "The end date can't be before the start date.", "admitted_to")
    t = today()
    f = fee_cols(t)
    stmt = f.join(select(Student, f.paid, f.balance, f.next_due, f.next_remaining, f.state)).options(
        joinedload(Student.course), joinedload(Student.time_slot))
    if not include_archived:
        stmt = stmt.where(Student.deleted_at.is_(None))
    if q:
        stmt = stmt.where(search_filter(q))
    if course_id:
        stmt = stmt.where(Student.course_id == course_id)
    if time_slot_id:
        stmt = stmt.where(Student.time_slot_id == time_slot_id, Student.batch_removed_at.is_(None))
    if status:
        stmt = stmt.where(Student.status == status)
    if state:
        stmt = stmt.where(Student.status == "Active" if state == "active" else Student.status != "Active")
    if admitted_from:
        stmt = stmt.where(Student.admission_date >= admitted_from)
    if admitted_to:
        stmt = stmt.where(Student.admission_date <= admitted_to)
    if fee_status:
        stmt = stmt.where(f.state != "Fully Paid" if fee_status == "Pending" else f.state == fee_status)
    # the id last: rows with equal values keep one order, so no student is skipped or repeated between pages
    stmt = stmt.order_by(*{"newest": (Student.created_at.desc(), Student.id.desc()), "oldest": (Student.created_at, Student.id),
                           "name": (func.lower(Student.full_name), Student.id), "code": (Student.student_code, Student.id)}[sort])
    total, *each = db.execute(select(func.count(), *(func.count().filter(Student.status == x) for x in STUDENT_STATUSES))
                              .where(Student.deleted_at.is_(None))).one()
    counts = {"total": total, "active": each[0], "by_status": dict(zip(STUDENT_STATUSES, each))}
    return paginate(db, stmt, p, lambda r: {
        "code": r[0].student_code, "full_name": r[0].full_name, "guardian_name": r[0].guardian_name, "mobile": r[0].mobile,
        "whatsapp_number": r[0].whatsapp_number or r[0].mobile,
        "course": {"id": r[0].course.id, "code": r[0].course.code, "name": r[0].course.name},
        "time_slot": {"id": r[0].time_slot.id, "name": r[0].time_slot.name}, "batch_removed_at": r[0].batch_removed_at, "admission_date": r[0].admission_date, "status": r[0].status,
        "archived": r[0].deleted_at is not None} | ({
            "net_fee": money(r[0].net_fee), "paid": money(r[1]), "balance": money(r[2]), "paid_pct": pct(r[1], r[0].net_fee),
            "fee_state": r[5], "next_due": {"due_date": r[3], "amount": money(r[4])} if r[3] else None}
            if fees else dict.fromkeys(("net_fee", "paid", "balance", "paid_pct", "fee_state", "next_due"))), scalars=False, counts=counts)


@router.get("/students/{code}")
def get_student_api(code: str, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.view"))):
    return student_view(get_student(db, code, archived_ok=True, detail=True), user)


# Audit actions whose old and new values the profile shows, and the fields it may show. Anything else in the log stays there.
SHOWN_CHANGES = {"STUDENT_UPDATED", "STUDENT_STATUS_CHANGED", "STUDENT_TIME_SLOT_CHANGED", "STUDENT_BATCH_REMOVED", "ADMISSION_COURSE_CHANGED"}
SHOWN_FIELDS = {"full_name": "Name", "title": "Title", "gender": "Gender", "dob": "Date of birth", "mobile": "Mobile", "parent_mobile": "Parent mobile",
                "whatsapp_number": "WhatsApp", "email": "Email", "guardian_name": "Guardian", "address": "Address", "education_qualification": "Qualification",
                "reference": "Reference", "remark": "Remark", "sub_types": "Sub-courses", "course": "Course", "time_slot": "Batch", "status": "Status"}


def changes_out(a: AuditLog) -> list[dict]:
    if a.action not in SHOWN_CHANGES:
        return []
    old, new = a.before_data or {}, a.after_data or {}
    return [{"field": label, "from": old.get(k), "to": new.get(k)} for k, label in SHOWN_FIELDS.items() if k in old or k in new]


def status_events(events: list[AuditLog], names: dict[int, str]) -> list[dict]:
    """The lifecycle history, newest first. "kind" is missing in entries from before Module 06: those were all plain changes."""
    rows = sorted((a for a in events if a.action == "STUDENT_STATUS_CHANGED"), key=lambda a: (a.created_at, a.id), reverse=True)
    return [{"at": a.created_at, "from": (a.before_data or {}).get("status"), "to": (a.after_data or {}).get("status"),
             "kind": (a.after_data or {}).get("kind", "change"), "reason": a.reason, "by": user_ref(names, a.actor_id)} for a in rows]


@router.get("/students/{code}/status-history")
def status_history(code: str, db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.view"))):
    s = get_student(db, code, archived_ok=True)
    events = db.scalars(select(AuditLog).where(AuditLog.entity_type == "Student", AuditLog.entity_id == s.student_code,
                                               AuditLog.action == "STUDENT_STATUS_CHANGED")).all()
    return {"status": s.status, "items": status_events(events, user_names(db, [a.actor_id for a in events]))}


@router.get("/students/{code}/profile")
def student_profile(code: str, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.view"))):
    s = get_student(db, code, archived_ok=True, detail=True)
    can_view_fees = user.can("fees.view")
    rows = db.execute(select(StudentPayment, FeeReceipt.receipt_code, FeeReceipt.issued_at).outerjoin(FeeReceipt, FeeReceipt.payment_id == StudentPayment.id)
                      .where(StudentPayment.student_id == s.id).order_by(StudentPayment.received_at.desc())).all() if can_view_fees else []
    reminders = db.scalars(select(FeeReminderEvent).where(FeeReminderEvent.student_id == s.id).order_by(FeeReminderEvent.opened_at.desc())).all()
    events = db.scalars(select(AuditLog).where(AuditLog.entity_type == "Student", AuditLog.entity_id == s.student_code)).all()
    names = user_names(db, [x.collected_by for x, _, _ in rows] + [x.reversed_by for x, _, _ in rows] + [r.opened_by for r in reminders] + [a.actor_id for a in events] + [s.created_by])
    codes = {x.id: receipt for x, receipt, _ in rows}  # Module 07: links between a cancelled payment and its correction, no extra query
    links: dict[int, dict] = {}
    for x, receipt, _ in rows:
        if x.corrects_payment_id:
            links.setdefault(x.id, {})["replaces"] = codes.get(x.corrects_payment_id)
            links.setdefault(x.corrects_payment_id, {})["replaced_by"] = receipt
    payments = [payment_out(x, receipt, s, names, links) for x, receipt, _ in rows[:20]]
    activity = (
        [{"at": x.received_at, "type": "payment", "title": f"Fee received · {money(x.amount)} ({x.payment_mode})", "by": user_ref(names, x.collected_by),
          "ref": receipt} for x, receipt, _ in rows]
        + [{"at": x.reversed_at, "type": "reversal", "title": f"Payment reversed · {money(x.amount)}", "by": user_ref(names, x.reversed_by),
            "ref": receipt, "note": x.reversal_reason} for x, receipt, _ in rows if x.status == "Reversed"]
        + [{"at": e.opened_at, "type": "reminder", "title": "WhatsApp fee reminder opened", "by": user_ref(names, e.opened_by), "note": e.note} for e in reminders]
        + [{"at": a.created_at, "type": "change", "title": a.summary, "action": a.action, "by": user_ref(names, a.actor_id), "note": a.reason,
            "changes": changes_out(a)} for a in events]
    )
    activity.sort(key=lambda a: a["at"], reverse=True)
    fees = fee_summary(db, s, today()) if can_view_fees else None
    last = max(events, key=lambda a: (a.created_at, a.id), default=None)
    history = status_events(events, names)
    asked = db.execute(select(Enquiry.enquiry_code, Course.name, Enquiry.created_at).outerjoin(Course, Course.id == Enquiry.course_id).where(Enquiry.id == s.enquiry_id)).one()
    return {"student": student_view(s, user), "enquiry": {"code": asked[0], "course": asked[1], "date": local_date(asked[2])},
            "created": {"at": s.created_at, "by": user_ref(names, s.created_by)},
            "last_change": {"at": last.created_at, "by": user_ref(names, last.actor_id), "what": last.summary} if last else None,
            "holds_seat": s.status == "Active" and s.deleted_at is None, "status_history": history,
            "status_since": history[0]["at"] if history else None, "fees": fees, "payments": payments,
            "receipts": [{"receipt_no": receipt, "issued_at": issued, "amount": money(x.amount)}
                         for x, receipt, issued in rows if receipt and x.status == "Valid"],
            "last_reminded_at": reminders[0].opened_at if reminders else None, "activity": activity}


# ----------------------------------------------------------------- edit / status / archive / time slot


class StudentPatch(In):
    full_name: FullName | None = None
    title: Title | None = None
    guardian_name: OptStr(160) = None
    dob: date | None = None
    gender: Literal["Male", "Female"] | None = None
    mobile: OptMobile = None
    parent_mobile: OptMobile = None
    whatsapp_number: OptMobile = None
    email: OptEmail = None
    address: Str(2000) | None = None
    course_subtype_id: int | None = None
    course_subtype_ids: list[int] | None = Field(None, max_length=20)
    education_qualification: OptQualification = None
    reference: OptText = None
    remark: OptText = None


REQUIRED_ON_PATCH = {"full_name", "dob", "gender", "mobile", "address"}


@router.patch("/students/{code}")
def update_student(code: str, body: StudentPatch, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.edit"))):
    s = get_student(db, code, lock=True)
    data = body.model_dump(exclude_unset=True)
    for k in REQUIRED_ON_PATCH & data.keys():
        if data[k] is None:
            raise bad("FIELD_REQUIRED", f"{k.replace('_', ' ').capitalize()} is required.", k)
    if data.get("dob") and data["dob"] >= today():
        raise bad("INVALID_DOB", "Date of birth must be in the past.", "dob")
    if data.get("title"):
        if data.setdefault("gender", GENDER_BY_TITLE[data["title"]]) != GENDER_BY_TITLE[data["title"]]:
            raise bad("GENDER_TITLE_MISMATCH", f"{data['title']} means {GENDER_BY_TITLE[data['title']]}.", "gender")
    elif data.get("gender") and s.title and GENDER_BY_TITLE[s.title] != data["gender"]:
        data["title"] = None  # the gender was corrected, so the old title no longer fits
    subtype_change = None
    if "course_subtype_ids" in data or "course_subtype_id" in data:
        single = data.pop("course_subtype_id", None)
        ids = data.pop("course_subtype_ids", None)
        subtype_ids = wanted_subtypes(ids, single)
        subtype_change = check_subtypes(db, s.course_id, subtype_ids, existing_ids=frozenset(st.id for st in s.subtypes))
        slot = db.get(TimeSlot, s.time_slot_id, with_for_update={"read": True}, populate_existing=True)
        _check_slot_subtype(slot, subtype_ids, "course_subtype_ids")
    before, after = apply_changes(s, data)
    if subtype_change is not None and [x.id for x in subtype_change] != [x.id for x in s.subtypes]:
        before["sub_types"], after["sub_types"] = ", ".join(x.name for x in s.subtypes) or "-", ", ".join(x.name for x in subtype_change) or "-"
        s.subtypes, s.course_subtype_id = subtype_change, subtype_change[0].id if subtype_change else None
    if after:
        audit(db, user.id, "STUDENT_UPDATED", "Student", s.student_code, f"Details updated for {s.full_name}", before, after)
    db.commit()
    return student_view(s, user)


# ----------------------------------------------------------------- photo (Module 03)


@router.get("/students/{code}/photo", dependencies=[Depends(limited("document"))])
def get_photo(code: str, db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.view"))):
    """Signed-in users who may see students only. There is no public address for a photo."""
    return Response(student_photo.read(db, get_student(db, code, archived_ok=True).photo_file_id), media_type="image/jpeg",
                    headers={"Content-Disposition": 'inline; filename="student-photo.jpg"', "Cache-Control": "private, no-store"})


@router.put("/students/{code}/photo", dependencies=[Depends(limited("upload"))])
def set_photo(code: str, photo: UploadFile = File(...), db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.edit"))):
    ready = student_photo.prepare(photo)
    s = get_student(db, code, lock=True)
    with student_photo.saved(db, ready, user.id) as file_id:
        action = ("STUDENT_PHOTO_CHANGED", "changed") if s.photo_file_id else ("STUDENT_PHOTO_ADDED", "added")
        student_photo.retire(db, s.photo_file_id)
        s.photo_file_id = file_id
        audit(db, user.id, action[0], "Student", s.student_code, f"Photo {action[1]} for {s.full_name}")
        db.commit()
    return student_view(s, user)


@router.delete("/students/{code}/photo")
def remove_photo(code: str, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.edit"))):
    s = get_student(db, code, lock=True)
    if s.photo_file_id:
        student_photo.retire(db, s.photo_file_id)
        s.photo_file_id = None
        audit(db, user.id, "STUDENT_PHOTO_REMOVED", "Student", s.student_code, f"Photo removed for {s.full_name}")
        db.commit()
    return student_view(s, user)


class ReasonIn(In):
    reason: Reason


class StatusIn(ReasonIn):
    status: Literal["Active", "Inactive", "Completed", "Dropout"]  # "Left" can't be chosen
    time_slot_id: int | None = None  # only for a return to Active: another batch, when the old one is full


def change_kind(old: str, new: str) -> str:
    """change: an Active student stops. restore: an Inactive one returns. correction: any other step, also from the legacy Left,
    which nothing but such a deliberate step by the Admin ever changes."""
    if old == new:
        raise conflict("INVALID_STATUS_CHANGE", f"The student is already {new}.")
    return "change" if old == "Active" else "restore" if (old, new) == ("Inactive", "Active") else "correction"


def _move(db: Session, s: Student, slot: TimeSlot, reason: str | None, user: CurrentUser) -> None:
    old = None if s.batch_removed_at else s.time_slot
    db.add(StudentTimeSlotHistory(student_id=s.id, old_time_slot_id=old.id if old else None, new_time_slot_id=slot.id, changed_by=user.id, reason=reason))
    s.time_slot, s.batch_removed_at = slot, None
    audit(db, user.id, "STUDENT_TIME_SLOT_CHANGED", "Student", s.student_code,
          f"{s.full_name} moved from {old.name} to {slot.name}" if old else f"{s.full_name} put back into {slot.name}",
          {"time_slot": old.name if old else None}, {"time_slot": slot.name}, reason)


def _slot_for(db: Session, s: Student, slot_id: int) -> TimeSlot:
    """Another batch for this student. Both slot rows are locked, lowest id first and before the seat locks: the history row
    refers to the old slot too."""
    db.execute(select(TimeSlot.id).where(TimeSlot.id.in_([s.time_slot_id, slot_id])).order_by(TimeSlot.id).with_for_update(read=True))
    return valid_slot(db, slot_id, s.course_id, wanted_subtypes([st.id for st in s.subtypes] or None, s.course_subtype_id))


@router.post("/students/{code}/status")
def change_status(code: str, body: StatusIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.edit"))):
    """Staff who may edit students can mark an Active student Inactive, Completed or Dropout. Restoring and correcting are the
    Admin's. A return to Active needs a free seat; without one nothing changes."""
    s = get_student(db, code, lock=True)
    kind = change_kind(s.status, body.status)
    if kind != "change" and not user.is_admin:
        raise AppError(403, "ADMIN_ONLY", "Only the Admin can restore a student or correct a status.")
    if body.time_slot_id and body.status != "Active":
        raise bad("BATCH_NOT_NEEDED", "A batch is chosen only when the student returns to Active.", "time_slot_id")
    if body.status == "Active":
        if body.time_slot_id and body.time_slot_id != s.time_slot_id:
            slot = _slot_for(db, s, body.time_slot_id)
        else:  # their own batch, also when it no longer takes new students: the course or batch being closed never removes anyone
            slot = db.get(TimeSlot, s.time_slot_id, with_for_update={"read": True}, populate_existing=True)
        take_seat(db, slot)  # not Active yet, so not counted
        if slot.id != s.time_slot_id or s.batch_removed_at:
            _move(db, s, slot, body.reason, user)
    old, s.status = s.status, body.status
    title = {"change": f"{s.full_name} marked {s.status}", "restore": f"{s.full_name} restored to Active",
             "correction": f"Status of {s.full_name} corrected from {old} to {s.status}"}[kind]
    audit(db, user.id, "STUDENT_STATUS_CHANGED", "Student", s.student_code, title, {"status": old}, {"status": s.status, "kind": kind}, body.reason)
    db.commit()
    return student_view(s, user)


@router.get("/students/{code}/reactivation")
def reactivation(code: str, time_slot_id: int | None = None, db: Session = Depends(get_db), _: CurrentUser = Depends(require_admin)):
    """May this student return to Active now, in their own batch or in time_slot_id? Information only: the change checks again."""
    s = get_student(db, code)
    change_kind(s.status, "Active")
    slot = _slot_for(db, s, time_slot_id) if time_slot_id and time_slot_id != s.time_slot_id else s.time_slot
    state = Seats(db).batch(slot)
    notes = ["The student was removed from the batch and returns to it."] if s.batch_removed_at and slot.id == s.time_slot_id else []
    if slot_status(slot, today()) == "Completed":
        notes.append("This batch has ended.")
    elif not slot.is_active:
        notes.append("This batch no longer takes new students.")
    if not s.course.is_active:
        notes.append("The course is inactive.")
    if not state["capacity_configured"]:
        notes.append("Computer capacity is not set for every hour: only the batch capacity is checked.")
    return {"eligible": not state["is_full"], "reason": state["full_reason"], "notes": notes, "seats_left": state["seats_left"],
            "time_slot": {"id": slot.id, "name": slot.name, "timing": f"{fmt_time(slot.start_time)} – {fmt_time(slot.end_time)}"}}


@router.post("/students/{code}/mark-completed")
def mark_completed(code: str, body: ReasonIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.edit"))):
    return change_status(code, StatusIn(status="Completed", reason=body.reason), db, user)  # older clients


@router.post("/students/{code}/mark-left")
def mark_left(code: str, body: ReasonIn, db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.edit"))):
    """Older clients only: Left became Inactive or Dropout, and only a person can say which."""
    get_student(db, code)
    raise conflict("LEFT_IS_LEGACY", "Left is no longer used. Mark the student Inactive or Dropout. Reload the page to see the new choices.")


@router.post("/students/{code}/archive")
def archive_student(code: str, body: ReasonIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.delete"))):
    """Soft delete: hidden from lists and dues; payments and receipts stay for audit and reports."""
    s = get_student(db, code, lock=True)
    s.deleted_at = now()
    audit(db, user.id, "STUDENT_ARCHIVED", "Student", s.student_code, f"{s.full_name} moved to Deleted History", reason=body.reason)
    db.commit()
    return student_view(s, user)


class SlotChangeIn(In):
    time_slot_id: int
    reason: OptText = None


@router.post("/students/{code}/change-time-slot")
def change_time_slot(code: str, body: SlotChangeIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.edit"))):
    s = get_student(db, code, lock=True)
    if body.time_slot_id == s.time_slot_id and not s.batch_removed_at:
        raise bad("SAME_TIME_SLOT", "The student is already in this time slot.", "time_slot_id")
    if s.status in PAUSED:
        raise conflict("STUDENT_NOT_ACTIVE", f"{s.status} students can't be moved to another batch. The Admin can restore the student, also into another batch.")
    slot = _slot_for(db, s, body.time_slot_id)
    if s.status == "Active":  # only Active students hold a seat; in hours both batches share, the student keeps the one they have
        take_seat(db, slot, without=s.id)
    _move(db, s, slot, body.reason, user)
    db.commit()
    db.refresh(s)
    return student_view(s, user) | {"capacity_warning": False}


@router.post("/students/{code}/remove-from-batch")
def remove_from_batch(code: str, body: ReasonIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.edit"))):
    """Completed and legacy Left students can be taken out of their batch. They hold no seat (app/seats.py counts Active students
    only), so this can't free one twice. The student, the last batch, payments, receipts and history all stay."""
    s = get_student(db, code, lock=True)
    if s.status not in ("Completed", "Left"):
        raise conflict("BATCH_REMOVAL_NOT_ALLOWED", f"Only Completed and Left students can be removed from their batch. This student is {s.status}.")
    if s.batch_removed_at:
        raise conflict("NOT_IN_A_BATCH", "The student is not in a batch.")
    s.batch_removed_at = now()
    audit(db, user.id, "STUDENT_BATCH_REMOVED", "Student", s.student_code, f"{s.full_name} removed from {s.time_slot.name}",
          {"time_slot": s.time_slot.name}, {"time_slot": None}, body.reason)
    db.commit()
    return student_view(s, user)


@router.get("/students/{code}/time-slot-history")
def time_slot_history(code: str, db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.view"))):
    s = get_student(db, code, archived_ok=True)
    rows = db.scalars(select(StudentTimeSlotHistory).where(StudentTimeSlotHistory.student_id == s.id).order_by(StudentTimeSlotHistory.changed_at.desc())).all()
    slots = {t.id: t.name for t in db.scalars(select(TimeSlot).where(TimeSlot.id.in_({r.old_time_slot_id for r in rows} | {r.new_time_slot_id for r in rows})))}
    out = db.scalars(select(AuditLog).where(AuditLog.entity_type == "Student", AuditLog.entity_id == s.student_code, AuditLog.action == "STUDENT_BATCH_REMOVED")).all()
    names = user_names(db, [r.changed_by for r in rows] + [a.actor_id for a in out])
    items = [{"at": r.changed_at, "from": slots.get(r.old_time_slot_id), "to": slots.get(r.new_time_slot_id), "by": user_ref(names, r.changed_by),
             "reason": r.reason} for r in rows]
    items += [{"at": a.created_at, "from": a.before_data["time_slot"], "to": None, "by": user_ref(names, a.actor_id), "reason": a.reason} for a in out]
    return sorted(items, key=lambda i: i["at"], reverse=True)



# ----------------------------------------------------------------- change the installment plan later (16 Nov, client)


class PlanIn(In):
    installments: list[InstallmentIn] = Field(min_length=1, max_length=MAX_INSTALLMENTS)
    reason: OptText = None


@router.put("/students/{code}/installment-plan")
def change_installment_plan(code: str, body: PlanIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("fees.collect"))):
    """Re-plan what is still to be paid. Money already received never moves: a fully paid installment stays as it is,
    a part-paid one is closed at the amount received, and the new rows must add up to exactly the balance. The total
    fee doesn't change. Payments are then re-applied oldest first (reallocate), as after any payment."""
    s = get_student(db, code, lock=True)
    rows = db.scalars(select(StudentInstallment).where(StudentInstallment.student_id == s.id).order_by(StudentInstallment.installment_no)).all()
    before = [{"due_date": r.due_date.isoformat(), "amount": money(r.amount), "paid": money(r.paid_amount)} for r in rows]
    paid = sum((r.paid_amount for r in rows), ZERO)
    balance = s.net_fee - paid
    if balance <= 0:
        raise conflict("FEES_FULLY_PAID", "This student has paid the full fee; there is nothing left to schedule.")
    check_plan(body.installments, balance, s.admission_date)
    keep = [r for r in rows if r.installment_no == INSTALLMENT_NO_OFFSET or r.paid_amount > 0]
    drop = [r.id for r in rows if r not in keep]
    db.execute(delete(StudentPaymentAllocation).where(StudentPaymentAllocation.installment_id.in_([r.id for r in rows])))
    if drop:
        db.execute(delete(StudentInstallment).where(StudentInstallment.id.in_(drop)))
    for r in keep:  # a part-paid installment ends at what was received
        if r.installment_no != INSTALLMENT_NO_OFFSET and r.paid_amount < r.amount:
            r.amount = r.paid_amount
    db.flush()
    nxt = max(r.installment_no for r in keep) + 1
    for k, r in enumerate(body.installments):
        db.add(StudentInstallment(student_id=s.id, installment_no=nxt + k, due_date=r.due_date, amount=r.amount, paid_amount=ZERO))
    db.flush()
    reallocate(db, s.id)
    after = [{"due_date": r.due_date.isoformat(), "amount": money(r.amount)} for r in body.installments]
    audit(db, user.id, "FEE_PLAN_CHANGED", "Student", s.student_code, f"Installment plan changed for {s.full_name}" + (f": {body.reason}" if body.reason else ""),
          {"schedule": before}, {"remaining": after})
    db.commit()
    return fee_summary(db, s, today())
