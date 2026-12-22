"""Module 04: batch timings and shared seats.

A seat is used for an hour. The day has 14 of them, 8-9 AM to 9-10 PM. A single-hour batch uses one hour, a double-hour
batch two, so one student of the 8-10 batch holds one seat in 8-9 and one in 9-10. A batch with other times (from before
Module 04) uses every hour it touches.

Two limits; the smaller one decides (approved 21 Dec 2026):
  * time_slots.capacity             students in that batch
  * seat_limits, course_id NULL     the institute's computers in that hour, shared by all courses and all days. Set by the Admin.
seat_limits rows with a course_id are not used (course pools were not approved); the column stays for compatibility.
An hour without a number has its computer capacity "not set": only the batch capacity counts there, and the screens say so.

Who holds a seat: every student with status Active who is not archived, whatever is paid and whatever the batch's days,
dates or active flag. Inactive, Completed, Dropout, Left and archived students hold none; a return to Active takes a seat again
(take_seat, routers/students.py).
"""
import re
from datetime import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .errors import AppError
from .models import SeatLimit, Student, TimeSlot

HOURS = range(8, 22)


def fmt_time(v: time) -> str:
    return f"{v.hour % 12 or 12}:{v.minute:02d} {'AM' if v.hour < 12 else 'PM'}"


def timing(start: time, end: time) -> str:
    return f"{fmt_time(start)} – {fmt_time(end)}"


def hour_label(hour: int) -> str:
    return timing(time(hour), time(hour + 1))


def _templates() -> list[dict]:
    """The client's 14 single and 13 double batch names (change list, pages 9-10)."""
    out = []
    for kind, length, parts in (("single", 1, (("Morning", 8, 11), ("Afternoon", 11, 15), ("Evening", 15, 19), ("Night", 19, 22))),
                                ("double", 2, (("Morning", 8, 12), ("Afternoon", 12, 16), ("Evening", 16, 20), ("Night", 20, 21)))):
        for category, first, stop in parts:
            for no, h in enumerate(range(first, stop), 1):
                start, end = time(h), time(h + length)
                out.append({"name": f"{kind.capitalize()} - {category} Batch - {no:02d}", "kind": kind, "category": category,
                            "start_time": f"{start:%H:%M}", "end_time": f"{end:%H:%M}", "timing": timing(start, end)})
    return out


TEMPLATES = _templates()
_BY_TIME = {(t["start_time"], t["end_time"]): t for t in TEMPLATES}
_CATEGORY = {int(t["start_time"][:2]): t["category"] for t in TEMPLATES if t["kind"] == "single"}


def hours_of(start: time, end: time) -> list[int]:
    return list(range(start.hour, end.hour + (1 if end.minute or end.second else 0)))


def describe(start: time, end: time) -> dict:
    t = _BY_TIME.get((f"{start:%H:%M}", f"{end:%H:%M}"))
    return {"kind": t["kind"] if t else "custom", "category": t["category"] if t else _CATEGORY[start.hour],
            "template": t["name"] if t else None, "hours": hours_of(start, end)}


def lock_hours(db: Session, hours) -> None:
    """Held until commit. Always from the earliest hour to the latest, so two requests can't wait for each other.
    Time-slot rows are locked before this, never after it."""
    for h in sorted(set(hours)):
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"ims-seats:{h}", 0))))


class Seats:
    """Seats used and free now. Read it after lock_hours() when the answer decides something."""

    def __init__(self, db: Session, *, without: int | None = None):
        count = select(Student.time_slot_id.label("slot"), func.count().label("n")).where(Student.status == "Active", Student.deleted_at.is_(None))
        if without is not None:  # a student who is moving doesn't compete with their own old seat
            count = count.where(Student.id != without)
        count = count.group_by(Student.time_slot_id).subquery()  # counted before the join: one student, one seat per hour
        self.students: dict[int, int] = {}
        self.used: dict[int, int] = {}  # students of all courses in each hour
        self.used_by_kind: dict[tuple[int, str], int] = {}  # the same, split by single / double / custom batch (Module 05 report)
        for slot, start, end, n in db.execute(
                select(TimeSlot.id, TimeSlot.start_time, TimeSlot.end_time, count.c.n).join(count, count.c.slot == TimeSlot.id)):
            self.students[slot] = n
            kind = describe(start, end)["kind"]
            for h in hours_of(start, end):
                self.used[h] = self.used.get(h, 0) + n
                self.used_by_kind[(h, kind)] = self.used_by_kind.get((h, kind), 0) + n
        self.limits: dict[int, int] = dict(db.execute(
            select(SeatLimit.hour, SeatLimit.seats).where(SeatLimit.course_id.is_(None), SeatLimit.seats.is_not(None))).all())

    def hour(self, hour: int) -> dict:
        seats, used = self.limits.get(hour), self.used.get(hour, 0)
        return {"hour": hour, "label": hour_label(hour), "category": _CATEGORY[hour], "seats": seats, "configured": seats is not None, "used": used,
                "left": None if seats is None else max(0, seats - used), "over_by": 0 if seats is None else max(0, used - seats)}

    def left_in_hour(self, hour: int) -> int | None:
        """Free computers in this hour; None = the computer capacity of the hour is not set."""
        return self.limits[hour] - self.used.get(hour, 0) if hour in self.limits else None

    def batch(self, s: TimeSlot) -> dict:
        assigned = self.students.get(s.id, 0)
        left, hour = s.capacity - assigned, None
        hours = hours_of(s.start_time, s.end_time)
        for h in hours:
            free = self.left_in_hour(h)
            if free is not None and free < left:
                left, hour = free, h
        reason = f"No seat is free from {hour_label(hour)}." if hour is not None else "The batch has reached its own capacity."
        return {"assigned_students": assigned, "seats_left": max(0, left), "is_full": left <= 0,
                "capacity_configured": all(h in self.limits for h in hours),  # False: seats_left counts the batch capacity only
                "limited_by_hour": hour_label(hour) if hour is not None else None, "full_reason": reason if left <= 0 else None}


def take_seat(db: Session, slot: TimeSlot, *, without: int | None = None) -> None:
    """Refuse when the batch or one of its hours is full. The caller has locked the slot row and adds the student in the
    same transaction; until that commits, nobody else can take a seat in these hours."""
    lock_hours(db, hours_of(slot.start_time, slot.end_time))
    state = Seats(db, without=without).batch(slot)
    if state["is_full"]:
        message = f"{slot.name} is full. {state['full_reason']} Choose another batch."
        raise AppError(409, "BATCH_FULL", message, {"time_slot_id": message})


def check_move(db: Session, slot: TimeSlot, start: time, end: time) -> None:
    """New times for a batch that has students: the hours it moves into must have room for all of them."""
    old, new = hours_of(slot.start_time, slot.end_time), hours_of(start, end)
    lock_hours(db, old + new)
    seats = Seats(db)
    n = seats.students.get(slot.id, 0)
    for h in new:
        free = seats.left_in_hour(h)
        if n and h not in old and free is not None and free < n:
            raise AppError(409, "SEATS_NOT_AVAILABLE", f"This batch has {n} student(s), but only {max(0, free)} seat(s) are free from {hour_label(h)}.",
                           {"start_time": f"Not enough free seats from {hour_label(h)}."})


def days_key(days: str) -> str:
    """'Mon – Sat' = 'mon - sat'."""
    return re.sub(r"\s+", "", re.sub("[‐-―]", "-", days)).lower()
