"""Admission desk: enquiries, follow-ups and conversion to a student.

Module 01 (client final change list, Dec 2026): title + automatic gender, alphabet-only names (English and Marathi),
student mobile + parent/relative WhatsApp number, education and enquiry-source dropdowns with a custom "Other" value,
follow-up date, remark, Admin edit (or Staff granted enquiries.edit), Admin-only soft delete, list filters and
Excel/JSON exports of every matching enquiry. guardian_name and email are no longer asked for; stored values stay readable.
"""
import io
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Font
from pydantic import Field, field_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from ..common import (
    In, Mobile, OptEmail, OptMobile, OptOptionText, OptStr, OptText, Paging, PersonName, Reason, apply_changes, audit,
    bounds, like, local_date, next_code, now, paginate, paging, today, user_names, user_ref,
)
from ..config import settings
from ..db import get_db
from ..errors import AppError, bad, conflict, not_found
from ..models import Course, Enquiry, EnquiryActivity, Student, User
from ..ratelimit import limited
from ..security import CurrentUser, require
from .students import AdmissionIn, admit, check_subtypes, subtypes_out, wanted_subtypes

router = APIRouter(prefix="/enquiries", tags=["enquiries"])
STATUSES = ("New", "Pending", "Follow-Up", "Converted")
OPEN_STATUSES = ("New", "Pending", "Follow-Up")
OpenStatus = Literal["New", "Pending", "Follow-Up"]

# Module 01 option lists (client document, page 1). Kept in code like PAY_MODES: fixed lists, no master table needed.
# Mirrored in frontend/src/lib/enquiry.ts. "Other" itself is never stored: the custom text typed for it is.
TITLES = ("Mr.", "Mrs.", "Miss")
GENDER_BY_TITLE = {"Mr.": "Male", "Mrs.": "Female", "Miss": "Female"}
EDUCATION_OPTIONS = ("5th Std.", "6th Std.", "7th Std.", "8th Std.", "9th Std.", "SSC", "11th Std.", "HSC (Arts)",
                     "HSC (Commerce)", "HSC (Science)", "Diploma", "Graduate", "Post Graduate")
SOURCE_OPTIONS = ("Student", "Friends", "Family", "Hoarding", "Center Board", "Pamphlet", "Poster", "WhatsApp", "Facebook",
                  "Instagram", "YouTube", "X (Twitter)")
FOLLOW_UP_MAX_DAYS = 730
EXPORT_MAX_ROWS = 10_000


class _Fields(In):
    """Fields shared by create and edit. Title, gender and the Module 01 fields are optional for older clients."""
    title: Literal["Mr.", "Mrs.", "Miss"] | None = None
    gender: Literal["Male", "Female"] | None = None  # 'Other' waits for decision R2 (ADM-08)
    parent_mobile: OptMobile = None
    education_qualification: OptOptionText(200) = None
    source: OptOptionText(160) = None
    reference: OptOptionText(160) = None  # deprecated alias of source (clients before Module 01)
    next_follow_up_date: date | None = None
    remark: OptText = None
    address: OptText = None
    guardian_name: OptStr(160) = None  # no longer on the form; accepted from older clients
    email: OptEmail = None  # no longer on the form; accepted from older clients
    course_id: int | None = None
    course_subtype_id: int | None = None
    course_subtype_ids: list[int] | None = Field(None, max_length=20)  # 16 Nov: several sub-types

    @field_validator("education_qualification", "source", "reference")
    @classmethod
    def _typed_other(cls, v):
        if v is not None and v.casefold() == "other":
            raise ValueError("Type the value for Other")
        return v


class EnquiryIn(_Fields):
    student_name: PersonName(160)
    mobile: Mobile
    status: OpenStatus = "New"


class EnquiryPatch(_Fields):
    student_name: PersonName(160) | None = None
    mobile: Mobile | None = None
    status: OpenStatus | None = None


class DeleteIn(In):
    reason: Reason


def _live(stmt):
    return stmt.where(Enquiry.deleted_at.is_(None))


def _get(db: Session, code: str, lock: bool = False) -> Enquiry:
    stmt = _live(select(Enquiry).where(Enquiry.enquiry_code == code))
    e = db.scalars(stmt.with_for_update() if lock else stmt).first()
    if e is None:
        raise not_found("enquiry")
    return e


def _check_follow_up(d: date | None, since: date) -> None:
    if d is None:
        return
    if d < since:
        raise bad("FOLLOW_UP_DATE_IN_PAST", "The follow-up date can't be before the enquiry date.", "next_follow_up_date")
    if d > today() + timedelta(days=FOLLOW_UP_MAX_DAYS):
        raise bad("FOLLOW_UP_DATE_TOO_FAR", "Choose a follow-up date within two years.", "next_follow_up_date")


def _source_data(data: dict) -> dict:
    """API field "source" (and its old name "reference") is stored in enquiries.reference."""
    if "source" in data or "reference" in data:
        src, ref = data.pop("source", None), data.pop("reference", None)
        if src is not None and ref is not None and src != ref:
            raise bad("SOURCE_CONFLICT", "Send source only (reference is its older name).", "source")
        data["reference"] = src if src is not None else ref
    return data


def _gender(data: dict, current_title: str | None = None) -> dict:
    """Title sets gender (Mr. -> Male, Mrs./Miss -> Female). A gender sent with a title must match it."""
    title = data.get("title", current_title)
    if data.get("title") and not data.get("gender"):
        data["gender"] = GENDER_BY_TITLE[data["title"]]
    elif data.get("gender") and title and GENDER_BY_TITLE[title] != data["gender"]:
        raise bad("GENDER_TITLE_MISMATCH", f"{title} means {GENDER_BY_TITLE[title]}.", "gender")
    return data


def source_kind(value: str | None) -> str | None:
    return None if not value else value if value in SOURCE_OPTIONS else "Other"


def enquiry_out(db: Session, e: Enquiry, names: dict | None = None, student_codes: dict | None = None) -> dict:
    names = names if names is not None else user_names(db, [e.handling_staff_id, e.created_by])
    student_code = (student_codes.get(e.id) if student_codes is not None
                    else db.scalar(select(Student.student_code).where(Student.enquiry_id == e.id)))
    c = e.course
    return {"code": e.enquiry_code, "title": e.title, "student_name": e.student_name, "gender": e.gender,
            "guardian_name": e.guardian_name, "mobile": e.mobile, "parent_mobile": e.parent_mobile, "email": e.email,
            "address": e.address, "education_qualification": e.education_qualification,
            "source": e.reference, "source_kind": source_kind(e.reference), "reference": e.reference,
            "next_follow_up_date": e.next_follow_up_date, "remark": e.remark,
            "enquiry_date": local_date(e.created_at) if e.created_at else today(),
            "course": {"id": c.id, "code": c.code, "name": c.name} if c else None, "course_subtype": subtypes_out(e.subtypes[:1])[0] if e.subtypes else None,
            "course_subtypes": subtypes_out(e.subtypes),
            "status": e.status, "handling_staff": user_ref(names, e.handling_staff_id), "created_by": user_ref(names, e.created_by),
            "student_code": student_code,
            "created_at": e.created_at, "updated_at": e.updated_at}


# ----------------------------------------------------------------- list, filters, export


class EnquiryFilters:
    """One filter set for the list, the JSON export (PDF) and the Excel export, so all three return the same rows."""

    def __init__(self, q: str | None = Query(None, max_length=100), status: Literal["New", "Pending", "Follow-Up", "Converted"] | None = None,
                 created_from: date | None = None, created_to: date | None = None, staff_id: int | None = None,
                 course_id: int | None = None, source: str | None = Query(None, max_length=160)):
        if created_from and created_to and created_to < created_from:
            raise AppError(400, "INVALID_RANGE", "The end date can't be before the start date.", {"created_to": "Invalid range"})
        self.q, self.status, self.created_from, self.created_to = (q or "").strip() or None, status, created_from, created_to
        self.staff_id, self.course_id, self.source = staff_id, course_id, (source or "").strip() or None

    def apply(self, stmt):
        stmt = _live(stmt)
        if self.q:
            digits = "".join(ch for ch in self.q if ch.isdigit())
            terms = [Enquiry.enquiry_code.ilike(like(self.q)), Enquiry.student_name.ilike(like(self.q))]
            if digits:  # phone search ignores spaces and a +91 prefix
                d = digits[2:] if len(digits) == 12 and digits.startswith("91") else digits
                terms += [Enquiry.mobile.like(like(d)), Enquiry.parent_mobile.like(like(d))]
            stmt = stmt.where(or_(*terms))
        if self.status:
            stmt = stmt.where(Enquiry.status == self.status)
        if self.created_from or self.created_to:
            start, end = bounds(self.created_from or date(2000, 1, 1), self.created_to or today())
            stmt = stmt.where(Enquiry.created_at >= start, Enquiry.created_at < end)
        if self.staff_id:
            stmt = stmt.where(Enquiry.handling_staff_id == self.staff_id)
        if self.course_id:
            stmt = stmt.where(Enquiry.course_id == self.course_id)
        if self.source == "Other":  # anything typed for Other, including sources saved before the dropdown existed
            stmt = stmt.where(Enquiry.reference.is_not(None), func.btrim(Enquiry.reference) != "", Enquiry.reference.not_in(SOURCE_OPTIONS))
        elif self.source:
            stmt = stmt.where(Enquiry.reference == self.source)
        return stmt

    def applied(self) -> dict:
        return {k: v for k, v in {"q": self.q, "status": self.status, "created_from": self.created_from, "created_to": self.created_to,
                                  "staff_id": self.staff_id, "course_id": self.course_id, "source": self.source}.items() if v is not None}


def _rows_stmt(f: EnquiryFilters):
    handler, creator = aliased(User), aliased(User)
    stmt = (select(Enquiry, Student.student_code, handler.full_name, creator.full_name)
            .outerjoin(Student, Student.enquiry_id == Enquiry.id)
            .outerjoin(handler, handler.id == Enquiry.handling_staff_id)
            .outerjoin(creator, creator.id == Enquiry.created_by)
            .options(joinedload(Enquiry.course), selectinload(Enquiry.subtypes))
            .order_by(Enquiry.created_at.desc(), Enquiry.id.desc()))
    return f.apply(stmt)


def _present(db: Session):
    def present(row):
        enquiry, student_code, handled_by, created_by = row
        names = {uid: name for uid, name in (
            (enquiry.handling_staff_id, handled_by), (enquiry.created_by, created_by)) if name is not None}
        return enquiry_out(db, enquiry, names, {enquiry.id: student_code})
    return present


@router.get("")
def list_enquiries(f: EnquiryFilters = Depends(), p: Paging = Depends(paging), db: Session = Depends(get_db),
                   _: CurrentUser = Depends(require("students.view"))):
    return paginate(db, _rows_stmt(f), p, _present(db), scalars=False)


@router.get("/options")
def options(_: CurrentUser = Depends(require("students.view"))):
    return {"titles": [{"title": t, "gender": GENDER_BY_TITLE[t]} for t in TITLES], "education": [*EDUCATION_OPTIONS, "Other"],
            "sources": [*SOURCE_OPTIONS, "Other"], "statuses": list(STATUSES), "open_statuses": list(OPEN_STATUSES)}


@router.get("/summary")
def enquiry_summary(db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.view"))):
    live = Enquiry.deleted_at.is_(None)
    by_status = {s: 0 for s in STATUSES} | dict(db.execute(select(Enquiry.status, func.count()).where(live).group_by(Enquiry.status)).all())
    staff = db.execute(select(User.id, User.full_name, func.count(Enquiry.id)).join(Enquiry, and_(Enquiry.handling_staff_id == User.id, live))
                       .group_by(User.id, User.full_name).order_by(User.full_name)).all()
    return {"total": sum(by_status.values()), "by_status": by_status,
            "confirmed_admissions": db.scalar(select(func.count()).select_from(Student)),
            "by_staff": [{"staff_id": i, "name": n, "count": c} for i, n, c in staff]}


EXPORT_COLUMNS = [  # (label, value) – the client's field list; no internal database ids
    ("Enquiry ID", lambda r: r["code"]),
    ("Student name", lambda r: " ".join(x for x in (r["title"], r["student_name"]) if x)),
    ("Student mobile", lambda r: r["mobile"]),
    ("Parent / relative WhatsApp", lambda r: r["parent_mobile"]),
    ("Education qualification", lambda r: r["education_qualification"]),
    ("Course interested", lambda r: (r["course"]["name"] if r["course"] else "Undecided")
     + (f" ({', '.join(x['name'] for x in r['course_subtypes'])})" if r["course_subtypes"] else "")),
    ("Enquiry date", lambda r: r["enquiry_date"]),
    ("Enquiry source", lambda r: r["source"]),
    ("Follow-up date", lambda r: r["next_follow_up_date"]),
    ("Status", lambda r: r["status"]),
    ("Remarks", lambda r: r["remark"]),
    ("Address", lambda r: r["address"]),
]


def _export_rows(db: Session, f: EnquiryFilters) -> list[dict]:
    stmt = _rows_stmt(f)
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    if total > EXPORT_MAX_ROWS:
        raise AppError(400, "EXPORT_TOO_LARGE", f"{total} enquiries match. Narrow the dates or filters to {EXPORT_MAX_ROWS} or fewer.")
    present = _present(db)
    return [present(row) for row in db.execute(stmt).all()]


def _export_user(user: CurrentUser = Depends(require("students.view"))) -> CurrentUser:
    if not user.can("reports.view"):  # bulk export follows the report rule: list access alone is not enough
        raise AppError(403, "FORBIDDEN", "You do not have permission to export enquiries.")
    return user


def _audit_export(db: Session, user: CurrentUser, f: EnquiryFilters, n: int, kind: str) -> None:
    audit(db, user.id, "ENQUIRY_EXPORTED", "Enquiry", None, f"{n} enquiries exported ({kind})",
          after={"filters": {k: str(v) for k, v in f.applied().items()}, "rows": n})
    db.commit()


@router.get("/export", dependencies=[Depends(limited("export"))])
def export_json(f: EnquiryFilters = Depends(), db: Session = Depends(get_db), user: CurrentUser = Depends(_export_user)):
    """Every enquiry matching the filters (not just one page); the browser renders the PDF from it (Marathi-safe)."""
    rows = _export_rows(db, f)
    _audit_export(db, user, f, len(rows), "PDF")
    return {"columns": [label for label, _ in EXPORT_COLUMNS], "items": rows, "total": len(rows),
            "filters": f.applied(), "generated_at": now(), "generated_by": user.full_name}


@router.get("/export.xlsx", dependencies=[Depends(limited("export"))])
def export_xlsx(f: EnquiryFilters = Depends(), db: Session = Depends(get_db), user: CurrentUser = Depends(_export_user)):
    rows = _export_rows(db, f)
    wb = Workbook()
    ws = wb.active
    ws.title = "Enquiries"
    ws.append(["Enquiries"])
    ws["A1"].font = Font(bold=True, size=14)
    period = f"{f.created_from.isoformat() if f.created_from else 'start'} to {f.created_to.isoformat() if f.created_to else 'today'}"
    ws.append(["Period", period])
    other = {k: v for k, v in f.applied().items() if k not in ("created_from", "created_to")}
    if other.get("course_id"):
        other["course"] = db.scalar(select(Course.name).where(Course.id == other.pop("course_id"))) or "?"
    if other.get("staff_id"):
        other["handled_by"] = db.scalar(select(User.full_name).where(User.id == other.pop("staff_id"))) or "?"
    if other:
        ws.append(["Filters", ", ".join(f"{k}={v}" for k, v in other.items())])
    ws.append(["Generated", datetime.now(settings.tz).strftime("%Y-%m-%d %H:%M") + f" by {user.full_name}"])
    ws.append(["Records", len(rows)])
    ws.append([])
    ws.append([label for label, _ in EXPORT_COLUMNS])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([fn(r) for _, fn in EXPORT_COLUMNS])
        for c in ws[ws.max_row]:
            if isinstance(c.value, (date, datetime)):
                c.number_format = "yyyy-mm-dd"
    for row in ws.iter_rows():  # QA-10: never a formula; text that looks like one (= + - @) is stored and shown as text
        for c in row:
            if c.data_type == "f":
                c.data_type = "s"
            if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
                c.quotePrefix = True
    for col, width in zip("ABCDEFGHIJKL", (16, 28, 14, 16, 20, 28, 12, 16, 12, 11, 36, 36)):
        ws.column_dimensions[col].width = width
    _audit_export(db, user, f, len(rows), "Excel")
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="enquiries-{today().isoformat()}.xlsx"'})


# ----------------------------------------------------------------- create / read / edit / delete


@router.post("", status_code=201)
def create_enquiry(body: EnquiryIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
                   db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.create"))):
    if idempotency_key:  # a repeated submission (double click, network retry) returns the enquiry already saved
        prior = db.scalars(select(Enquiry).where(Enquiry.idempotency_key == idempotency_key)).first()
        if prior is not None:
            if prior.created_by != user.id or prior.deleted_at is not None:
                raise conflict("IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was already used for another request.")
            return enquiry_out(db, prior) | {"replayed": True}
    _check_follow_up(body.next_follow_up_date, today())
    chosen = check_subtypes(db, body.course_id, wanted_subtypes(body.course_subtype_ids, body.course_subtype_id))
    data = _gender(_source_data(body.model_dump(exclude={"course_subtype_ids"})))
    data |= {"course_subtype_id": chosen[0].id if chosen else None}
    e = Enquiry(subtypes=chosen, enquiry_code=next_code(db, "ENQUIRY"), handling_staff_id=user.id, created_by=user.id,
                idempotency_key=idempotency_key, **data)
    db.add(e)
    db.flush()
    db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=None, new_status=e.status, note=None))
    audit(db, user.id, "ENQUIRY_CREATED", "Enquiry", e.enquiry_code, f"Enquiry created for {e.student_name}")
    db.commit()
    return enquiry_out(db, e)


@router.get("/{code}")
def get_enquiry(code: str, db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.view"))):
    return enquiry_out(db, _get(db, code))


@router.patch("/{code}")
def update_enquiry(code: str, body: EnquiryPatch, db: Session = Depends(get_db), user: CurrentUser = Depends(require("enquiries.edit"))):
    """Correct an enquiry. Admin always; Staff only when the Admin granted enquiries.edit (Module 01, decision Q4)."""
    e = _get(db, code, lock=True)
    if e.status == "Converted" or db.scalar(select(Student.id).where(Student.enquiry_id == e.id)):
        raise conflict("ENQUIRY_CONVERTED", "Converted enquiries cannot be changed: correct the student record instead.")
    data = _gender(_source_data(body.model_dump(exclude_unset=True)), e.title)
    for key in ("student_name", "mobile", "status"):  # required fields can't be cleared
        if key in data and data[key] is None:
            data.pop(key)
    if "next_follow_up_date" in data and data["next_follow_up_date"] != e.next_follow_up_date:
        _check_follow_up(data["next_follow_up_date"], local_date(e.created_at))
    single, ids = data.pop("course_subtype_id", None), data.pop("course_subtype_ids", None)
    if ids is not None or "course_subtype_id" in body.model_fields_set:
        want = wanted_subtypes(ids, single)
    else:
        want = [] if "course_id" in data else [x.id for x in e.subtypes]  # a new course clears the sub-types
    chosen = check_subtypes(db, data.get("course_id", e.course_id), want)
    old_names = None
    if [x.id for x in chosen] != [x.id for x in e.subtypes]:
        old_names = ", ".join(x.name for x in e.subtypes) or "-"
        data["course_subtype_id"] = chosen[0].id if chosen else None
        e.subtypes = chosen
    old_status = e.status
    before, after = apply_changes(e, data)
    if old_names is not None:
        before.pop("course_subtype_id", None), after.pop("course_subtype_id", None)
        before["sub_types"], after["sub_types"] = old_names, ", ".join(x.name for x in chosen) or "-"
    if e.status != old_status:  # the follow-up history shows every status change, also one made while editing
        db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=old_status, new_status=e.status, note="Changed while editing the enquiry"))
    if after:
        audit(db, user.id, "ENQUIRY_UPDATED", "Enquiry", e.enquiry_code, f"Enquiry {e.enquiry_code} updated", before, after)
    db.commit()
    return enquiry_out(db, e)


@router.delete("/{code}", status_code=204)
def delete_enquiry(code: str, body: DeleteIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("enquiries.delete"))):
    """Admin-only soft delete with a reason. The row, its activity history and audit entries stay; converted enquiries
    (linked to a student) can't be deleted. A second request for the same enquiry changes nothing."""
    e = db.scalars(select(Enquiry).where(Enquiry.enquiry_code == code).with_for_update()).first()
    if e is None:
        raise not_found("enquiry")
    if e.deleted_at is not None:
        raise conflict("ENQUIRY_ALREADY_DELETED", "This enquiry is already deleted.")
    if e.status == "Converted" or db.scalar(select(Student.id).where(Student.enquiry_id == e.id)):
        raise conflict("ENQUIRY_CONVERTED", "This enquiry is linked to an admission and can't be deleted.")
    e.deleted_at, e.deleted_by, e.delete_reason = now(), user.id, body.reason
    audit(db, user.id, "ENQUIRY_DELETED", "Enquiry", e.enquiry_code, f"Enquiry {e.enquiry_code} ({e.student_name}) deleted",
          {"status": e.status, "student_name": e.student_name, "course_id": e.course_id}, {"status": "Deleted"}, body.reason)
    db.commit()


@router.get("/{code}/activities")
def activities(code: str, db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.view"))):
    e = _get(db, code)
    rows = db.scalars(select(EnquiryActivity).where(EnquiryActivity.enquiry_id == e.id).order_by(EnquiryActivity.created_at.desc(), EnquiryActivity.id.desc())).all()
    names = user_names(db, [a.actor_id for a in rows])

    def action(a):
        return "Enquiry created" if a.old_status is None else "Admission confirmed" if a.new_status == "Converted" else "Status updated"
    return [{"at": a.created_at, "by": user_ref(names, a.actor_id), "action": action(a), "old_status": a.old_status,
             "status": a.new_status, "note": a.note} for a in rows]


class FollowUpIn(In):
    status: OpenStatus
    note: OptText = None


@router.post("/{code}/followups", status_code=201)
def follow_up(code: str, body: FollowUpIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.create"))):
    e = _get(db, code, lock=True)
    if e.status == "Converted":
        raise conflict("ENQUIRY_CONVERTED", "Converted enquiries cannot be changed.")
    old = e.status
    e.status, e.handling_staff_id = body.status, user.id
    db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=old, new_status=body.status, note=body.note))
    audit(db, user.id, "ENQUIRY_FOLLOWUP", "Enquiry", e.enquiry_code, f"{old} -> {body.status}", {"status": old}, {"status": body.status})
    db.commit()
    return enquiry_out(db, e)


@router.post("/{code}/convert", status_code=201)
def convert(code: str, body: AdmissionIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
            db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.create"))):
    return admit(db, code, body, user, idempotency_key)
