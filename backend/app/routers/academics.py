"""Courses, course sub-types, time slots (batches) and seats per hour."""
from datetime import date, time

from fastapi import APIRouter, Depends
from pydantic import Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from ..common import In, Money, OptText, Str, apply_changes, audit, like, money, now, today
from ..course_names import COURSE_NAMES, free_code, looks_like, name_key
from ..db import get_db
from ..errors import AppError, bad, conflict, not_found
from ..models import Course, CourseSubtype, Enquiry, SeatLimit, Student, StudentCourseSubtype, TimeSlot
from ..seats import HOURS, TEMPLATES, Seats, check_move, days_key, describe, fmt_time, hour_label, lock_hours, timing  # noqa: F401 (fmt_time: used by other routers)
from ..security import CurrentUser, get_current_user, require, require_admin, require_any

router = APIRouter(tags=["academics"])
manage = require("courses.manage")
manage_slots = require_any("batches.manage", "courses.manage")


# ----------------------------------------------------------------- helpers shared with admissions


def get_course(db: Session, course_id: int) -> Course:
    c = db.get(Course, course_id)
    if c is None or c.deleted_at is not None:
        raise not_found("course")
    return c


def slot_status(s: TimeSlot, t: date) -> str:
    if s.end_date and s.end_date < t:
        return "Completed"
    if s.start_date and s.start_date > t:
        return "Upcoming"
    return "Running"


def active_count_stmt(col, value):
    return select(func.count()).where(col == value, Student.status == "Active", Student.deleted_at.is_(None))


def course_out(c: Course) -> dict:
    return {"id": c.id, "code": c.code, "name": c.name, "duration_months": int(c.duration) if (c.duration or "").isdigit() else None,
            "fee": money(c.fee), "description": c.description, "is_active": c.is_active, "created_at": c.created_at, "updated_at": c.updated_at}


def slot_out(s: TimeSlot, seats: Seats | None = None) -> dict:
    subtype = s.course_subtype
    out = {"id": s.id, "course_id": s.course_id, "course_subtype_id": s.course_subtype_id,
           "course_subtype": {"id": subtype.id, "name": subtype.name} if subtype else None,
           "name": s.name, "start_time": s.start_time.strftime("%H:%M"),
           "end_time": s.end_time.strftime("%H:%M"), "timing": timing(s.start_time, s.end_time),
           "days": s.days_of_week, "faculty": s.faculty_name, "capacity": s.capacity, "start_date": s.start_date,
           "end_date": s.end_date, "is_active": s.is_active, "status": slot_status(s, today())} | describe(s.start_time, s.end_time)
    return out | seats.batch(s) if seats else out


# ----------------------------------------------------------------- courses


class CourseIn(In):
    code: Str(32) | None = None  # Module 04: no longer asked for; generated from the name when not sent
    name: Str(160)
    duration_months: int = Field(ge=1, le=60)
    fee: Money
    description: OptText = None
    confirm_similar: bool = False  # the name looks like another course's and the user says it is a different one


class CoursePatch(In):
    code: Str(32) | None = None
    name: Str(160) | None = None
    duration_months: int | None = Field(None, ge=1, le=60)
    fee: Money | None = None
    description: OptText = None
    confirm_similar: bool = False


def _advisory_lock(db: Session, key: str) -> None:
    db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


def _check_course_name(db: Session, name: str, confirmed: bool, exclude_id: int | None = None) -> None:
    """Module 04: the same name in another spelling is refused; a name that looks mistyped needs a confirmation.
    Courses that already share a name are left alone."""
    _advisory_lock(db, "ims-course-names")
    others = [c for c in db.scalars(select(Course).where(Course.deleted_at.is_(None)).order_by(Course.name)) if c.id != exclude_id]
    same = next((c for c in others if name_key(c.name) == name_key(name)), None)
    if same:
        raise AppError(409, "COURSE_EXISTS", f"The course {same.name} already exists" + ("." if same.is_active else " (not active). Activate it instead."),
                       {"name": f"{same.name} already exists."})
    close = [c.name for c in others if looks_like(c.name, name)]
    if close and not confirmed:
        raise AppError(409, "COURSE_NAME_SIMILAR", f"This name is very close to {', '.join(close)}.", {"name": f"Very close to {', '.join(close)}."},
                       details={"similar": close})


def _course_columns(data: dict) -> dict:
    data.pop("confirm_similar", None)
    if data.get("code") is None:
        data.pop("code", None)  # never cleared: receipts, reports and the history refer to it
    else:
        data["code"] = data["code"].upper()
    if "duration_months" in data:
        data["duration"] = str(data.pop("duration_months"))
    return data


@router.get("/courses")
def list_courses(active: bool | None = None, q: str | None = None, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    assigned = active_count_stmt(Student.course_id, Course.id).scalar_subquery()
    slots = select(func.count()).where(TimeSlot.course_id == Course.id, TimeSlot.is_active.is_(True),
                                       TimeSlot.end_date.is_(None) | (TimeSlot.end_date >= today())).scalar_subquery()
    stmt = select(Course, assigned, slots, CourseSubtype).outerjoin(
        CourseSubtype, (CourseSubtype.course_id == Course.id) & CourseSubtype.is_active.is_(True)
    ).where(Course.deleted_at.is_(None)).order_by(Course.name, Course.id, CourseSubtype.name)
    if active is not None:
        stmt = stmt.where(Course.is_active.is_(active))
    if q:
        stmt = stmt.where(Course.name.ilike(like(q)) | Course.code.ilike(like(q)))
    courses = {}
    for course, students, running_slots, subtype in db.execute(stmt):
        if course.id not in courses:
            courses[course.id] = course_out(course) | {"active_students": students, "time_slots": running_slots, "subtypes": []}
        if subtype is not None:
            courses[course.id]["subtypes"].append(subtype_ref(subtype))
    return list(courses.values())


@router.post("/courses", status_code=201)
def create_course(body: CourseIn, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    _check_course_name(db, body.name, body.confirm_similar)
    data = _course_columns(body.model_dump())
    if "code" not in data:  # deleted courses keep their codes, so they count as taken
        data["code"] = free_code(body.name, set(db.scalars(select(Course.code))))
    c = Course(**data, is_active=True)
    db.add(c)
    db.flush()
    audit(db, user.id, "COURSE_CREATED", "Course", c.code, f"Course {c.code} created", after=course_out(c) | {"created_at": None, "updated_at": None})
    db.commit()
    return course_out(c)


@router.get("/courses/{course_id}")
def get_course_api(course_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    return course_out(get_course(db, course_id))


@router.patch("/courses/{course_id}")
def update_course(course_id: int, body: CoursePatch, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    c = get_course(db, course_id)
    if body.name is not None and body.name != c.name:
        _check_course_name(db, body.name, body.confirm_similar, c.id)
    before, after = apply_changes(c, _course_columns(body.model_dump(exclude_unset=True)))
    if after:
        # Fee changes never rewrite existing students: agreed_fee is copied at admission.
        audit(db, user.id, "COURSE_UPDATED", "Course", c.code, f"{c.name} updated", before, after)
    db.commit()
    return course_out(c)


def _set_active(db: Session, obj, active: bool, user: CurrentUser, action: str, entity: str, ref: str):
    if obj.is_active != active:
        obj.is_active = active
        audit(db, user.id, f"{action}_{'ACTIVATED' if active else 'DEACTIVATED'}", entity, ref, f"{entity} {ref} {'activated' if active else 'deactivated'}")
    db.commit()


@router.post("/courses/{course_id}/activate")
def activate_course(course_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    c = get_course(db, course_id)
    _set_active(db, c, True, user, "COURSE", "Course", c.code)
    return course_out(c)


@router.post("/courses/{course_id}/deactivate")
def deactivate_course(course_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    c = get_course(db, course_id)
    _set_active(db, c, False, user, "COURSE", "Course", c.code)
    return course_out(c)


@router.delete("/courses/{course_id}", status_code=204)
def delete_course(course_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    c = get_course(db, course_id)
    if db.scalar(select(func.count()).where(Student.course_id == c.id)):
        raise conflict("COURSE_IN_USE", "This course has enrolled students, so it can only be deactivated.")
    if db.scalar(select(func.count()).where(Enquiry.course_id == c.id)):  # Module 04: deleted enquiries count too, they stay in the history
        raise conflict("COURSE_IN_USE", "Enquiries were made for this course, so it can only be deactivated.")
    c.deleted_at, c.is_active = now(), False
    audit(db, user.id, "COURSE_DELETED", "Course", c.code, f"Course {c.code} deleted")
    db.commit()


# ----------------------------------------------------------------- sub-types


class SubtypeIn(In):
    name: Str(150)
    fee: Money | None = None


class SubtypePatch(SubtypeIn):
    name: Str(150) | None = None


def _subtype(db: Session, subtype_id: int) -> CourseSubtype:
    s = db.get(CourseSubtype, subtype_id)
    if s is None:
        raise not_found("course subtype")
    return s


def _check_subtype_name(db: Session, course_id: int, name: str, exclude_id: int | None = None):
    _advisory_lock(db, f"ims-subtypes:{course_id}")
    rows = db.execute(select(CourseSubtype.id, CourseSubtype.name).where(CourseSubtype.course_id == course_id)).all()
    same = next((n for i, n in rows if i != exclude_id and name_key(n) == name_key(name)), None)
    if same:
        raise AppError(409, "SUBTYPE_EXISTS", "This sub-course already exists for the course.", {"name": f"{same} already exists in this course."})


def subtype_ref(s: CourseSubtype) -> dict:
    return {"id": s.id, "name": s.name, "fee": money(s.fee) if s.fee is not None else None}


def subtype_out(s: CourseSubtype) -> dict:
    return subtype_ref(s) | {"course_id": s.course_id, "is_active": s.is_active}


@router.get("/courses/{course_id}/subtypes")
def list_subtypes(course_id: int, active: bool | None = None, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    eligible = CourseSubtype.course_id == Course.id
    if active is not None:
        eligible &= CourseSubtype.is_active.is_(active)
    stmt = select(CourseSubtype).select_from(Course).outerjoin(CourseSubtype, eligible).where(
        Course.id == course_id, Course.deleted_at.is_(None)).order_by(CourseSubtype.name)
    rows = db.scalars(stmt).all()
    if not rows:
        raise not_found("course")
    return [subtype_out(s) for s in rows if s is not None]


@router.post("/courses/{course_id}/subtypes", status_code=201)
def create_subtype(course_id: int, body: SubtypeIn, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    c = get_course(db, course_id)
    _check_subtype_name(db, c.id, body.name)
    s = CourseSubtype(course_id=c.id, name=body.name, fee=body.fee, is_active=True)
    db.add(s)
    db.flush()
    audit(db, user.id, "COURSE_SUBTYPE_CREATED", "Course", c.code, f"Sub-type {body.name} added to {c.code}", after=subtype_out(s))
    db.commit()
    return subtype_out(s)


@router.patch("/course-subtypes/{subtype_id}")
def update_subtype(subtype_id: int, body: SubtypePatch, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    s = _subtype(db, subtype_id)
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes:
        if body.name is None:
            raise bad("FIELD_REQUIRED", "Enter a sub-type name.", "name")
        if body.name != s.name:
            _check_subtype_name(db, s.course_id, body.name, s.id)
    before, after = apply_changes(s, changes)
    if after:
        audit(db, user.id, "COURSE_SUBTYPE_UPDATED", "Course Subtype", str(s.id), f"Sub-type {s.name} updated", before, after)
    db.commit()
    return subtype_out(s)


@router.post("/course-subtypes/{subtype_id}/activate")
def activate_subtype(subtype_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    s = _subtype(db, subtype_id)
    _set_active(db, s, True, user, "COURSE_SUBTYPE", "Course Subtype", str(s.id))
    return subtype_out(s)


@router.post("/course-subtypes/{subtype_id}/deactivate")
def deactivate_subtype(subtype_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(manage)):
    s = _subtype(db, subtype_id)
    _set_active(db, s, False, user, "COURSE_SUBTYPE", "Course Subtype", str(s.id))
    return subtype_out(s)


# ----------------------------------------------------------------- time slots


class SlotIn(In):
    course_id: int
    course_subtype_id: int | None = Field(None, gt=0)
    name: Str(120)
    start_time: time
    end_time: time
    days: Str(100) = "Mon – Sat"
    faculty: OptText = None
    capacity: int = Field(ge=1, le=1000)
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def _rules(self):
        if not (time(8) <= self.start_time and self.end_time <= time(22) and self.end_time > self.start_time):
            raise ValueError("Time slot must be between 8:00 AM and 10:00 PM and end after it starts")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("End date can't be before start date")
        return self


class SlotPatch(In):
    course_subtype_id: int | None = Field(None, gt=0)
    name: Str(120) | None = None
    start_time: time | None = None
    end_time: time | None = None
    days: Str(100) | None = None
    faculty: OptText = None
    capacity: int | None = Field(None, ge=1, le=1000)
    start_date: date | None = None
    end_date: date | None = None


def _check_duplicate_slot(db: Session, course_id: int, subtype_id: int | None, start: time, end: time, days: str, exclude_id: int | None = None) -> None:
    """One active batch per course, sub-course, timing and days. Batches that already repeat stay as they are."""
    _advisory_lock(db, f"ims-batches:{course_id}")
    rows = db.scalars(select(TimeSlot).where(TimeSlot.course_id == course_id, TimeSlot.is_active.is_(True), TimeSlot.course_subtype_id.is_not_distinct_from(subtype_id),
                                             TimeSlot.start_time == start, TimeSlot.end_time == end))
    same = next((r for r in rows if r.id != exclude_id and days_key(r.days_of_week) == days_key(days) and slot_status(r, today()) != "Completed"), None)
    if same:
        message = f"{same.name} already uses this course and timing. Change its capacity instead of adding a second batch."
        raise AppError(409, "TIME_SLOT_EXISTS", message, {"start_time": message})


def _slot(db: Session, slot_id: int, *, lock: bool = False) -> TimeSlot:
    s = db.get(TimeSlot, slot_id, with_for_update=lock or None)
    if s is None:
        raise not_found("time slot")
    return s


def _check_slot_assignment(db: Session, course_id: int, subtype_id: int | None) -> None:
    if subtype_id is None:
        return
    subtype = db.get(CourseSubtype, subtype_id, with_for_update={"read": True})
    if subtype is None or subtype.course_id != course_id or not subtype.is_active:
        raise bad("SUBTYPE_MISMATCH", "Choose an active sub-type of the selected course.", "course_subtype_id")


def _check_enrolled_students(db: Session, slot_id: int, subtype_id: int) -> None:
    selected_subtype = select(StudentCourseSubtype.student_id).where(
        StudentCourseSubtype.student_id == Student.id, StudentCourseSubtype.course_subtype_id == subtype_id,
    ).exists()
    incompatible = select(Student.id).where(
        Student.time_slot_id == slot_id, Student.batch_removed_at.is_(None), Student.course_subtype_id.is_distinct_from(subtype_id), ~selected_subtype,
    ).limit(1)
    if db.scalar(incompatible) is not None:
        raise AppError(409, "TIME_SLOT_SUBTYPE_IN_USE",
                       "This sub-type would exclude students assigned to this time slot.",
                       {"course_subtype_id": "Choose a sub-type shared by the assigned students or keep the slot course-wide."})


def _slot_columns(data: dict) -> dict:
    if "days" in data:
        data["days_of_week"] = data.pop("days")
    if "faculty" in data:
        data["faculty_name"] = data.pop("faculty")
    return data


@router.get("/time-slots")
def list_slots(course_id: int | None = None, active: bool | None = None, include_completed: bool = True,
               db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    stmt = (select(TimeSlot).join(TimeSlot.course).where(Course.deleted_at.is_(None)).options(joinedload(TimeSlot.course), joinedload(TimeSlot.course_subtype))
            .order_by(TimeSlot.start_time, TimeSlot.end_time, TimeSlot.name))
    if course_id:
        stmt = stmt.where(TimeSlot.course_id == course_id)
    if active is not None:
        stmt = stmt.where(TimeSlot.is_active.is_(active))
    if not include_completed:
        stmt = stmt.where(TimeSlot.end_date.is_(None) | (TimeSlot.end_date >= today()))
    seats = Seats(db)
    return [slot_out(s, seats) | {"course": {"id": s.course.id, "code": s.course.code, "name": s.course.name, "is_active": s.course.is_active}}
            for s in db.scalars(stmt)]


@router.post("/time-slots", status_code=201)
def create_slot(body: SlotIn, db: Session = Depends(get_db), user: CurrentUser = Depends(manage_slots)):
    c = get_course(db, body.course_id)
    if not c.is_active:
        raise AppError(400, "COURSE_INACTIVE", "Choose an active course.", {"course_id": "Choose an active course."})
    _check_slot_assignment(db, c.id, body.course_subtype_id)
    _check_duplicate_slot(db, c.id, body.course_subtype_id, body.start_time, body.end_time, body.days)
    s = TimeSlot(**_slot_columns(body.model_dump()), is_active=True)
    db.add(s)
    db.flush()
    audit(db, user.id, "TIME_SLOT_CREATED", "Time Slot", str(s.id), f"Time slot {s.name} added to {c.name}",
          after={"timing": timing(s.start_time, s.end_time), "days": s.days_of_week, "capacity": s.capacity})
    db.commit()
    return slot_out(s, Seats(db))


@router.get("/time-slots/{slot_id}")
def get_slot(slot_id: int, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    s = _slot(db, slot_id)
    return slot_out(s, Seats(db))


@router.patch("/time-slots/{slot_id}")
def update_slot(slot_id: int, body: SlotPatch, db: Session = Depends(get_db), user: CurrentUser = Depends(manage_slots)):
    s = _slot(db, slot_id, lock=True)
    data = _slot_columns(body.model_dump(exclude_unset=True))
    subtype_id = data.get("course_subtype_id", s.course_subtype_id)
    SlotIn(course_id=s.course_id, course_subtype_id=subtype_id, name=data.get("name", s.name), start_time=data.get("start_time", s.start_time),
           end_time=data.get("end_time", s.end_time), days=data.get("days_of_week", s.days_of_week),
           faculty=data.get("faculty_name", s.faculty_name), capacity=data.get("capacity", s.capacity),
           start_date=data.get("start_date", s.start_date), end_date=data.get("end_date", s.end_date))
    if subtype_id is not None and subtype_id != s.course_subtype_id:
        _check_slot_assignment(db, s.course_id, subtype_id)
        _check_enrolled_students(db, s.id, subtype_id)
    start, end, days = data.get("start_time", s.start_time), data.get("end_time", s.end_time), data.get("days_of_week", s.days_of_week)
    if s.is_active and (subtype_id, start, end, days_key(days)) != (s.course_subtype_id, s.start_time, s.end_time, days_key(s.days_of_week)):
        _check_duplicate_slot(db, s.course_id, subtype_id, start, end, days, s.id)
    if (start, end) != (s.start_time, s.end_time):
        check_move(db, s, start, end)
    before, after = apply_changes(s, data)
    if after:
        audit(db, user.id, "TIME_SLOT_UPDATED", "Time Slot", str(s.id), f"Time slot {s.name} updated", before, after)
    db.commit()
    return slot_out(s, Seats(db))


@router.post("/time-slots/{slot_id}/activate")
def activate_slot(slot_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(manage_slots)):
    s = _slot(db, slot_id, lock=True)
    if not s.is_active:
        _check_duplicate_slot(db, s.course_id, s.course_subtype_id, s.start_time, s.end_time, s.days_of_week, s.id)
    _set_active(db, s, True, user, "TIME_SLOT", "Time Slot", str(s.id))
    return slot_out(s)


@router.post("/time-slots/{slot_id}/deactivate")
def deactivate_slot(slot_id: int, db: Session = Depends(get_db), user: CurrentUser = Depends(manage_slots)):
    s = _slot(db, slot_id)
    _set_active(db, s, False, user, "TIME_SLOT", "Time Slot", str(s.id))
    return slot_out(s)


# ----------------------------------------------------------------- form options and seats per hour (Module 04)


@router.get("/academics/options")
def academic_options(_: CurrentUser = Depends(get_current_user)):
    return {"course_names": COURSE_NAMES, "batch_templates": TEMPLATES}


@router.get("/seats")
def seats_per_hour(course_id: int | None = None, db: Session = Depends(get_db), _: CurrentUser = Depends(get_current_user)):
    """The institute's 14 hours and the batch totals. The hours always count the students of every course (one pool of
    computers); course_id only narrows the batch and student counts. Totals add up hours, never batches."""
    if course_id is not None:
        get_course(db, course_id)
    seats = Seats(db)
    hours = [seats.hour(h) for h in HOURS]
    limited = [h for h in hours if h["seats"] is not None]
    stmt = select(TimeSlot).join(TimeSlot.course).where(Course.deleted_at.is_(None), TimeSlot.is_active.is_(True), TimeSlot.end_date.is_(None) | (TimeSlot.end_date >= today()))
    students = select(func.count(Student.id)).where(Student.status == "Active", Student.deleted_at.is_(None))
    if course_id is not None:
        stmt, students = stmt.where(TimeSlot.course_id == course_id), students.where(Student.course_id == course_id)
    batches = [describe(s.start_time, s.end_time) | seats.batch(s) for s in db.scalars(stmt)]
    return {
        "course_id": course_id, "hours": hours,
        "configured": {"hours_set": len(limited), "all_hours": len(limited) == len(hours)},  # 0 = computer capacity pending
        "totals": {"hours_set": len(limited), "seats": sum(h["seats"] for h in limited), "used": sum(h["used"] for h in limited), "left": sum(h["left"] for h in limited)},
        "batches": {"active": len(batches), "full": sum(b["is_full"] for b in batches)} | {k: sum(b["kind"] == k for b in batches) for k in ("single", "double", "custom")},
        "students": db.scalar(students),
    }


class HourSeatsIn(In):
    hour: int = Field(ge=8, le=21)
    seats: int | None = Field(ge=0, le=1000)  # null = no shared limit in this hour


class SeatsIn(In):
    hours: list[HourSeatsIn] = Field(min_length=1, max_length=14)

    @model_validator(mode="after")
    def _once(self):
        if len({h.hour for h in self.hours}) != len(self.hours):
            raise ValueError("Send each hour once")
        return self


@router.put("/seats")
def set_seats_per_hour(body: SeatsIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require_admin)):
    """The institute's computers per hour, for all courses and days together. Admin only (approved 21 Dec 2026).
    A number below the seats in use is accepted (computers do break): nobody is moved out, and the hour takes no new student."""
    lock_hours(db, [h.hour for h in body.hours])  # an admission running now finishes first, the next one sees the new number
    rows = {r.hour: r for r in db.scalars(select(SeatLimit).where(SeatLimit.course_id.is_(None)))}
    before, after = {}, {}
    for h in sorted(body.hours, key=lambda x: x.hour):
        row = rows.get(h.hour)
        old = row.seats if row else None
        if old == h.seats:
            continue
        before[hour_label(h.hour)], after[hour_label(h.hour)] = old, h.seats
        if row:
            row.seats, row.updated_by, row.updated_at = h.seats, user.id, now()
        else:
            db.add(SeatLimit(course_id=None, hour=h.hour, seats=h.seats, updated_by=user.id))
    if after:
        audit(db, user.id, "SEATS_PER_HOUR_CHANGED", "Seats", "INSTITUTE", "Computers per hour changed for the whole institute", before, after)
    db.commit()
    return seats_per_hour(None, db, user)
