"""Admission desk: enquiries, follow-ups and conversion to a student.

Module 01 (client final change list, Dec 2026): title + automatic gender, alphabet-only names (English and Marathi),
student mobile + parent/relative WhatsApp number, education and enquiry-source dropdowns with a custom "Other" value,
follow-up date, remark, Admin edit (or Staff granted enquiries.edit), Admin-only soft delete, list filters and
Excel/JSON exports of every matching enquiry. guardian_name and email are no longer asked for; stored values stay readable.

Module 02 (Dec 2026): dashboard cards and follow-up lists (one definition for the counts, lists, reports, reminders
and exports), follow-up details in the existing enquiry_activities history, the closed status "Not Interested" with a
reason (Admin can reopen). "Admission confirmed" always means a linked, not archived student, never the status text.
"""
import io
from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Header, Query, UploadFile
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Font
from pydantic import Field, field_validator, model_validator
from sqlalchemy import and_, exists, func, literal, or_, select
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from .. import student_photo
from ..common import (
    GENDER_BY_TITLE, In, Mobile, OptEmail, OptMobile, OptOptionText, OptQualification, OptStr, OptText, Paging, PersonName, Reason, Title,
    apply_changes, audit, bounds, like, local_date, next_code, now, paginate, paging, today, user_names, user_ref,
)
from ..config import settings
from ..db import get_db
from ..errors import AppError, bad, conflict, not_found
from ..models import Course, Enquiry, EnquiryActivity, MessageTemplate, Student, TimeSlot, User
from ..ratelimit import limited
from ..security import CurrentUser, require, require_admin
from .students import AdmissionIn, admit, check_subtypes, subtypes_out, wanted_subtypes

router = APIRouter(prefix="/enquiries", tags=["enquiries"])
NOT_INTERESTED = "Not Interested"
STATUSES = ("New", "Pending", "Follow-Up", "Converted", NOT_INTERESTED)
OPEN_STATUSES = ("New", "Pending", "Follow-Up")
OpenStatus = Literal["New", "Pending", "Follow-Up"]

# Module 01 option lists (client document, page 1). Kept in code like PAY_MODES: fixed lists, no master table needed.
# Mirrored in frontend/src/lib/enquiry.ts. "Other" itself is never stored: the custom text typed for it is.
TITLES = ("Mr.", "Mrs.", "Miss")
EDUCATION_OPTIONS = ("5th Std.", "6th Std.", "7th Std.", "8th Std.", "9th Std.", "SSC", "11th Std.", "HSC (Arts)",
                     "HSC (Commerce)", "HSC (Science)", "Diploma", "Graduate", "Post Graduate")
SOURCE_OPTIONS = ("Student", "Friends", "Family", "Hoarding", "Center Board", "Pamphlet", "Poster", "WhatsApp", "Facebook",
                  "Instagram", "YouTube", "X (Twitter)")
FOLLOW_UP_MAX_DAYS = 730
EXPORT_MAX_ROWS = 10_000
# Module 02. Mirrored in frontend/src/lib/enquiry.ts. A typed "Other" reason is stored as its text.
CONTACT_MODES = ("Call", "WhatsApp", "Visit", "Other")
OUTCOMES = ("Interested", "Call back later", "No answer", "Will visit", "Will join", "Not interested")
LOST_REASONS = ("Fees too high", "Joined elsewhere", "Timing not suitable", "Distance", "No response")

# ----------------------------------------------------------------- one definition per dashboard card / follow-up list

_Adm = aliased(Student)  # aliased: the list query joins Student itself
_linked = exists().where(_Adm.enquiry_id == Enquiry.id)
ADMITTED = exists().where(_Adm.enquiry_id == Enquiry.id, _Adm.deleted_at.is_(None))  # a real, not archived admission
OPEN = and_(Enquiry.status.in_(OPEN_STATUSES), ~_linked)  # not converted, not closed; deleted rows are removed by _live()

View = Literal["total", "today", "follow_up_pending", "follow_up_today", "follow_up_overdue", "follow_up_upcoming",
               "follow_up_none", "confirmed", "pending_admission", "not_interested"]
VIEWS: tuple[str, ...] = View.__args__
FOLLOW_UP_VIEWS = ("follow_up_pending", "follow_up_today", "follow_up_overdue", "follow_up_upcoming")


def view_condition(view: str):
    """SQL condition of a card. Days are institute-local (Asia/Kolkata). Combine with _live()."""
    t, due = today(), Enquiry.next_follow_up_date
    start, end = bounds(t, t)
    return {
        "total": Enquiry.id.is_not(None),
        "today": and_(Enquiry.created_at >= start, Enquiry.created_at < end),
        "follow_up_pending": and_(OPEN, due <= t),
        "follow_up_today": and_(OPEN, due == t),
        "follow_up_overdue": and_(OPEN, due < t),
        "follow_up_upcoming": and_(OPEN, due > t),
        "follow_up_none": and_(OPEN, due.is_(None)),
        "confirmed": ADMITTED,
        "pending_admission": OPEN,
        "not_interested": and_(Enquiry.status == NOT_INTERESTED, ~_linked),
    }[view]


def view_count(view: str):
    return select(func.count()).select_from(Enquiry).where(Enquiry.deleted_at.is_(None), view_condition(view))


class _Fields(In):
    """Fields shared by create and edit. Title, gender and the Module 01 fields are optional for older clients."""
    title: Title | None = None
    gender: Literal["Male", "Female"] | None = None  # 'Other' waits for decision R2 (ADM-08)
    parent_mobile: OptMobile = None
    education_qualification: OptQualification = None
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

    @field_validator("source", "reference")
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


# A recorded contact: Module 02 follow-ups, and older history entries that carry a note.
IS_FOLLOW_UP = or_(EnquiryActivity.activity_kind == "FOLLOW_UP",
                   and_(EnquiryActivity.activity_kind.is_(None), EnquiryActivity.old_status.is_not(None),
                        EnquiryActivity.note.is_not(None), EnquiryActivity.new_status.in_(OPEN_STATUSES)))
CONTACT_TIME = func.coalesce(EnquiryActivity.contacted_at, EnquiryActivity.created_at)


def last_follow_ups(db: Session, ids: list[int]) -> dict[int, dict]:
    """Latest recorded follow-up of each enquiry, in one query per 5,000 enquiries."""
    out: dict[int, dict] = {}
    for i in range(0, len(ids), 5000):
        latest = func.row_number().over(partition_by=EnquiryActivity.enquiry_id, order_by=(CONTACT_TIME.desc(), EnquiryActivity.id.desc()))
        x = (select(EnquiryActivity.enquiry_id, CONTACT_TIME.label("at"), EnquiryActivity.note, EnquiryActivity.outcome, EnquiryActivity.actor_id, latest.label("n"))
             .where(EnquiryActivity.enquiry_id.in_(ids[i:i + 5000]), IS_FOLLOW_UP).subquery())
        rows = db.execute(select(x.c.enquiry_id, x.c.at, x.c.note, x.c.outcome, User.full_name).outerjoin(User, User.id == x.c.actor_id).where(x.c.n == 1))
        out |= {eid: {"at": at, "note": note, "outcome": outcome, "by": by} for eid, at, note, outcome, by in rows}
    return out


def follow_up_state(e: Enquiry, linked: bool) -> str | None:
    if e.status not in OPEN_STATUSES or linked or e.next_follow_up_date is None:
        return None
    t = today()
    return "overdue" if e.next_follow_up_date < t else "today" if e.next_follow_up_date == t else "upcoming"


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


# Module 05, decision N3 (approved 21 Dec 2026): reports treat sources that differ only in letter case or spacing as one
# source. Only reports group them: the stored text is never changed and every record still shows what was typed. A listed
# source is the exact dropdown value; anything else is a typed (custom) source, and the two kinds are never merged. No
# spelling, synonym or translation matching. Grouping and filtering run in the database.
def _squash(value):
    """Whitespace runs made one space, outer spaces removed."""
    return func.btrim(func.regexp_replace(value, r"\s+", " ", "g"))


SOURCE_LISTED = and_(Enquiry.reference.is_not(None), Enquiry.reference.in_(SOURCE_OPTIONS))
SOURCE_LABEL = _squash(func.coalesce(Enquiry.reference, ""))
SOURCE_KEY = func.lower(SOURCE_LABEL)  # "" = no source recorded


def source_type(listed: bool, key: str | None) -> str:
    return "Not recorded" if not key else "Listed" if listed else "Custom"


def source_condition(source: str):
    """The source filter: a listed value exactly, "Other" for every typed source, or one typed source in any case or spacing."""
    if source == "Other":  # anything typed for Other, including sources saved before the dropdown existed
        return and_(Enquiry.reference.is_not(None), func.btrim(Enquiry.reference) != "", Enquiry.reference.not_in(SOURCE_OPTIONS))
    if source in SOURCE_OPTIONS:
        return Enquiry.reference == source
    return and_(Enquiry.reference.is_not(None), Enquiry.reference.not_in(SOURCE_OPTIONS), SOURCE_KEY == func.lower(_squash(literal(source))))


def enquiry_out(db: Session, e: Enquiry, names: dict | None = None, student_codes: dict | None = None, last: dict | None = None) -> dict:
    names = names if names is not None else user_names(db, [e.handling_staff_id, e.created_by])
    student_code = (student_codes.get(e.id) if student_codes is not None
                    else db.scalar(select(Student.student_code).where(Student.enquiry_id == e.id)))
    last = last if last is not None else last_follow_ups(db, [e.id])
    state = follow_up_state(e, student_code is not None)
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
            "student_code": student_code, "lost_reason": e.lost_reason, "follow_up_state": state,
            "overdue_days": (today() - e.next_follow_up_date).days if state == "overdue" else 0, "last_follow_up": last.get(e.id),
            "created_at": e.created_at, "updated_at": e.updated_at}


# ----------------------------------------------------------------- list, filters, export


class EnquiryFilters:
    """One filter set for the list, the JSON export (PDF) and the Excel export, so all three return the same rows."""

    def __init__(self, q: str | None = Query(None, max_length=100),
                 status: Literal["New", "Pending", "Follow-Up", "Converted", "Not Interested"] | None = None,
                 created_from: date | None = None, created_to: date | None = None, staff_id: int | None = None,
                 course_id: int | None = None, source: str | None = Query(None, max_length=160), view: View | None = None,
                 follow_up_from: date | None = None, follow_up_to: date | None = None, batch_id: int | None = None):
        for a, b, field in ((created_from, created_to, "created_to"), (follow_up_from, follow_up_to, "follow_up_to")):
            if a and b and b < a:
                raise AppError(400, "INVALID_RANGE", "The end date can't be before the start date.", {field: "Invalid range"})
        # batch = the time slot of the linked student: an enquiry itself has no batch
        self.view, self.follow_up_from, self.follow_up_to, self.batch_id = view, follow_up_from, follow_up_to, batch_id
        self.q, self.status, self.created_from, self.created_to = (q or "").strip() or None, status, created_from, created_to
        self.staff_id, self.course_id, self.source = staff_id, course_id, (source or "").strip() or None

    def apply(self, stmt, *, view: bool = True, created: bool = True):
        stmt = _live(stmt)
        if self.view and view:
            stmt = stmt.where(view_condition(self.view))
        if self.follow_up_from:
            stmt = stmt.where(Enquiry.next_follow_up_date >= self.follow_up_from)
        if self.follow_up_to:
            stmt = stmt.where(Enquiry.next_follow_up_date <= self.follow_up_to)
        if self.batch_id:
            stmt = stmt.where(exists().where(_Adm.enquiry_id == Enquiry.id, _Adm.deleted_at.is_(None), _Adm.time_slot_id == self.batch_id))
        if self.q:
            digits = "".join(ch for ch in self.q if ch.isdigit())
            terms = [Enquiry.enquiry_code.ilike(like(self.q)), Enquiry.student_name.ilike(like(self.q))]
            if digits:  # phone search ignores spaces and a +91 prefix
                d = digits[2:] if len(digits) == 12 and digits.startswith("91") else digits
                terms += [Enquiry.mobile.like(like(d)), Enquiry.parent_mobile.like(like(d))]
            stmt = stmt.where(or_(*terms))
        if self.status:
            stmt = stmt.where(Enquiry.status == self.status)
        if created and (self.created_from or self.created_to):
            start, end = bounds(self.created_from or date(2000, 1, 1), self.created_to or today())
            stmt = stmt.where(Enquiry.created_at >= start, Enquiry.created_at < end)
        if self.staff_id:
            stmt = stmt.where(Enquiry.handling_staff_id == self.staff_id)
        if self.course_id:
            stmt = stmt.where(Enquiry.course_id == self.course_id)
        if self.source:
            stmt = stmt.where(source_condition(self.source))
        return stmt

    def applied(self) -> dict:
        return {k: v for k, v in {"q": self.q, "status": self.status, "created_from": self.created_from, "created_to": self.created_to,
                                  "staff_id": self.staff_id, "course_id": self.course_id, "source": self.source, "view": self.view,
                                  "follow_up_from": self.follow_up_from, "follow_up_to": self.follow_up_to, "batch_id": self.batch_id}.items() if v is not None}


def _rows_stmt(f: EnquiryFilters):
    handler, creator = aliased(User), aliased(User)
    stmt = (select(Enquiry, Student.student_code, handler.full_name, creator.full_name)
            .outerjoin(Student, Student.enquiry_id == Enquiry.id)
            .outerjoin(handler, handler.id == Enquiry.handling_staff_id)
            .outerjoin(creator, creator.id == Enquiry.created_by)
            .options(joinedload(Enquiry.course), selectinload(Enquiry.subtypes))
            .order_by(*((Enquiry.next_follow_up_date,) if f.view in FOLLOW_UP_VIEWS else ()), Enquiry.created_at.desc(), Enquiry.id.desc()))
    return f.apply(stmt)


def _present(db: Session):
    last: dict[int, dict] = {}

    def prefetch(rows):
        last.update(last_follow_ups(db, [r[0].id for r in rows]))

    def present(row):
        enquiry, student_code, handled_by, created_by = row
        names = {uid: name for uid, name in (
            (enquiry.handling_staff_id, handled_by), (enquiry.created_by, created_by)) if name is not None}
        return enquiry_out(db, enquiry, names, {enquiry.id: student_code} if student_code else {}, last)
    return present, prefetch


@router.get("")
def list_enquiries(f: EnquiryFilters = Depends(), p: Paging = Depends(paging), db: Session = Depends(get_db),
                   _: CurrentUser = Depends(require("students.view"))):
    present, prefetch = _present(db)
    return paginate(db, _rows_stmt(f), p, present, scalars=False, prefetch=prefetch)


@router.get("/options")
def options(_: CurrentUser = Depends(require("students.view"))):
    return {"titles": [{"title": t, "gender": GENDER_BY_TITLE[t]} for t in TITLES], "education": [*EDUCATION_OPTIONS, "Other"],
            "sources": [*SOURCE_OPTIONS, "Other"], "statuses": list(STATUSES), "open_statuses": list(OPEN_STATUSES),
            "contact_modes": list(CONTACT_MODES), "outcomes": list(OUTCOMES), "lost_reasons": [*LOST_REASONS, "Other"]}


@router.get("/summary")
def enquiry_summary(f: EnquiryFilters = Depends(), db: Session = Depends(get_db), _: CurrentUser = Depends(require("students.view"))):
    """Card counts. Every filter except `view` applies, so cards[v] always equals the total of GET /enquiries?view=v with
    the same filters."""
    counts = db.execute(f.apply(select(*(func.count().filter(view_condition(v)).label(v) for v in VIEWS)).select_from(Enquiry), view=False)).mappings().one()
    by_status = {s: 0 for s in STATUSES} | dict(db.execute(f.apply(select(Enquiry.status, func.count()), view=False).group_by(Enquiry.status)).all())
    staff = db.execute(f.apply(select(User.id, User.full_name, func.count(Enquiry.id)).join(Enquiry, Enquiry.handling_staff_id == User.id), view=False)
                       .group_by(User.id, User.full_name).order_by(User.full_name)).all()
    return {"total": sum(by_status.values()), "by_status": by_status, "cards": dict(counts), "date": today(),
            # older field, kept for older clients: all student records; the dashboard uses cards.confirmed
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
    present, prefetch = _present(db)
    rows = db.execute(stmt).all()
    prefetch(rows)
    return [present(row) for row in rows]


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
    wb = enquiry_workbook(db, f, user, "Enquiries", [label for label, _ in EXPORT_COLUMNS], [[fn(r) for _, fn in EXPORT_COLUMNS] for r in rows],
                          (16, 28, 14, 16, 20, 28, 12, 16, 12, 14, 36, 36))
    _audit_export(db, user, f, len(rows), "Excel")
    return xlsx_response(wb, f"enquiries-{today().isoformat()}.xlsx")


def enquiry_workbook(db: Session, f: EnquiryFilters, user: CurrentUser, title: str, labels: list[str], rows: list[list], widths=(),
                     totals: list | None = None, note: str | None = None) -> Workbook:
    """One sheet with the filters, who generated it, and the rows. Shared by the enquiry list and the enquiry reports."""
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31]
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=14)
    period = f"{f.created_from.isoformat() if f.created_from else 'start'} to {f.created_to.isoformat() if f.created_to else 'today'}"
    ws.append(["Period", period])
    other = {k: v for k, v in f.applied().items() if k not in ("created_from", "created_to")}
    if other.get("course_id"):
        other["course"] = db.scalar(select(Course.name).where(Course.id == other.pop("course_id"))) or "?"
    if other.get("staff_id"):
        other["handled_by"] = db.scalar(select(User.full_name).where(User.id == other.pop("staff_id"))) or "?"
    if other.get("batch_id"):
        other["batch"] = db.scalar(select(TimeSlot.name).where(TimeSlot.id == other.pop("batch_id"))) or "?"
    if other:
        ws.append(["Filters", ", ".join(f"{k}={v}" for k, v in other.items())])
    ws.append(["Generated", datetime.now(settings.tz).strftime("%Y-%m-%d %H:%M") + f" by {user.full_name}"])
    ws.append(["Records", len(rows)])
    if note:
        ws.append(["Note", note])
    ws.append([])
    ws.append(labels)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([v.astimezone(settings.tz).replace(tzinfo=None) if isinstance(v, datetime) else v for v in r])  # Excel has no time zones
        for c in ws[ws.max_row]:
            if isinstance(c.value, (date, datetime)):
                c.number_format = "yyyy-mm-dd hh:mm" if isinstance(c.value, datetime) else "yyyy-mm-dd"
    if totals and rows:
        ws.append(totals)
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for row in ws.iter_rows():  # QA-10: never a formula; text that looks like one (= + - @) is stored and shown as text
        for c in row:
            if c.data_type == "f":
                c.data_type = "s"
            if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
                c.quotePrefix = True
    for col, width in zip("ABCDEFGHIJKL", widths or [24] * len(labels)):
        ws.column_dimensions[col].width = width
    return wb


def xlsx_response(wb: Workbook, filename: str) -> StreamingResponse:
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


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
    if e.status == NOT_INTERESTED:  # closed: details may be corrected, but only the Admin's "Reopen" makes it active again
        if data.pop("status", None) or data.get("next_follow_up_date"):
            raise _closed()
    old_date = e.next_follow_up_date
    if "next_follow_up_date" in data and data["next_follow_up_date"] != old_date:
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
    if e.status != old_status or e.next_follow_up_date != old_date:  # the history shows every status / date change, also while editing
        db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=old_status, new_status=e.status, activity_kind="EDIT",
                               next_follow_up_date=e.next_follow_up_date, note="Changed while editing the enquiry"))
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
        if a.old_status is None:
            return "Enquiry created"
        if a.new_status == NOT_INTERESTED and a.old_status != NOT_INTERESTED:
            return "Marked not interested"
        if a.activity_kind in ("FOLLOW_UP", "REOPEN", "MESSAGE"):
            return {"FOLLOW_UP": "Follow-up recorded", "REOPEN": "Enquiry reopened", "MESSAGE": "WhatsApp opened"}[a.activity_kind]
        if a.new_status == "Converted":
            return "Admission confirmed"
        return "Follow-up date changed" if a.activity_kind == "EDIT" and a.new_status == a.old_status else "Status updated"
    return [{"at": a.created_at, "by": user_ref(names, a.actor_id), "action": action(a), "old_status": a.old_status,
             "status": a.new_status, "note": a.note, "kind": a.activity_kind, "contacted_at": a.contacted_at, "contact_mode": a.contact_mode,
             "outcome": a.outcome, "lost_reason": a.lost_reason, "next_follow_up_date": a.next_follow_up_date} for a in rows]


def _closed() -> AppError:
    return conflict("ENQUIRY_CLOSED", "This enquiry is closed as Not Interested. Ask the Admin to reopen it first.")


class FollowUpIn(In):
    """Only status is required (older clients send status + note). Fields that are not sent stay as they are."""
    status: Literal["New", "Pending", "Follow-Up", "Not Interested"]
    note: OptText = None
    contacted_at: datetime | None = None  # without a time zone it is institute-local time
    contact_mode: Literal["Call", "WhatsApp", "Visit", "Other"] | None = None
    outcome: Literal["Interested", "Call back later", "No answer", "Will visit", "Will join", "Not interested"] | None = None
    lost_reason: OptOptionText(200) = None
    next_follow_up_date: date | None = None  # null clears it
    handling_staff_id: int | None = None  # responsible person; the person recording the follow-up when not sent

    @model_validator(mode="after")
    def _closing(self):
        if self.status == NOT_INTERESTED:
            if not self.lost_reason or self.lost_reason.casefold() == "other":
                raise ValueError("Enter the reason for not taking admission")
            if self.next_follow_up_date:
                raise ValueError("A Not Interested enquiry has no next follow-up date")
        elif self.lost_reason:
            raise ValueError("A reason for not taking admission needs the status Not Interested")
        elif self.outcome == "Not interested":
            raise ValueError("The outcome Not interested needs the status Not Interested")
        return self


def _responsible(db: Session, uid: int) -> int:
    if db.scalar(select(User.id).where(User.id == uid, User.is_active.is_(True), User.deleted_at.is_(None))) is None:
        raise bad("STAFF_NOT_FOUND", "Choose an active staff member.", "handling_staff_id")
    return uid


def _check_next(d: date | None) -> None:
    if d is not None and d < today():
        raise bad("NEXT_FOLLOW_UP_IN_PAST", "The next follow-up date can't be in the past.", "next_follow_up_date")
    _check_follow_up(d, today())


def _same_submission(db: Session, e: Enquiry, body: FollowUpIn, at: datetime, user: CurrentUser) -> bool:
    """The last history entry is this exact follow-up (double click, network retry). The enquiry row is locked."""
    p = db.scalars(select(EnquiryActivity).where(EnquiryActivity.enquiry_id == e.id).order_by(EnquiryActivity.id.desc()).limit(1)).first()
    return p is not None and p.activity_kind == "FOLLOW_UP" and (
        p.actor_id, p.contacted_at, p.new_status, p.note, p.outcome, p.contact_mode, p.lost_reason, p.next_follow_up_date) == (
        user.id, at, body.status, body.note, body.outcome, body.contact_mode, body.lost_reason, body.next_follow_up_date)


@router.post("/{code}/followups", status_code=201)
def follow_up(code: str, body: FollowUpIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.create"))):
    e = _get(db, code, lock=True)
    if e.status == "Converted" or db.scalar(select(Student.id).where(Student.enquiry_id == e.id)):
        raise conflict("ENQUIRY_CONVERTED", "Converted enquiries cannot be changed.")
    at = body.contacted_at
    if at is not None:
        at = at.replace(tzinfo=settings.tz) if at.tzinfo is None else at
        if _same_submission(db, e, body, at, user):
            return enquiry_out(db, e) | {"replayed": True}
        if at > now() + timedelta(minutes=5):
            raise bad("CONTACT_TIME_IN_FUTURE", "The follow-up time can't be in the future. Use the next follow-up date for a planned contact.", "contacted_at")
        if local_date(at) < local_date(e.created_at):
            raise bad("CONTACT_TIME_TOO_EARLY", "The follow-up can't be before the enquiry date.", "contacted_at")
    if e.status == NOT_INTERESTED:
        raise _closed()
    old = e.status
    data = {"status": body.status, "handling_staff_id": _responsible(db, body.handling_staff_id) if body.handling_staff_id else user.id}
    if body.status == NOT_INTERESTED:
        data |= {"lost_reason": body.lost_reason, "next_follow_up_date": None}
    elif "next_follow_up_date" in body.model_fields_set:
        _check_next(body.next_follow_up_date)
        data["next_follow_up_date"] = body.next_follow_up_date
    before, after = apply_changes(e, data)
    contact = bool(body.model_fields_set - {"status", "handling_staff_id"})  # otherwise only a quick status change
    db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=old, new_status=body.status, note=body.note,
                           activity_kind="FOLLOW_UP" if contact else None, contacted_at=(at or now()) if contact else None,
                           contact_mode=body.contact_mode, outcome=body.outcome, lost_reason=body.lost_reason,
                           next_follow_up_date=e.next_follow_up_date))
    audit(db, user.id, "ENQUIRY_FOLLOWUP", "Enquiry", e.enquiry_code, f"{old} -> {body.status}", {"status": old} | before, {"status": body.status} | after)
    db.commit()
    return enquiry_out(db, e)


class ReopenIn(In):
    reason: Reason
    next_follow_up_date: date | None = None


@router.post("/{code}/reopen")
def reopen(code: str, body: ReopenIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require_admin)):
    """Admin only: a Not Interested enquiry becomes active again. The old reason stays in the history."""
    e = _get(db, code, lock=True)
    if e.status != NOT_INTERESTED:
        raise conflict("ENQUIRY_NOT_CLOSED", "Only a Not Interested enquiry can be reopened.")
    _check_next(body.next_follow_up_date)
    before, after = apply_changes(e, {"status": "Follow-Up", "lost_reason": None, "next_follow_up_date": body.next_follow_up_date})
    db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=NOT_INTERESTED, new_status="Follow-Up", note=body.reason,
                           activity_kind="REOPEN", next_follow_up_date=body.next_follow_up_date))
    audit(db, user.id, "ENQUIRY_REOPENED", "Enquiry", e.enquiry_code, f"Enquiry {e.enquiry_code} reopened", before, after, body.reason)
    db.commit()
    return enquiry_out(db, e)


class MessageOpenedIn(In):
    recipient: Literal["student", "parent"]
    language: Literal["en", "mr"] | None = None
    template_id: int | None = None
    channel: Literal["whatsapp", "device_share"] = "whatsapp"


@router.post("/{code}/messages", status_code=201)
def message_opened(code: str, body: MessageOpenedIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.view"))):
    """History entry: the user opened WhatsApp (or the device's share menu). IMS cannot know whether the message was sent,
    so the entry says exactly that. The number is kept as its last four digits only."""
    e = _get(db, code)
    number = e.mobile if body.recipient == "student" else e.parent_mobile
    if not number:
        raise bad("NO_PARENT_NUMBER", "This enquiry has no parent / relative number.", "recipient")
    template = db.get(MessageTemplate, body.template_id) if body.template_id else None
    if body.template_id and (template is None or not template.is_active or template.category != "enquiry_follow_up"):
        raise bad("TEMPLATE_NOT_AVAILABLE", "This template is not an active enquiry template.", "template_id")
    what = f'template "{template.name}"' if template else "own text"
    lang = f" ({'Marathi' if body.language == 'mr' else 'English'})" if body.language and template else ""
    how = "Opened in WhatsApp" if body.channel == "whatsapp" else "Opened in the device's share menu"
    note = f"{how} for the {body.recipient}, number ending {number[-4:]}, {what}{lang}. IMS can't confirm that it was sent."
    db.add(EnquiryActivity(enquiry_id=e.id, actor_id=user.id, old_status=e.status, new_status=e.status, activity_kind="MESSAGE", note=note))
    audit(db, user.id, "ENQUIRY_MESSAGE_OPENED", "Enquiry", e.enquiry_code, note)
    db.commit()
    return {"logged": True}


@router.post("/{code}/convert-with-photo", status_code=201, dependencies=[Depends(limited("upload"))])
def convert_with_photo(code: str, data: str = Form(max_length=40_000, description="The same JSON as POST /enquiries/{code}/convert"),
                       photo: UploadFile = File(...), idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
                       db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.create"))):
    """Admission and photo in one request: either both are saved or neither is (Module 03)."""
    body = AdmissionIn.model_validate_json(data)
    return admit(db, code, body, user, idempotency_key, student_photo.prepare(photo))


@router.post("/{code}/convert", status_code=201)
def convert(code: str, body: AdmissionIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
            db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.create"))):
    return admit(db, code, body, user, idempotency_key)
