"""Enquiry analytics and follow-up reports (Module 02).

Every report runs on the same filtered set as the enquiry list (EnquiryFilters), so a report's total always equals the
list's total for the same filters. "Admission confirmed" = a linked, not archived student (never the status text).
Conversion % = enquiries of the set that were admitted / enquiries of the set.
"""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from ..common import audit, bounds, local_date, now, today
from ..config import settings
from ..db import get_db
from ..errors import AppError, not_found
from ..models import Course, Enquiry, EnquiryActivity, Student, TimeSlot, User
from ..ratelimit import limited
from ..security import CurrentUser, require
from .enquiries import (
    ADMITTED, CONTACT_TIME, EXPORT_MAX_ROWS, IS_FOLLOW_UP, NOT_INTERESTED, OPEN, OPEN_STATUSES, EnquiryFilters, _present, _rows_stmt,
    enquiry_workbook, source_kind, view_condition, xlsx_response,
)

router = APIRouter(prefix="/enquiry-reports", tags=["enquiry reports"])
SCREEN_ROWS = 500  # rows of a follow-up list shown on screen; exports hold up to EXPORT_MAX_ROWS


def _report_user(user: CurrentUser = Depends(require("students.view"))) -> CurrentUser:
    if not user.can("reports.view"):
        raise AppError(403, "FORBIDDEN", "You do not have permission to view enquiry reports.")
    return user


def pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


# The counts every grouped report shows: enquiries, confirmed, pending, not interested.
def _measures():
    return (func.count(), func.count().filter(ADMITTED), func.count().filter(OPEN), func.count().filter(view_condition("not_interested")))


COUNTS = [("enquiries", "Enquiries", "int"), ("confirmed", "Admission confirmed", "int"), ("pending", "Pending admission", "int"),
          ("not_interested", "Not interested", "int"), ("conversion", "Conversion %", "pct")]


def _counts(total: int, confirmed: int, pending: int, lost: int) -> dict:
    return {"enquiries": total, "confirmed": confirmed, "pending": pending, "not_interested": lost, "conversion": pct(confirmed, total)}


def by_course(db: Session, f: EnquiryFilters) -> list[dict]:
    rows = db.execute(f.apply(select(Course.id, Course.name, *_measures()).select_from(Enquiry).outerjoin(Course, Course.id == Enquiry.course_id))
                      .group_by(Course.id, Course.name)).all()
    # Module 03: a student may be admitted to another course than the enquiry asked for. Both are shown, neither is rewritten.
    admitted = {cid: (name, n) for cid, name, n in db.execute(
        f.apply(select(Course.id, Course.name, func.count()).select_from(Enquiry)
                .join(Student, and_(Student.enquiry_id == Enquiry.id, Student.deleted_at.is_(None))).join(Course, Course.id == Student.course_id))
        .group_by(Course.id, Course.name))}
    out = [{"course": name or "Undecided"} | _counts(*c) | {"admitted": admitted.pop(cid, (None, 0))[1]} for cid, name, *c in rows]
    out += [{"course": name} | _counts(0, 0, 0, 0) | {"admitted": n} for name, n in admitted.values()]
    return sorted(out, key=lambda r: (-r["enquiries"], r["course"]))


def by_source(db: Session, f: EnquiryFilters) -> list[dict]:
    """Sources typed for "Other" are one row, like the list filter."""
    sums: dict[str, list[int]] = {}
    for source, *c in db.execute(f.apply(select(Enquiry.reference, *_measures()).select_from(Enquiry)).group_by(Enquiry.reference)):
        row = sums.setdefault(source_kind((source or "").strip()) or "Not recorded", [0, 0, 0, 0])
        for i, n in enumerate(c):
            row[i] += n
    return sorted(({"source": s} | _counts(*c) for s, c in sums.items()), key=lambda r: (-r["enquiries"], r["source"]))


def by_staff(db: Session, f: EnquiryFilters) -> list[dict]:
    rows: dict[int | None, dict] = {}
    due = (func.count().filter(view_condition("follow_up_today")), func.count().filter(view_condition("follow_up_overdue")))
    for uid, name, today_n, overdue, *c in db.execute(
            f.apply(select(User.id, User.full_name, *due, *_measures()).select_from(Enquiry).outerjoin(User, User.id == Enquiry.handling_staff_id))
            .group_by(User.id, User.full_name)):
        rows[uid] = {"staff": name or "Not assigned", "followups_done": 0, "due_today": today_n, "overdue": overdue} | _counts(*c)
    # Follow-ups are credited to the person who recorded them, in the selected period, on enquiries matching the other filters.
    done = f.apply(select(User.id, User.full_name, func.count()).select_from(EnquiryActivity).join(Enquiry, Enquiry.id == EnquiryActivity.enquiry_id)
                   .join(User, User.id == EnquiryActivity.actor_id).where(IS_FOLLOW_UP), created=False)
    if f.created_from or f.created_to:
        start, end = bounds(f.created_from or date(2000, 1, 1), f.created_to or today())
        done = done.where(CONTACT_TIME >= start, CONTACT_TIME < end)
    if not f.staff_id:
        for uid, name, n in db.execute(done.group_by(User.id, User.full_name)):
            rows.setdefault(uid, {"staff": name, "due_today": 0, "overdue": 0} | _counts(0, 0, 0, 0))["followups_done"] = n
    else:  # one responsible person selected: only that person's own row
        rows.setdefault(f.staff_id, {"staff": db.scalar(select(User.full_name).where(User.id == f.staff_id)) or "Unknown", "due_today": 0, "overdue": 0}
                        | _counts(0, 0, 0, 0))["followups_done"] = sum(n for uid, _, n in db.execute(done.group_by(User.id, User.full_name)) if uid == f.staff_id)
    return sorted(rows.values(), key=lambda r: (-r["enquiries"], r["staff"]))


def by_status(db: Session, f: EnquiryFilters) -> list[dict]:
    """Adds up to the total: a Converted enquiry counts as confirmed only while its student record exists."""
    per = dict(db.execute(f.apply(select(Enquiry.status, func.count()).select_from(Enquiry)).where(OPEN).group_by(Enquiry.status)).all())
    total, confirmed, _, lost = db.execute(f.apply(select(*_measures()).select_from(Enquiry))).one()
    rows = [(s, per.get(s, 0)) for s in OPEN_STATUSES] + [(NOT_INTERESTED, lost), ("Admission confirmed", confirmed)]
    rest = total - sum(n for _, n in rows)
    if rest:
        rows.append(("Admission archived", rest))
    return [{"status": s, "enquiries": n, "share": pct(n, total)} for s, n in rows]


def monthly(db: Session, f: EnquiryFilters) -> list[dict]:
    """Months are institute-local. Conversion belongs to the month the enquiry was made; "Admissions in month" counts the
    admissions whose admission date falls in the month, whenever the enquiry was made."""
    month = func.to_char(func.timezone(settings.tz.key, Enquiry.created_at), "YYYY-MM")
    made = {m: c for m, *c in db.execute(f.apply(select(month, *_measures()).select_from(Enquiry)).group_by(month))}
    adm_month = func.to_char(Student.admission_date, "YYYY-MM")
    stmt = f.apply(select(adm_month, func.count()).select_from(Enquiry).join(Student, and_(Student.enquiry_id == Enquiry.id, Student.deleted_at.is_(None))), created=False)
    if f.created_from:
        stmt = stmt.where(Student.admission_date >= f.created_from)
    if f.created_to:
        stmt = stmt.where(Student.admission_date <= f.created_to)
    admitted = dict(db.execute(stmt.group_by(adm_month)).all())
    keys = sorted({*made, *admitted})
    if not keys:
        return []
    out, (y, m), last = [], map(int, keys[0].split("-")), keys[-1]
    while (key := f"{y:04d}-{m:02d}") <= last:
        out.append({"month": date(y, m, 1).strftime("%b %Y"), "key": key} | _counts(*made.get(key, (0, 0, 0, 0))) | {"admissions": admitted.get(key, 0)})
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
    return out


def by_batch(db: Session, f: EnquiryFilters) -> list[dict]:
    rows = db.execute(f.apply(select(TimeSlot.name, Course.name, func.count()).select_from(Enquiry)
                              .join(Student, and_(Student.enquiry_id == Enquiry.id, Student.deleted_at.is_(None)))
                              .join(TimeSlot, TimeSlot.id == Student.time_slot_id).join(Course, Course.id == TimeSlot.course_id))
                      .group_by(TimeSlot.id, TimeSlot.name, Course.name).order_by(Course.name, TimeSlot.name)).all()
    return [{"batch": b, "course": c, "confirmed": n} for b, c, n in rows]


def _follow_ups(view: str):
    def build(db: Session, f: EnquiryFilters, limit: int | None = None) -> list[dict]:
        f.view = view
        rows = db.execute(_rows_stmt(f).limit(limit)).all()
        present, prefetch = _present(db)
        prefetch(rows)
        out = []
        for e in map(present, rows):
            last = e["last_follow_up"] or {}
            out.append({"code": e["code"], "student": " ".join(x for x in (e["title"], e["student_name"]) if x), "mobile": e["mobile"],
                        "parent": e["parent_mobile"], "course": e["course"]["name"] if e["course"] else "Undecided",
                        "due": e["next_follow_up_date"], "overdue_days": e["overdue_days"], "status": e["status"],
                        "staff": e["handling_staff"]["name"] if e["handling_staff"] else None,
                        "last_at": local_date(last["at"]) if last else None, "last_note": last.get("note") or e["remark"]})
        return out
    return build


FOLLOW_UP_COLS = [("code", "Enquiry ID", "text"), ("student", "Student", "text"), ("mobile", "Student mobile", "text"), ("parent", "Parent / relative", "text"),
                  ("course", "Course", "text"), ("due", "Follow-up date", "date"), ("overdue_days", "Days overdue", "days"), ("status", "Status", "text"),
                  ("staff", "Responsible", "text"), ("last_at", "Last follow-up", "date"), ("last_note", "Last remark", "text")]


@dataclass(frozen=True)
class Report:
    name: str
    cols: list[tuple[str, str, str]]  # key, label, kind: text | int | pct | date | days (a number that is not totalled)
    build: Callable[..., list[dict]]
    note: str | None = None
    view: str | None = None  # follow-up list


CONVERSION_NOTE = "Admission confirmed counts linked student records (not archived), never the status text. Conversion % = confirmed / enquiries."
REPORTS: dict[str, Report] = {
    "course": Report("Course-wise enquiries", [("course", "Course", "text"), *COUNTS, ("admitted", "Admitted to this course", "int")], by_course,
                     "Enquiries, Admission confirmed and Conversion % follow the course asked for in the enquiry. Admitted to this course counts the course "
                     "the student finally joined, which can be changed at admission. " + CONVERSION_NOTE),
    "monthly": Report("Monthly enquiries and conversion", [("month", "Month", "text"), *COUNTS, ("admissions", "Admissions in month", "int")], monthly,
                      "Conversion % follows the enquiries made in that month. Admissions in month counts admission dates, whenever the enquiry was made."),
    "status": Report("Enquiry status summary", [("status", "Status", "text"), ("enquiries", "Enquiries", "int"), ("share", "Share %", "pct")], by_status, CONVERSION_NOTE),
    "staff": Report("Staff-wise enquiries", [("staff", "Staff", "text"), *COUNTS, ("followups_done", "Follow-ups recorded", "int"),
                                             ("due_today", "Due today", "int"), ("overdue", "Overdue", "int")], by_staff,
                    "Enquiries are listed under the person now responsible. Confirming an admission makes that person responsible, so the admission is credited to them."),
    "source": Report("Enquiry source", [("source", "Source", "text"), *COUNTS], by_source, CONVERSION_NOTE),
    "batch": Report("Batch-wise admissions", [("batch", "Batch", "text"), ("course", "Course", "text"), ("confirmed", "Admission confirmed", "int")], by_batch,
                    "An enquiry has no batch. Only enquiries that became admissions appear, under the student's present batch."),
    "follow-ups-today": Report("Today's follow-ups", FOLLOW_UP_COLS, _follow_ups("follow_up_today"), view="follow_up_today"),
    "follow-ups-overdue": Report("Overdue follow-ups", FOLLOW_UP_COLS, _follow_ups("follow_up_overdue"), view="follow_up_overdue"),
}


def _get(slug: str) -> Report:
    if slug not in REPORTS:
        raise not_found("report")
    return REPORTS[slug]


def _totals(r: Report, rows: list[dict]) -> dict[str, Any]:
    if r.view:
        return {}
    t: dict[str, Any] = {k: sum(x[k] for x in rows) for k, _, kind in r.cols if kind == "int"}
    if any(k == "conversion" for k, _, _ in r.cols):
        t["conversion"] = pct(t["confirmed"], t["enquiries"])
    if any(k == "share" for k, _, _ in r.cols):
        t["share"] = 100.0 if t["enquiries"] else 0.0
    return t


def _payload(db: Session, slug: str, f: EnquiryFilters, user: CurrentUser, limit: int | None) -> dict:
    r = _get(slug)
    if r.view:
        f.view = r.view
        total = db.scalar(f.apply(select(func.count()).select_from(Enquiry))) or 0
        if limit is None and total > EXPORT_MAX_ROWS:
            raise AppError(400, "EXPORT_TOO_LARGE", f"{total} enquiries match. Narrow the filters to {EXPORT_MAX_ROWS} or fewer.")
        rows = r.build(db, f, limit)
    else:
        rows = r.build(db, f)
        total = len(rows)
    return {"slug": slug, "name": r.name, "note": r.note, "columns": [{"key": k, "label": label, "type": kind} for k, label, kind in r.cols],
            "items": rows, "totals": _totals(r, rows), "total": total, "filters": f.applied(), "generated_at": now(), "generated_by": user.full_name}


def _log(db: Session, user: CurrentUser, p: dict, kind: str) -> None:
    audit(db, user.id, "ENQUIRY_REPORT_EXPORTED", "Report", p["slug"], f"{p['name']} exported ({kind}), {len(p['items'])} rows",
          after={"filters": {k: str(v) for k, v in p["filters"].items()}, "rows": len(p["items"])})
    db.commit()


@router.get("")
def catalog(_: CurrentUser = Depends(_report_user)):
    return [{"slug": s, "name": r.name} for s, r in REPORTS.items()]


@router.get("/{slug}")
def view_report(slug: str, f: EnquiryFilters = Depends(), db: Session = Depends(get_db), user: CurrentUser = Depends(_report_user)):
    return _payload(db, slug, f, user, SCREEN_ROWS)


@router.get("/{slug}/export", dependencies=[Depends(limited("export"))])
def export_report(slug: str, f: EnquiryFilters = Depends(), db: Session = Depends(get_db), user: CurrentUser = Depends(_report_user)):
    """All rows for the PDF, which the browser draws (Marathi-safe)."""
    p = _payload(db, slug, f, user, None)
    _log(db, user, p, "PDF")
    return p


@router.get("/{slug}/export.xlsx", dependencies=[Depends(limited("export"))])
def export_report_xlsx(slug: str, f: EnquiryFilters = Depends(), db: Session = Depends(get_db), user: CurrentUser = Depends(_report_user)):
    p = _payload(db, slug, f, user, None)
    keys = [c["key"] for c in p["columns"]]
    totals = ["Total" if i == 0 else p["totals"].get(k) for i, k in enumerate(keys)] if p["totals"] else None
    wb = enquiry_workbook(db, f, user, p["name"], [c["label"] for c in p["columns"]], [[row[k] for k in keys] for row in p["items"]],
                          [36 if k == "last_note" else 26 if c["type"] == "text" else 18 for k, c in zip(keys, p["columns"])], totals, p["note"])
    _log(db, user, p, "Excel")
    return xlsx_response(wb, f"enquiry-report-{slug}-{today().isoformat()}.xlsx")
