"""All reports from one registry: shared filters, normalized columns, sorting, pagination, totals, summary and Excel export.

PDF and print are drawn by the browser from GET /reports/{slug}/export (all matching rows), so Marathi text is shaped
correctly; no server PDF endpoint is exposed. Module 05 added the admission, batch, computer and course reports.
"""
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from ..common import PAY_LABEL, PAY_MODES, STATUS_LABEL, STUDENT_STATUSES, ZERO, Paging, StudentStatus, audit, bounds, like, local_date, money, now, paging, today, user_names
from ..config import settings
from ..db import get_db
from ..errors import AppError, not_found
from ..ledger import fee_cols, series
from ..models import (
    AuditLog, Course, Customer, Enquiry, Expense, ExpenseCategory, FeeReceipt, Service, ServiceBill, ServiceBillAdjustment, ServiceBillItem, ServiceJob, ServiceJobEvent,
    ServiceJobItem, ServiceJobStaff, ServicePayment, Student, StudentInstallment, StudentPayment as P, TimeSlot, User,
)
from ..seats import HOURS, Seats, describe, hours_of
from ..security import CurrentUser, require
from ..ratelimit import limited
from .academics import fmt_time, slot_out
from .enquiries import ADMITTED, SOURCE_KEY, SOURCE_LABEL, SOURCE_LISTED, source_condition, source_type
from .jobs import OPEN

router = APIRouter(prefix="/reports", tags=["reports"])
EXPORT_MAX_ROWS = 10_000  # the Module 01 limit for Excel; PDF and print hold 1,000 (checked by the screen)


@dataclass
class F:
    date_from: date
    date_to: date
    course_id: int | None = None
    time_slot_id: int | None = None
    student_status: str | None = None
    student_state: str | None = None  # Module 06, with the two dates: the student list's own filters, so its export holds the same rows
    admitted_from: date | None = None
    admitted_to: date | None = None
    fee_status: str | None = None
    staff_id: int | None = None
    service_id: int | None = None
    service_category_id: int | None = None
    expense_category_id: int | None = None
    job_status: str | None = None
    payment_mode: str | None = None
    q: str | None = None
    source: str | None = None  # Module 05: enquiry source of the admission
    kind: str | None = None  # single | double | custom batch
    part: str | None = None  # Morning | Afternoon | Evening | Night
    batch_state: str | None = None  # active | inactive | ended
    seats_state: str | None = None  # free | full | over


@dataclass
class Report:
    slug: str
    name: str
    group: str
    desc: str
    cols: list[tuple[str, str, str]]  # key, label, kind: text|int|money|money_nosum|date|datetime
    build: Callable[[Session, F], list[dict]]
    filters: tuple[str, ...] = ()
    dated: bool = True  # uses date_from/date_to
    monthly: bool = False  # default range: last 12 months instead of 30 days
    perm: str | None = None  # extra permission beyond reports.view
    note: str | None = None
    summary: Callable[[Session, F, list[dict]], list[dict]] | None = None  # cards over all matching rows, never one page


def _range(f: F):
    return bounds(f.date_from, f.date_to)


def _month_label(key: str) -> str:
    y, m = map(int, key.split("-"))
    return date(y, m, 1).strftime("%b %Y")


# ----------------------------------------------------------------- students & fees


def _status_since():
    """When each student got the present status, from the audit log. Missing for a student whose status never changed."""
    return (select(AuditLog.entity_id.label("code"), func.max(AuditLog.created_at).label("at"))
            .where(AuditLog.entity_type == "Student", AuditLog.action == "STUDENT_STATUS_CHANGED").group_by(AuditLog.entity_id).subquery())


def student_list(db, f):
    since = _status_since()
    stmt = select(Student, since.c.at).outerjoin(since, since.c.code == Student.student_code).options(joinedload(Student.course), joinedload(Student.time_slot)).where(Student.deleted_at.is_(None)).order_by(Student.student_code)
    if f.course_id:
        stmt = stmt.where(Student.course_id == f.course_id)
    if f.time_slot_id:
        stmt = stmt.where(Student.time_slot_id == f.time_slot_id, Student.batch_removed_at.is_(None))
    if f.student_status:
        stmt = stmt.where(Student.status == f.student_status)
    if f.student_state:
        stmt = stmt.where(Student.status == "Active" if f.student_state == "active" else Student.status != "Active")
    if f.admitted_from:
        stmt = stmt.where(Student.admission_date >= f.admitted_from)
    if f.admitted_to:
        stmt = stmt.where(Student.admission_date <= f.admitted_to)
    if f.q:
        stmt = stmt.where(or_(Student.full_name.ilike(like(f.q)), Student.student_code.ilike(like(f.q)), Student.mobile.like(like(f.q))))
    return [{"code": s.student_code, "name": s.full_name, "mobile": s.mobile, "course": s.course.code,
             "time_slot": f"Removed (last: {s.time_slot.name})" if s.batch_removed_at else s.time_slot.name,
             "status": STATUS_LABEL.get(s.status, s.status), "status_since": at, "admission_date": s.admission_date} for s, at in db.execute(stmt)]


def _paid_by_student():
    return select(StudentInstallment.student_id.label("sid"), func.sum(StudentInstallment.paid_amount).label("paid")).group_by(StudentInstallment.student_id).subquery()


def course_wise(db, f):
    paid = _paid_by_student()
    rows = db.execute(select(Course.name, Course.code,
                             func.count(Student.id).filter(Student.status == "Active"), func.count(Student.id),
                             func.coalesce(func.sum(Student.net_fee), 0), func.coalesce(func.sum(paid.c.paid), 0))
                      .outerjoin(Student, (Student.course_id == Course.id) & Student.deleted_at.is_(None)).outerjoin(paid, paid.c.sid == Student.id)
                      .where(Course.deleted_at.is_(None)).group_by(Course.id, Course.name, Course.code).order_by(Course.name)).all()
    return [{"course": n, "code": c, "active": a, "total": t, "net_fees": nf, "collected": col, "balance": nf - col} for n, c, a, t, nf, col in rows]


def _payments(db, f, valid_only):
    start, end = _range(f)
    stmt = (select(P, Student, FeeReceipt.receipt_code).join(Student, Student.id == P.student_id).outerjoin(FeeReceipt, FeeReceipt.payment_id == P.id)
            .where(P.received_at >= start, P.received_at < end).order_by(P.received_at.desc()))
    if valid_only:
        stmt = stmt.where(P.status == "Valid")
    if f.payment_mode:
        stmt = stmt.where(P.payment_mode == f.payment_mode)
    if f.staff_id:
        stmt = stmt.where(P.collected_by == f.staff_id)
    if f.course_id:
        stmt = stmt.where(Student.course_id == f.course_id)
    rows = db.execute(stmt).all()
    return rows, user_names(db, [p.collected_by for p, *_ in rows])


def fee_collection(db, f):
    rows, names = _payments(db, f, True)
    return [{"receipt": rc, "date": p.received_at, "student_code": s.student_code, "student": s.full_name, "mode": PAY_LABEL[p.payment_mode],
             "collected_by": names.get(p.collected_by), "amount": p.amount} for p, s, rc in rows]


def pending_fee(db, f):
    t = today()
    c = fee_cols(t)
    stmt = c.join(select(Student, c.paid, c.balance, c.state, c.next_due)).options(joinedload(Student.course)).where(
        Student.status == "Active", Student.deleted_at.is_(None), c.balance > 0).order_by(c.balance.desc())
    if f.course_id:
        stmt = stmt.where(Student.course_id == f.course_id)
    if f.fee_status:
        stmt = stmt.where(c.state == f.fee_status)
    return [{"code": s.student_code, "student": s.full_name, "mobile": s.mobile, "course": s.course.code, "fee_state": state,
             "next_due": due, "net_fee": s.net_fee, "paid": paid, "balance": bal} for s, paid, bal, state, due in db.execute(stmt)]


def payment_history(db, f):
    rows, _ = _payments(db, f, False)
    return [{"receipt": rc, "date": p.received_at, "student": s.full_name, "mode": PAY_LABEL[p.payment_mode], "status": p.status,
             "amount": p.amount, "valid_amount": p.amount if p.status == "Valid" else ZERO, "reversal_reason": p.reversal_reason} for p, s, rc in rows]


def _collected(db, f, *by):
    """Valid student payments of the period, grouped. Reversed and corrected-away payments are not in it, service bills never are."""
    start, end = _range(f)
    stmt = (select(*by, func.count(), func.sum(P.amount)).select_from(P).join(Student, Student.id == P.student_id).join(Course, Course.id == Student.course_id)
            .where(P.status == "Valid", P.received_at >= start, P.received_at < end))
    if f.payment_mode:
        stmt = stmt.where(P.payment_mode == f.payment_mode)
    if f.staff_id:
        stmt = stmt.where(P.collected_by == f.staff_id)
    if f.course_id:
        stmt = stmt.where(Student.course_id == f.course_id)
    return db.execute(stmt.group_by(*by).order_by(func.sum(P.amount).desc(), *by)).all()


def collection_by_course(db, f):
    return [{"course": name, "code": code, "receipts": n, "collected": amount} for _, name, code, n, amount in _collected(db, f, Course.id, Course.name, Course.code)]


def collection_by_mode(db, f):
    return [{"mode": PAY_LABEL[mode], "receipts": n, "collected": amount} for mode, n, amount in _collected(db, f, P.payment_mode)]


def daily_collection(db, f):
    return [{"date": date.fromisoformat(d["key"]), "receipts": d["receipts"], "collected": d["fees"]} for d in reversed(series(db, f.date_from, f.date_to))]


# ----------------------------------------------------------------- finance


def expense_report(db, f):
    stmt = (select(Expense, ExpenseCategory.name).join(ExpenseCategory).where(Expense.deleted_at.is_(None), Expense.expense_date.between(f.date_from, f.date_to))
            .order_by(Expense.expense_date.desc(), Expense.id.desc()))
    if f.expense_category_id:
        stmt = stmt.where(Expense.category_id == f.expense_category_id)
    if f.payment_mode:
        stmt = stmt.where(Expense.payment_mode == f.payment_mode)
    rows = db.execute(stmt).all()
    names = user_names(db, [e.created_by for e, _ in rows])
    return [{"date": e.expense_date, "code": e.expense_code, "category": cat, "remark": e.description, "mode": PAY_LABEL[e.payment_mode],
             "added_by": names.get(e.created_by), "amount": e.amount} for e, cat in rows]


def _paid_bills(db, f):
    """Paid bills (revenue) with their cash payment, if any. A replacement bill settled from a cancelled bill's credit has
    no cash payment, or only the difference collected (QA-02); it is still listed, with the carried-over part."""
    start, end = _range(f)
    carried = (select(ServiceBillAdjustment.target_bill_id.label("bid"), func.sum(ServiceBillAdjustment.amount).label("carried"))
               .where(ServiceBillAdjustment.kind == "CARRY_OVER").group_by(ServiceBillAdjustment.target_bill_id).subquery())
    stmt = (select(ServiceBill, Customer.full_name, ServiceJob.job_code, ServicePayment.payment_mode, ServicePayment.amount, carried.c.carried)
            .join(Customer, Customer.id == ServiceBill.customer_id).join(ServiceJob, ServiceJob.id == ServiceBill.job_id)
            .outerjoin(ServicePayment, ServicePayment.bill_id == ServiceBill.id).outerjoin(carried, carried.c.bid == ServiceBill.id)
            .where(ServiceBill.status == "Paid", ServiceBill.paid_at >= start, ServiceBill.paid_at < end).order_by(ServiceBill.paid_at.desc()))
    if f.payment_mode:
        stmt = stmt.where(ServicePayment.payment_mode == f.payment_mode)
    if f.staff_id:
        stmt = stmt.where(ServiceBill.paid_by == f.staff_id)
    return db.execute(stmt).all()


def _mode_label(mode, carried) -> str:
    if carried and mode:
        return f"{PAY_LABEL[mode]} + carried over"
    return "Carried over" if carried else PAY_LABEL[mode]


def service_income(db, f):
    rows = _paid_bills(db, f)
    names = user_names(db, [b.paid_by for b, *_ in rows])
    return [{"bill": b.bill_code, "paid_on": b.paid_at, "customer": c, "job": j, "mode": _mode_label(m, carried), "paid_by": names.get(b.paid_by),
             "carried_over": carried or ZERO, "amount": b.grand_total} for b, c, j, m, _, carried in rows]


def daily_cash(db, f):
    return [{"date": date.fromisoformat(d["key"]), "fees": d["fees"], "services": d["services"], "expenses": d["expenses"], "net": d["net"]}
            for d in reversed(series(db, f.date_from, f.date_to))]


def monthly_income(db, f):
    return [{"month": _month_label(m["key"]), "fees": m["fees"], "services": m["services"], "total": m["income"]} for m in reversed(series(db, f.date_from, f.date_to, "month"))]


def pnl(db, f):
    return [{"month": _month_label(m["key"]), "income": m["income"], "expenses": m["expenses"], "net": m["net"]} for m in reversed(series(db, f.date_from, f.date_to, "month"))]


# ----------------------------------------------------------------- staff & audit


def _users(db):
    return db.execute(select(User.id, User.full_name, User.role).where(User.deleted_at.is_(None)).order_by(User.role, User.full_name)).all()


def staff_collection(db, f):
    start, end = _range(f)
    agg = dict((uid, (n, a)) for uid, n, a in db.execute(select(P.collected_by, func.count(), func.sum(P.amount)).where(
        P.status == "Valid", P.received_at >= start, P.received_at < end).group_by(P.collected_by)))
    return [{"staff": name, "role": "Admin" if role == "ADMIN" else "Staff", "receipts": agg.get(uid, (0, ZERO))[0], "collected": agg.get(uid, (0, ZERO))[1]}
            for uid, name, role in _users(db) if not f.staff_id or uid == f.staff_id]


def _audit(db, f, actions: str | None = None):
    start, end = _range(f)
    stmt = select(AuditLog).where(AuditLog.created_at >= start, AuditLog.created_at < end).order_by(AuditLog.created_at.desc())
    if f.staff_id:
        stmt = stmt.where(AuditLog.actor_id == f.staff_id)
    if actions:
        stmt = stmt.where(or_(*[AuditLog.action.like(f"%{a}%") for a in actions.split("|")]))
    rows = db.scalars(stmt).all()
    names = user_names(db, [a.actor_id for a in rows])
    return [{"when": a.created_at, "staff": names.get(a.actor_id, "System"), "action": a.action, "entity": a.entity_type, "record": a.entity_id,
             "details": a.summary, "reason": a.reason} for a in rows]


# ----------------------------------------------------------------- services


def daily_service(db, f):
    start, end = _range(f)
    received = defaultdict(int)
    for (d,) in db.execute(select(ServiceJob.service_date).where(ServiceJob.service_date.between(f.date_from, f.date_to))):
        received[d] += 1
    completed = defaultdict(int)
    for (at,) in db.execute(select(ServiceJobEvent.created_at).where(ServiceJobEvent.new_status == "Completed", ServiceJobEvent.created_at >= start, ServiceJobEvent.created_at < end)):
        completed[local_date(at)] += 1
    out = []
    for d in reversed(series(db, f.date_from, f.date_to)):
        day = date.fromisoformat(d["key"])
        out.append({"date": day, "received": received[day], "completed": completed[day], "revenue": d["services"]})
    return out


def monthly_service(db, f):
    return [{"month": _month_label(m["key"]), "bills": m["bills"], "revenue": m["services"]} for m in reversed(series(db, f.date_from, f.date_to, "month"))]


def service_revenue(db, f):
    start, end = _range(f)
    stmt = (select(ServiceBillItem.service_name_snapshot, func.count(), func.sum(ServiceBillItem.quantity), func.sum(ServiceBillItem.line_amount))
            .join(ServiceBill, ServiceBill.id == ServiceBillItem.bill_id).outerjoin(Service, Service.id == ServiceBillItem.service_id)
            .where(ServiceBill.status == "Paid", ServiceBill.paid_at >= start, ServiceBill.paid_at < end)
            .group_by(ServiceBillItem.service_name_snapshot).order_by(func.sum(ServiceBillItem.line_amount).desc()))
    if f.service_id:
        stmt = stmt.where(ServiceBillItem.service_id == f.service_id)
    if f.service_category_id:
        stmt = stmt.where(Service.category_id == f.service_category_id)
    return [{"service": n, "times_billed": c, "quantity": q, "gross_revenue": a} for n, c, q, a in db.execute(stmt)]


def customer_history(db, f):
    jobs = select(ServiceJob.customer_id.label("cid"), func.count().label("jobs"), func.max(ServiceJob.service_date).label("last")).group_by(ServiceJob.customer_id).subquery()
    paid = select(ServiceBill.customer_id.label("cid"), func.sum(ServiceBill.grand_total).label("paid")).where(ServiceBill.status == "Paid").group_by(ServiceBill.customer_id).subquery()
    stmt = (select(Customer, jobs.c.jobs, jobs.c.last, paid.c.paid).outerjoin(jobs, jobs.c.cid == Customer.id).outerjoin(paid, paid.c.cid == Customer.id)
            .where(Customer.deleted_at.is_(None)).order_by(func.coalesce(paid.c.paid, 0).desc(), Customer.full_name))
    if f.q:
        stmt = stmt.where(or_(Customer.full_name.ilike(like(f.q)), Customer.customer_code.ilike(like(f.q)), Customer.mobile.like(like(f.q))))
    return [{"code": c.customer_code, "customer": c.full_name, "mobile": c.mobile, "jobs": j or 0, "last_visit": last, "paid": p or ZERO}
            for c, j, last, p in db.execute(stmt)]


def _job_rows(db, stmt):
    jobs = db.scalars(stmt.options(selectinload(ServiceJob.items).selectinload(ServiceJobItem.service), joinedload(ServiceJob.customer))).all()
    staff = defaultdict(list)
    for jid, name in db.execute(select(ServiceJobStaff.job_id, User.full_name).join(User).where(ServiceJobStaff.job_id.in_([j.id for j in jobs]))):
        staff[jid].append(name)
    return jobs, staff


def pending_jobs(db, f):
    t = today()
    stmt = select(ServiceJob).where(ServiceJob.status.in_((f.job_status,) if f.job_status in OPEN else OPEN)).order_by(ServiceJob.service_date, ServiceJob.id)
    if f.staff_id:
        stmt = stmt.where(exists().where(ServiceJobStaff.job_id == ServiceJob.id, ServiceJobStaff.user_id == f.staff_id))
    jobs, staff = _job_rows(db, stmt)
    return [{"job": j.job_code, "customer": j.customer.full_name, "services": ", ".join(i.service.name for i in j.items), "status": j.status,
             "service_date": j.service_date, "days_open": max(0, (t - j.service_date).days), "assigned": ", ".join(staff[j.id])} for j in jobs]


def completed_jobs(db, f):
    start, end = _range(f)
    stmt = select(ServiceJob).where(ServiceJob.status == "Completed", ServiceJob.completed_at >= start, ServiceJob.completed_at < end).order_by(ServiceJob.completed_at.desc())
    if f.staff_id:
        stmt = stmt.where(exists().where(ServiceJobStaff.job_id == ServiceJob.id, ServiceJobStaff.user_id == f.staff_id))
    jobs, staff = _job_rows(db, stmt)
    return [{"job": j.job_code, "customer": j.customer.full_name, "services": ", ".join(i.service.name for i in j.items), "completed": j.completed_at,
             "assigned": ", ".join(staff[j.id])} for j in jobs]


def staff_service(db, f):
    rows = db.execute(select(ServiceJobStaff.user_id, ServiceJob.status, func.count()).join(ServiceJob).group_by(ServiceJobStaff.user_id, ServiceJob.status)).all()
    agg = defaultdict(lambda: {"open": 0, "completed": 0, "total": 0})
    for uid, status, n in rows:
        agg[uid]["total"] += n
        if status in OPEN:
            agg[uid]["open"] += n
        elif status == "Completed":
            agg[uid]["completed"] += n
    return [{"staff": name, "open": agg[uid]["open"], "completed": agg[uid]["completed"], "total": agg[uid]["total"]}
            for uid, name, _ in _users(db) if not f.staff_id or uid == f.staff_id]


def service_payment(db, f):
    """Paid bills (revenue) split by how they were paid: cash part by payment mode, carried-over credit on its own row."""
    rows = _paid_bills(db, f)
    agg = {m: [0, ZERO] for m in PAY_MODES}
    carried_row = [0, ZERO]
    for b, _, _, m, cash, carried in rows:
        if m:
            agg[m][0] += 1
            agg[m][1] += cash
        if carried:
            carried_row[0] += 1
            carried_row[1] += carried
    out = [{"mode": PAY_LABEL[m], "bills": n, "amount": a} for m, (n, a) in agg.items()]
    return out + ([{"mode": "Carried over (credit from a cancelled bill)", "bills": carried_row[0], "amount": carried_row[1]}] if carried_row[0] else [])


def cancelled_bills(db, f):
    start, end = _range(f)
    rows = db.execute(select(ServiceBill, Customer.full_name, ServiceJob.job_code).join(Customer, Customer.id == ServiceBill.customer_id)
                      .join(ServiceJob, ServiceJob.id == ServiceBill.job_id)
                      .where(ServiceBill.status == "Cancelled", ServiceBill.cancelled_at >= start, ServiceBill.cancelled_at < end)
                      .order_by(ServiceBill.cancelled_at.desc())).all()
    pays = {p.bill_id: p for p in db.scalars(select(ServicePayment).where(ServicePayment.bill_id.in_([b.id for b, *_ in rows])))}
    target = aliased(ServiceBill)
    used = defaultdict(lambda: {"CARRY_OVER": ZERO, "REFUND": ZERO})
    for pid, k, amount in db.execute(select(ServiceBillAdjustment.source_payment_id, ServiceBillAdjustment.kind, func.sum(ServiceBillAdjustment.amount))
                                     .outerjoin(target, target.id == ServiceBillAdjustment.target_bill_id)
                                     .where(ServiceBillAdjustment.source_payment_id.in_([p.id for p in pays.values()]),
                                            or_(ServiceBillAdjustment.kind == "REFUND", target.status != "Cancelled"))
                                     .group_by(ServiceBillAdjustment.source_payment_id, ServiceBillAdjustment.kind)):
        used[pid][k] += amount
    names = user_names(db, [b.cancelled_by for b, *_ in rows])
    out = []
    for b, c, j in rows:
        p = pays.get(b.id)
        u = used[p.id] if p else {"CARRY_OVER": ZERO, "REFUND": ZERO}
        out.append({"bill": b.bill_code, "customer": c, "job": j, "reason": b.cancellation_reason, "was_paid": "Yes" if p else "No",
                    "amount": b.grand_total, "paid": p.amount if p else ZERO, "carried_over": u["CARRY_OVER"], "refunded": u["REFUND"],
                    "credit_left": (p.amount - u["CARRY_OVER"] - u["REFUND"]) if p else ZERO,
                    "cancelled_by": names.get(b.cancelled_by), "cancelled_at": b.cancelled_at})
    return out


def service_adjustments(db, f):
    """QA-02: every carry-over and refund in the period (Admin actions, append-only)."""
    start, end = _range(f)
    src, dst = aliased(ServiceBill), aliased(ServiceBill)
    rows = db.execute(select(ServiceBillAdjustment, src.bill_code, dst.bill_code, Customer.full_name)
                      .join(src, src.id == ServiceBillAdjustment.source_bill_id).outerjoin(dst, dst.id == ServiceBillAdjustment.target_bill_id)
                      .join(Customer, Customer.id == src.customer_id)
                      .where(ServiceBillAdjustment.created_at >= start, ServiceBillAdjustment.created_at < end)
                      .order_by(ServiceBillAdjustment.created_at.desc())).all()
    names = user_names(db, [a.created_by for a, *_ in rows])
    return [{"at": a.created_at, "kind": "Carry-over" if a.kind == "CARRY_OVER" else "Refund", "from_bill": s, "to_bill": d or "", "customer": c,
             "mode": PAY_LABEL[a.payment_mode] if a.payment_mode else "No money moved", "amount": a.amount, "by": names.get(a.created_by),
             "reason": a.reason} for a, s, d, c in rows]


def service_profit(db, f):
    # Cost rule not confirmed (C-46): revenue only; cost and profit stay null.
    return [{"month": _month_label(m["key"]), "revenue": m["services"], "cost": None, "profit": None, "calculation_status": "pending_cost_rule"}
            for m in reversed(series(db, f.date_from, f.date_to, "month"))]


# ----------------------------------------------------------------- admissions & batches (Module 05)
# Date basis: an admission belongs to its admission_date (a local calendar date). Batch, seat and computer figures are the
# current state from app/seats.py, the same service as the Batches page and the admission form; they are never historical.

KIND_LABEL = {"single": "Single hour", "double": "Double hour", "custom": "Other timing"}
NOT_RECORDED = "Not recorded"


def _source_filter(stmt, source: str | None):
    """The enquiry list's source rule (decision N3 included), plus "Not recorded"."""
    if source == NOT_RECORDED:
        return stmt.where(SOURCE_KEY == "")
    return stmt.where(source_condition(source)) if source else stmt


def _admissions(f: F, *cols):
    """Admissions confirmed in the period, not archived, with the filters every admission report shares."""
    stmt = (select(*cols).select_from(Student).join(Enquiry, Enquiry.id == Student.enquiry_id)
            .where(Student.deleted_at.is_(None), Student.admission_date.between(f.date_from, f.date_to)))
    if f.course_id:
        stmt = stmt.where(Student.course_id == f.course_id)
    if f.time_slot_id:
        stmt = stmt.where(Student.time_slot_id == f.time_slot_id)
    if f.student_status:
        stmt = stmt.where(Student.status == f.student_status)
    if f.staff_id:
        stmt = stmt.where(Student.created_by == f.staff_id)
    if f.q:
        stmt = stmt.where(or_(Student.full_name.ilike(like(f.q)), Student.student_code.ilike(like(f.q)), Student.mobile.like(like(f.q)),
                              Enquiry.enquiry_code.ilike(like(f.q))))
    return _source_filter(stmt, f.source)


def admissions(db, f):
    interested, admitted = aliased(Course), aliased(Course)
    stmt = (_admissions(f, Student, Enquiry.enquiry_code, Enquiry.course_id, Enquiry.reference, interested.name, admitted.name, TimeSlot, User.full_name)
            .outerjoin(interested, interested.id == Enquiry.course_id).join(admitted, admitted.id == Student.course_id)
            .join(TimeSlot, TimeSlot.id == Student.time_slot_id).outerjoin(User, User.id == Student.created_by)
            .options(selectinload(Student.subtypes)).order_by(Student.admission_date.desc(), Student.student_code.desc()))
    return [{"code": s.student_code, "name": s.full_name, "admission_date": s.admission_date, "enquiry": eq,
             "interested": wanted or "Undecided", "admitted": got, "changed": "Yes" if wanted_id != s.course_id else "No",
             "sub_courses": ", ".join(x.name for x in s.subtypes), "batch": slot.name, "timing": f"{fmt_time(slot.start_time)} – {fmt_time(slot.end_time)}",
             "duration": KIND_LABEL[describe(slot.start_time, slot.end_time)["kind"]], "qualification": s.education_qualification,
             "status": STATUS_LABEL.get(s.status, s.status), "source": (ref or "").strip() or NOT_RECORDED, "confirmed_by": by or NOT_RECORDED}
            for s, eq, wanted_id, ref, wanted, got, slot, by in db.execute(stmt)]


def _admission_summary(db, f, rows):
    return [{"label": "Admissions", "value": len(rows)}, {"label": "Courses", "value": len({r["admitted"] for r in rows})},
            {"label": "Batches", "value": len({r["batch"] for r in rows})},
            {"label": "Course changed at admission", "value": sum(r["changed"] == "Yes" for r in rows)}]


def _count_summary(key: str, label: str):
    def summary(db, f, rows):
        return [{"label": label, "value": sum(r[key] for r in rows)}, {"label": "Rows", "value": len(rows)}]
    return summary


def admissions_by_course(db, f):
    admitted = aliased(Course)
    n = func.count()
    stmt = (_admissions(f, admitted.name, n, *(func.count().filter(Student.status == s) for s in STUDENT_STATUSES),
                        func.count().filter(Enquiry.course_id.is_distinct_from(Student.course_id)))
            .join(admitted, admitted.id == Student.course_id).group_by(admitted.id, admitted.name).order_by(n.desc(), admitted.name))
    return [{"course": c, "admissions": total, **{x.lower(): k for x, k in zip(STUDENT_STATUSES, each)}, "changed_in": moved}
            for c, total, *each, moved in db.execute(stmt)]


def admissions_by_batch(db, f):
    seats = Seats(db)
    n = func.count()
    stmt = (_admissions(f, TimeSlot, Course.name, n).join(TimeSlot, TimeSlot.id == Student.time_slot_id).join(Course, Course.id == TimeSlot.course_id)
            .group_by(TimeSlot.id, Course.id, Course.name).order_by(TimeSlot.start_time, TimeSlot.end_time, TimeSlot.name))
    return [{"batch": s.name, "course": c, "timing": f"{fmt_time(s.start_time)} – {fmt_time(s.end_time)}",
             "duration": KIND_LABEL[describe(s.start_time, s.end_time)["kind"]], "admissions": k, "seat_holders_now": seats.students.get(s.id, 0)}
            for s, c, k in db.execute(stmt)]


def admissions_by_source(db, f):
    """Grouped as in the enquiry source report (decision N3): case and spacing ignored, listed and typed sources apart."""
    rows = db.execute(_admissions(f, SOURCE_LISTED, SOURCE_KEY, func.mode().within_group(SOURCE_LABEL), func.count(func.distinct(SOURCE_LABEL)), func.count(),
                                  func.count().filter(Student.status == "Active")).group_by(SOURCE_LISTED, SOURCE_KEY)).all()
    out = [{"source": label or NOT_RECORDED, "type": source_type(listed, key), "variants": v, "admissions": k, "active": a} for listed, key, label, v, k, a in rows]
    return sorted(out, key=lambda r: (-r["admissions"], r["source"], r["type"]))


def admissions_by_staff(db, f):
    n = func.count()
    rows = db.execute(_admissions(f, User.full_name, n, func.count(func.distinct(Student.course_id))).outerjoin(User, User.id == Student.created_by)
                      .group_by(User.id, User.full_name).order_by(n.desc(), User.full_name)).all()
    return [{"staff": name or NOT_RECORDED, "admissions": k, "courses": c} for name, k, c in rows]


def student_status(db, f):
    stmt = select(Student.status, Student.deleted_at.is_not(None), func.count()).group_by(Student.status, Student.deleted_at.is_not(None))
    if f.course_id:
        stmt = stmt.where(Student.course_id == f.course_id)
    if f.time_slot_id:
        stmt = stmt.where(Student.time_slot_id == f.time_slot_id, Student.batch_removed_at.is_(None))
    counts = defaultdict(int)
    for status, archived, k in db.execute(stmt):
        counts["Archived" if archived else status] += k
    total = sum(counts.values())
    names = STATUS_LABEL | {"Active": "Active (holds a seat)", "Archived": "Archived (deleted history)"}
    return [{"status": names.get(s, s), "students": counts[s], "share": round(100 * counts[s] / total, 1) if total else 0.0} for s in (*STUDENT_STATUSES, "Archived")]


def _by_status(f, *cols):
    """Students who are not archived, counted per status now."""
    stmt = select(*cols, func.count(), *(func.count().filter(Student.status == s) for s in STUDENT_STATUSES)).select_from(Student).where(Student.deleted_at.is_(None))
    return stmt.where(Student.course_id == f.course_id) if f.course_id else stmt


def lifecycle_by_course(db, f):
    stmt = _by_status(f, Course.name).join(Course, Course.id == Student.course_id).group_by(Course.id, Course.name).order_by(Course.name)
    return [{"course": c, "students": n, **{x.lower(): k for x, k in zip(STUDENT_STATUSES, each)}} for c, n, *each in db.execute(stmt)]


def lifecycle_by_batch(db, f):
    stmt = (_by_status(f, TimeSlot, Course.name).join(TimeSlot, TimeSlot.id == Student.time_slot_id).join(Course, Course.id == TimeSlot.course_id)
            .where(Student.batch_removed_at.is_(None))
            .group_by(TimeSlot.id, Course.id, Course.name).order_by(TimeSlot.start_time, TimeSlot.end_time, TimeSlot.name, TimeSlot.id))
    return [{"batch": s.name, "course": c, "timing": f"{fmt_time(s.start_time)} – {fmt_time(s.end_time)}", "students": n,
             **{x.lower(): k for x, k in zip(STUDENT_STATUSES, each)}} for s, c, n, *each in db.execute(stmt)]


def batch_wise(db, f):
    """Every batch with its current students and free seats: slot_out() and Seats are the Batches page's own numbers."""
    seats = Seats(db)  # the same numbers as the batch screen and the admission form
    registered = dict(db.execute(select(Student.time_slot_id, func.count()).where(Student.deleted_at.is_(None), Student.batch_removed_at.is_(None)).group_by(Student.time_slot_id)).all())
    stmt = (select(TimeSlot).join(TimeSlot.course).where(Course.deleted_at.is_(None)).options(joinedload(TimeSlot.course), joinedload(TimeSlot.course_subtype))
            .order_by(TimeSlot.start_time, TimeSlot.end_time, TimeSlot.name))
    if f.course_id:
        stmt = stmt.where(TimeSlot.course_id == f.course_id)
    out = []
    for s in db.scalars(stmt):
        b = slot_out(s, seats)
        over = b["assigned_students"] > s.capacity or any(seats.hour(h)["over_by"] for h in b["hours"])
        ended = b["status"] == "Completed"
        if ((f.kind and b["kind"] != f.kind) or (f.part and b["category"] != f.part)
                or (f.batch_state == "active" and (not s.is_active or ended)) or (f.batch_state == "inactive" and s.is_active)
                or (f.batch_state == "ended" and not ended) or (f.seats_state == "free" and b["is_full"])
                or (f.seats_state == "full" and not b["is_full"]) or (f.seats_state == "over" and not over)
                or (f.q and f.q.lower() not in f"{s.name} {s.course.name} {s.faculty_name or ''}".lower())):
            continue
        out.append({"time_slot": s.name, "course": s.course.name, "timing": b["timing"], "start": fmt_time(s.start_time), "end": fmt_time(s.end_time),
                    "duration": KIND_LABEL[b["kind"]], "part": b["category"], "days": s.days_of_week, "faculty": s.faculty_name,
                    "active": "Ended" if ended else "Active" if s.is_active else "Inactive", "registered": registered.get(s.id, 0),
                    "assigned": b["assigned_students"], "capacity": s.capacity, "seats_left": b["seats_left"],
                    "computers": "Set" if b["capacity_configured"] else "Pending",
                    "seat_status": "Over capacity" if over else "Full" if b["is_full"] else "Free"})
    return out


def _batch_summary(db, f, rows):
    return [{"label": "Batches", "value": len(rows)}, {"label": "Full", "value": sum(r["seat_status"] != "Free" for r in rows)},
            {"label": "Over capacity", "value": sum(r["seat_status"] == "Over capacity" for r in rows)},
            {"label": "Computer capacity pending", "value": sum(r["computers"] == "Pending" for r in rows)}]


def computer_utilization(db, f):
    """The 14 hours, now. Computers are one pool for every course and day; a course filter only adds that course's share."""
    seats = Seats(db)
    share: dict[int, int] = defaultdict(int)
    if f.course_id:
        for start, end, k in db.execute(select(TimeSlot.start_time, TimeSlot.end_time, func.count()).join(Student, Student.time_slot_id == TimeSlot.id)
                                        .where(Student.status == "Active", Student.deleted_at.is_(None), Student.course_id == f.course_id)
                                        .group_by(TimeSlot.id, TimeSlot.start_time, TimeSlot.end_time)):
            for h in hours_of(start, end):
                share[h] += k
    out = []
    for h in HOURS:
        x = seats.hour(h)
        used, computers = x["used"], x["seats"]
        if computers is None:
            status, pct_used = "Computer capacity pending", None
        elif x["over_by"]:
            status, pct_used = f"Over capacity by {x['over_by']}", round(100 * used / computers, 1) if computers else None
        elif not x["left"]:
            status, pct_used = "Full", round(100 * used / computers, 1) if computers else None
        else:
            status, pct_used = "Available", round(100 * used / computers, 1)
        out.append({"hour": x["label"], "computers": computers, "single": seats.used_by_kind.get((h, "single"), 0),
                    "double": seats.used_by_kind.get((h, "double"), 0), "other": seats.used_by_kind.get((h, "custom"), 0), "occupied": used,
                    "available": x["left"], "utilization": pct_used, "status": status, "course_share": share[h] if f.course_id else None})
    return out


def _utilization_summary(db, f, rows):
    seats = Seats(db)
    set_hours = [r for r in rows if r["computers"] is not None]
    peak = max(rows, key=lambda r: r["occupied"])
    return [{"label": "Hours with computers set", "value": f"{len(set_hours)} of {len(rows)}",
             "hint": "Computer capacity pending" if len(set_hours) < len(rows) else "All hours set"},
            {"label": "Full or over-capacity hours", "value": sum(r["status"] != "Available" for r in set_hours)},
            {"label": "Students holding a seat", "value": sum(seats.students.values()), "hint": "Active students, each counted once"},
            {"label": "Student-hours in use", "value": sum(r["occupied"] for r in rows), "hint": "A double-hour student counts in two hours; not a number of students"},
            {"label": "Busiest hour", "value": peak["hour"] if peak["occupied"] else "—", "hint": f"{peak['occupied']} students" if peak["occupied"] else ""}]


def course_performance(db, f):
    """Enquiry cohort: enquiries made in the period, converted if they have a linked, not archived admission (any date up to
    now). Admission activity: admissions dated in the period, whenever the enquiry was made. Current: active students, batches."""
    start, end = _range(f)
    enq = {cid: (k, conv) for cid, k, conv in db.execute(
        select(Enquiry.course_id, func.count(), func.count().filter(ADMITTED)).where(Enquiry.deleted_at.is_(None), Enquiry.created_at >= start,
                                                                                     Enquiry.created_at < end).group_by(Enquiry.course_id))}
    adm = {cid: (k, moved) for cid, k, moved in db.execute(
        select(Student.course_id, func.count(), func.count().filter(Enquiry.course_id.is_distinct_from(Student.course_id))).join(Enquiry, Enquiry.id == Student.enquiry_id)
        .where(Student.deleted_at.is_(None), Student.admission_date.between(f.date_from, f.date_to)).group_by(Student.course_id))}
    active = dict(db.execute(select(Student.course_id, func.count()).where(Student.status == "Active", Student.deleted_at.is_(None)).group_by(Student.course_id)).all())
    batches = dict(db.execute(select(TimeSlot.course_id, func.count()).where(TimeSlot.is_active.is_(True), TimeSlot.end_date.is_(None) | (TimeSlot.end_date >= today()))
                              .group_by(TimeSlot.course_id)).all())
    courses = [(c.id, c.name) for c in db.scalars(select(Course).where(Course.deleted_at.is_(None)).order_by(Course.name))] + [(None, "Undecided")]
    out = []
    for cid, name in courses:
        if f.course_id and cid != f.course_id:
            continue
        (k, conv), (a, moved) = enq.get(cid, (0, 0)), adm.get(cid, (0, 0))
        if cid is None and not k:
            continue
        out.append({"course": name, "enquiries": k, "converted": conv, "conversion": round(100 * conv / k, 1) if k else None,
                    "admissions": a, "changed_in": moved, "active_students": active.get(cid, 0) if cid else None, "active_batches": batches.get(cid, 0) if cid else None})
    return out


def _course_summary(db, f, rows):
    k, conv = sum(r["enquiries"] for r in rows), sum(r["converted"] for r in rows)
    return [{"label": "Enquiries in period", "value": k}, {"label": "Converted", "value": conv},
            {"label": "Conversion %", "value": f"{round(100 * conv / k, 1)}%" if k else "Not applicable", "hint": "Converted / enquiries of the period"},
            {"label": "Admissions in period", "value": sum(r["admissions"] for r in rows), "hint": "By admission date"}]


# ----------------------------------------------------------------- registry

T, I, M, N, D, DT, PC = "text", "int", "money", "money_nosum", "date", "datetime", "pct"
ADM_FILTERS = ("course_id", "time_slot_id", "student_status", "staff_id", "source", "q")
CURRENT = "Current figures at the time the report is generated, not history."
STATUS_COLS = [("active", "Active", I), ("inactive", "Inactive", I), ("completed", "Completed", I), ("dropout", "Dropout", I), ("left", "Left (legacy)", I)]
LEFT_NOTE = "Left (legacy): students marked Left before Inactive and Dropout existed. They are counted apart and not mapped to either."
REPORTS = {r.slug: r for r in [
    Report("admissions", "Admissions", "Admissions & batches", "Every admission in the period: enquiry course, admitted course, batch, source and who confirmed it",
           [("code", "Student ID", T), ("name", "Name", T), ("admission_date", "Admitted", D), ("enquiry", "Enquiry ID", T), ("interested", "Interested course", T),
            ("admitted", "Admitted course", T), ("changed", "Course changed", T), ("sub_courses", "Sub-courses", T), ("batch", "Batch", T),
            ("timing", "Timing", T), ("duration", "Duration", T), ("qualification", "Qualification", T), ("status", "Status", T),
            ("source", "Enquiry source", T), ("confirmed_by", "Admission confirmed by", T)], admissions, ADM_FILTERS, perm="students.view",
           summary=_admission_summary, note="Dated by admission date. Interested course is the enquiry's, never changed; Admitted course is the student's."),
    Report("admissions-course", "Course-wise admissions", "Admissions & batches", "Admissions in the period per admitted course, with today's status",
           [("course", "Admitted course", T), ("admissions", "Admissions", I), *((k, f"{label} now", kind) for k, label, kind in STATUS_COLS),
            ("changed_in", "Enquiry was for another course", I)], admissions_by_course, ADM_FILTERS, perm="students.view",
           summary=_count_summary("admissions", "Admissions"), note="Uses the course the student was admitted to. Status columns show each student's status today. " + LEFT_NOTE),
    Report("admissions-batch", "Batch-wise admissions", "Admissions & batches", "Admissions in the period per batch, next to the batch's students now",
           [("batch", "Batch", T), ("course", "Course", T), ("timing", "Timing", T), ("duration", "Duration", T), ("admissions", "Admissions in period", I),
            ("seat_holders_now", "Active students now", I)], admissions_by_batch, ADM_FILTERS, perm="students.view",
           summary=_count_summary("admissions", "Admissions"),
           note="Admissions in period counts admission dates. Active students now is the current occupancy, whatever the admission date."),
    Report("admissions-source", "Source-wise admissions", "Admissions & batches", "Admissions in the period by the enquiry's source",
           [("source", "Enquiry source", T), ("type", "Type", T), ("variants", "Spellings grouped", I), ("admissions", "Admissions", I), ("active", "Active now", I)],
           admissions_by_source, ADM_FILTERS, perm="students.view", summary=_count_summary("admissions", "Admissions"),
           note="The source recorded on the enquiry. Typed sources that differ only in capital letters or spaces are counted together (decision N3), "
                "shown as their most used spelling; listed and typed sources are never merged. Not recorded: the enquiry has none."),
    Report("admissions-staff", "Staff-wise admissions", "Admissions & batches", "Admissions in the period by the person who confirmed them",
           [("staff", "Admission confirmed by", T), ("admissions", "Admissions (conversion credit)", I), ("courses", "Courses", I)], admissions_by_staff,
           ADM_FILTERS, perm="students.view", summary=_count_summary("admissions", "Admissions"),
           note="The person who confirmed the admission, as recorded, gets the conversion credit (decision N1). Who created or followed up the enquiry "
                "is in the staff-wise enquiry report. Not recorded: an older admission without the person."),
    Report("student-status", "Student status", "Admissions & batches", "Students by their status now",
           [("status", "Status", T), ("students", "Students", I), ("share", "Share", PC)], student_status, ("course_id", "time_slot_id"), dated=False,
           perm="students.view", summary=_count_summary("students", "Students"),
           note="Only Active students hold a seat. Paying fees, or the end of a course, never changes a status. " + LEFT_NOTE),
    Report("lifecycle-course", "Course-wise student status", "Admissions & batches", "Students of each course by their status now",
           [("course", "Course", T), ("students", "Students", I), *STATUS_COLS], lifecycle_by_course, ("course_id",), dated=False, perm="students.view",
           summary=_count_summary("students", "Students"), note="Archived students are not counted. " + LEFT_NOTE + " " + CURRENT),
    Report("lifecycle-batch", "Batch-wise student status", "Admissions & batches", "Students of each batch by their status now",
           [("batch", "Batch", T), ("course", "Course", T), ("timing", "Timing", T), ("students", "Students", I), *STATUS_COLS], lifecycle_by_batch, ("course_id",),
           dated=False, perm="students.view", summary=_count_summary("students", "Students"),
           note="Only the Active students hold a seat. Archived students and students removed from the batch are not counted. " + LEFT_NOTE + " " + CURRENT),
    Report("batch-wise", "Batch report", "Admissions & batches", "Every batch: timing, students, capacity and free seats now",
           [("time_slot", "Batch", T), ("course", "Course", T), ("timing", "Timing", T), ("duration", "Duration", T), ("part", "Time of day", T),
            ("days", "Days", T), ("faculty", "Faculty", T), ("active", "State", T), ("registered", "Registered students", I),
            ("assigned", "Holding a seat", I), ("capacity", "Batch capacity", I), ("seats_left", "Free seats", I), ("computers", "Computer capacity", T),
            ("seat_status", "Seats", T)], batch_wise, ("course_id", "kind", "part", "batch_state", "seats_state", "q"), dated=False, summary=_batch_summary,
           note="Free seats are the fewest left in any hour of the batch, within its own capacity, counting every course and day. Registered: all students "
                "of the batch who are not archived or removed from it; holding a seat: the Active ones. " + CURRENT),
    Report("computer-utilization", "Computer utilization by hour", "Admissions & batches", "The 14 hours, 8 AM to 10 PM: computers, students and free computers now",
           [("hour", "Hour", T), ("computers", "Computers", I), ("single", "Single-hour students", I), ("double", "Double-hour students", I),
            ("other", "Other timings", I), ("occupied", "Occupied", I), ("available", "Available", I), ("utilization", "Utilization", PC),
            ("status", "Status", T), ("course_share", "Of which: selected course", I)], computer_utilization, ("course_id",), dated=False,
           summary=_utilization_summary,
           note="One pool of computers for every course and day. Choosing a course never changes the hours; it only fills the last column. "
                "Utilization = occupied / computers. Without a number of computers the hour shows Computer capacity pending. " + CURRENT),
    Report("course-performance", "Course performance", "Admissions & batches", "Enquiries, conversions and admissions per course",
           [("course", "Course", T), ("enquiries", "Enquiries in period", I), ("converted", "Of these converted", I), ("conversion", "Conversion", PC),
            ("admissions", "Admissions in period", I), ("changed_in", "Admitted from another interest", I), ("active_students", "Active students now", I),
            ("active_batches", "Active batches now", I)], course_performance, ("course_id",), summary=_course_summary,
           note="Enquiries are dated by enquiry date and counted under the course asked for; converted = they have a linked admission today. "
                "Admissions are dated by admission date and counted under the admitted course. The two need not match. No fee figures."),
    Report("student-list", "Student list", "Students & fees", "All students with course, time slot and status",
           [("code", "Student ID", T), ("name", "Name", T), ("mobile", "Mobile", T), ("course", "Course", T), ("time_slot", "Batch / Time slot", T),
            ("status", "Status", T), ("status_since", "Status changed on", DT), ("admission_date", "Admitted", D)], student_list,
           ("course_id", "time_slot_id", "student_status", "student_state", "admitted_from", "admitted_to", "q"), dated=False,
           note="Status changed on is empty when the status never changed since the admission. " + LEFT_NOTE),
    Report("course-wise", "Course-wise students", "Students & fees", "Enrolment and fee totals per course",
           [("course", "Course", T), ("code", "Code", T), ("active", "Active", I), ("total", "Total", I), ("net_fees", "Net fees", M),
            ("collected", "Collected", M), ("balance", "Balance", M)], course_wise, dated=False),
    Report("fee-collection", "Fee collection", "Students & fees", "Valid (non-reversed) payments in the period",
           [("receipt", "Receipt", T), ("date", "Date", DT), ("student_code", "Student ID", T), ("student", "Student", T), ("mode", "Mode", T),
            ("collected_by", "Collected by", T), ("amount", "Amount", M)], fee_collection, ("payment_mode", "staff_id", "course_id")),
    Report("fee-by-course", "Course-wise fee collection", "Students & fees", "Student fees received in the period per course",
           [("course", "Course", T), ("code", "Code", T), ("receipts", "Receipts", I), ("collected", "Collected", M)], collection_by_course,
           ("payment_mode", "staff_id", "course_id"), note="Student fees only, by payment date. Cancelled payments and service bills are not included."),
    Report("fee-by-mode", "Mode-wise fee collection", "Students & fees", "Student fees received in the period per payment mode",
           [("mode", "Payment mode", T), ("receipts", "Receipts", I), ("collected", "Collected", M)], collection_by_mode,
           ("payment_mode", "staff_id", "course_id"), note="Student fees only, by payment date. Cancelled payments and service bills are not included."),
    Report("pending-fee", "Pending fee", "Students & fees", "Active students with an outstanding balance",
           [("code", "Student ID", T), ("student", "Student", T), ("mobile", "Mobile", T), ("course", "Course", T), ("fee_state", "Fee state", T),
            ("next_due", "Next due", D), ("net_fee", "Net fee", M), ("paid", "Paid", M), ("balance", "Balance", M)], pending_fee, ("course_id", "fee_status"), dated=False,
           note="Active students only. The balance of an Inactive, Completed, Dropout or Left student stays in the student's profile."),
    Report("payment-history", "Payment history", "Students & fees", "Every payment including reversals",
           [("receipt", "Receipt", T), ("date", "Date", DT), ("student", "Student", T), ("mode", "Mode", T), ("status", "Status", T),
            ("amount", "Amount", N), ("valid_amount", "Valid amount", M), ("reversal_reason", "Reversal reason", T)], payment_history, ("payment_mode", "staff_id", "course_id")),
    Report("daily-collection", "Daily collection", "Finance", "Day-by-day student fee totals",
           [("date", "Date", D), ("receipts", "Receipts", I), ("collected", "Collected", M)], daily_collection),
    Report("expense", "Expense report", "Finance", "Expenses with category and mode",
           [("date", "Date", D), ("code", "Expense ID", T), ("category", "Category", T), ("remark", "Remark", T), ("mode", "Mode", T),
            ("added_by", "Added by", T), ("amount", "Amount", M)], expense_report, ("expense_category_id", "payment_mode")),
    Report("service-income", "Service income", "Finance", "Paid, non-cancelled service bills in the period",
           [("bill", "Bill", T), ("paid_on", "Paid on", DT), ("customer", "Customer", T), ("job", "Job", T), ("mode", "Mode", T),
            ("paid_by", "Received by", T), ("carried_over", "Carried over", M), ("amount", "Amount", M)], service_income, ("payment_mode", "staff_id")),
    Report("daily-cash", "Daily cash", "Finance", "Fees + paid services - expenses per day",
           [("date", "Date", D), ("fees", "Fees", M), ("services", "Services", M), ("expenses", "Expenses", M), ("net", "Net", M)], daily_cash),
    Report("monthly-income", "Monthly income", "Finance", "Fee and service income by month",
           [("month", "Month", T), ("fees", "Fees", M), ("services", "Services", M), ("total", "Total", M)], monthly_income, monthly=True),
    Report("pnl", "Profit & loss", "Finance", "Income, expenses and net by month",
           [("month", "Month", T), ("income", "Income", M), ("expenses", "Expenses", M), ("net", "Net", M)], pnl, monthly=True),
    Report("staff-collection", "Staff-wise collection", "Staff & audit", "Fee receipts and totals by collecting staff",
           [("staff", "Staff", T), ("role", "Role", T), ("receipts", "Receipts", I), ("collected", "Collected", M)], staff_collection, ("staff_id",)),
    Report("staff-activity", "Staff activity", "Staff & audit", "Actions recorded in the audit log",
           [("when", "When", DT), ("staff", "Staff", T), ("action", "Action", T), ("entity", "Entity", T), ("record", "Record", T), ("details", "Details", T)],
           lambda db, f: _audit(db, f), ("staff_id",), perm="audit.view"),
    Report("deleted-records", "Deleted records", "Staff & audit", "Deletions, reversals, cancellations and archives",
           [("when", "When", DT), ("staff", "Staff", T), ("action", "Action", T), ("entity", "Entity", T), ("record", "Record", T),
            ("details", "Details", T), ("reason", "Reason", T)], lambda db, f: _audit(db, f, "DELETED|REVERSED|CANCELLED|ARCHIVED"), ("staff_id",), perm="audit.view"),
    Report("daily-service", "Daily service", "Services", "Jobs received and completed, and service revenue per day",
           [("date", "Date", D), ("received", "Received", I), ("completed", "Completed", I), ("revenue", "Revenue", M)], daily_service),
    Report("monthly-service", "Monthly service", "Services", "Valid service revenue by month",
           [("month", "Month", T), ("bills", "Paid bills", I), ("revenue", "Revenue", M)], monthly_service, monthly=True),
    Report("service-revenue", "Service-wise revenue", "Services", "Gross item revenue (quantity x rate) per service",
           [("service", "Service", T), ("times_billed", "Times billed", I), ("quantity", "Quantity", I), ("gross_revenue", "Gross revenue", M)],
           service_revenue, ("service_id", "service_category_id"), note="Gross item revenue; bill-level discounts are not allocated to items."),
    Report("customer-history", "Customer-wise service history", "Services", "Jobs and paid bill totals per customer",
           [("code", "Customer ID", T), ("customer", "Customer", T), ("mobile", "Mobile", T), ("jobs", "Jobs", I), ("last_visit", "Last visit", D),
            ("paid", "Paid", M)], customer_history, ("q",), dated=False),
    Report("pending-jobs", "Pending service jobs", "Services", "Open jobs, oldest first",
           [("job", "Job", T), ("customer", "Customer", T), ("services", "Services", T), ("status", "Status", T), ("service_date", "Service date", D),
            ("days_open", "Days open", I), ("assigned", "Assigned", T)], pending_jobs, ("staff_id", "job_status"), dated=False),
    Report("completed-jobs", "Completed service jobs", "Services", "Jobs completed in the period",
           [("job", "Job", T), ("customer", "Customer", T), ("services", "Services", T), ("completed", "Completed", DT), ("assigned", "Assigned", T)],
           completed_jobs, ("staff_id",)),
    Report("staff-service", "Staff-wise service", "Services", "Open, completed and total assigned jobs per staff",
           [("staff", "Staff", T), ("open", "Open", I), ("completed", "Completed", I), ("total", "Total", I)], staff_service, ("staff_id",), dated=False),
    Report("service-payment", "Service payment", "Services", "Paid bills by payment mode",
           [("mode", "Mode", T), ("bills", "Bills", I), ("amount", "Amount", M)], service_payment),
    Report("cancelled-bills", "Cancelled service bills", "Services", "Cancelled bills with reasons",
           [("bill", "Bill", T), ("customer", "Customer", T), ("job", "Job", T), ("reason", "Reason", T), ("was_paid", "Was paid", T),
            ("amount", "Amount", M), ("paid", "Paid", M), ("carried_over", "Carried over", M), ("refunded", "Refunded", M),
            ("credit_left", "Credit left", M), ("cancelled_by", "Cancelled by", T), ("cancelled_at", "Cancelled at", DT)], cancelled_bills),
    Report("service-adjustments", "Carry-overs & refunds", "Services", "Admin carry-overs of cancelled-bill payments and actual refunds",
           [("at", "When", DT), ("kind", "Type", T), ("from_bill", "From bill", T), ("to_bill", "To bill", T), ("customer", "Customer", T),
            ("mode", "Refund mode", T), ("amount", "Amount", M), ("by", "By", T), ("reason", "Reason", T)], service_adjustments,
           perm="service_bill.cancel"),  # Admin-only permission: the adjustment history is the Admin's
    Report("service-profit", "Service profit", "Services", "Revenue less service cost (cost rule pending)",
           [("month", "Month", T), ("revenue", "Revenue", M), ("cost", "Cost", N), ("profit", "Profit", N), ("calculation_status", "Status", T)],
           service_profit, monthly=True, note="Service cost rule is pending (C-46); cost and profit are not calculated."),
]}


def _filters(r: Report, date_from, date_to, **kw) -> F:
    t = today()
    if r.monthly:
        default_from = (t.replace(day=1) - timedelta(days=330)).replace(day=1)
    else:
        default_from = t - timedelta(days=29)
    f = F(date_from=date_from or default_from, date_to=date_to or t, **{k: v for k, v in kw.items() if k in r.filters})
    if f.date_to < f.date_from:
        raise AppError(400, "INVALID_RANGE", "The end date can't be before the start date.", {"date_to": "Invalid range"})
    if (f.date_to - f.date_from).days > 3660:
        raise AppError(400, "RANGE_TOO_LARGE", "Choose a range of 10 years or less.", {"date_from": "Range too large"})
    return f


def _cell(v, kind):
    if v is None:
        return None
    if kind in (M, N):
        return money(v)
    return v


def _sorted(r: Report, rows: list[dict], key: str | None, direction: str) -> list[dict]:
    """Sorts all matching rows (not one page) by one column; empty values last. Unknown keys leave the report's own order."""
    if not key or key not in {k for k, _, _ in r.cols}:
        return rows
    filled = [x for x in rows if x.get(key) is not None and x.get(key) != ""]
    empty = [x for x in rows if x.get(key) is None or x.get(key) == ""]
    filled.sort(key=lambda x: x[key].lower() if isinstance(x[key], str) else x[key], reverse=direction == "desc")  # sort() is stable
    return filled + empty


def _run(r: Report, db: Session, user: CurrentUser, f: F, rq: "ReportQuery | None" = None) -> tuple[list[dict], dict]:
    if r.perm and not user.can(r.perm):
        raise AppError(403, "FORBIDDEN", "You do not have permission for this report.")
    rows = r.build(db, f)
    if rq is not None:
        rows = _sorted(r, rows, rq.sort, rq.dir)
    totals = {k: sum((x[k] or ZERO for x in rows), ZERO) for k, _, kind in r.cols if kind == M}  # money columns only, like the UI footer
    return rows, totals


def _summary(r: Report, db: Session, f: F, rows: list[dict]) -> list[dict]:
    return r.summary(db, f, rows) if r.summary else [{"label": "Records", "value": len(rows)}]


def _applied(r: Report, f: F, rq: "ReportQuery") -> dict:
    return ({"date_from": f.date_from, "date_to": f.date_to} if r.dated else {}) | {k: v for k, v in rq.kw.items() if v is not None and k in r.filters}


def _filter_text(db: Session, applied: dict) -> str:
    """The filters with names instead of database ids, for the export header."""
    names = {"course_id": (Course, "Course"), "time_slot_id": (TimeSlot, "Batch"), "staff_id": (User, "Staff")}
    out = []
    for k, v in applied.items():
        if k in ("date_from", "date_to"):
            continue
        if k in names:
            model, label = names[k]
            col = User.full_name if model is User else model.name
            out.append(f"{label}: {db.scalar(select(col).where(model.id == v)) or v}")
        else:
            out.append(f"{k.replace('_', ' ').capitalize()}: {v}")
    return ", ".join(out)


def _too_many(rows: list[dict]) -> None:
    if len(rows) > EXPORT_MAX_ROWS:
        raise AppError(400, "EXPORT_TOO_LARGE", f"{len(rows)} rows match. Narrow the dates or filters to {EXPORT_MAX_ROWS} or fewer.")


def _log_export(db: Session, user: CurrentUser, r: Report, applied: dict, n: int, kind: str) -> None:
    audit(db, user.id, "REPORT_EXPORTED", "Report", r.slug, f"{r.name} exported ({kind}), {n} rows",
          after={"filters": {k: str(v) for k, v in applied.items()}, "rows": n})
    db.commit()


def _meta(r: Report) -> dict:
    return {"slug": r.slug, "name": r.name, "group": r.group, "description": r.desc, "note": r.note,
            "columns": [{"key": k, "label": label, "type": "money" if kind in (M, N) else kind} for k, label, kind in r.cols],
            "filters": (["date_from", "date_to"] if r.dated else []) + list(r.filters), "exports": ["xlsx", "pdf", "print"]}


class ReportQuery:
    def __init__(self, date_from: date | None = None, date_to: date | None = None, course_id: int | None = None, time_slot_id: int | None = None,
                 student_status: StudentStatus | None = None, student_state: Literal["active", "inactive"] | None = None,
                 admitted_from: date | None = None, admitted_to: date | None = None,
                 fee_status: Literal["Overdue", "Due Today", "Due Tomorrow", "On Track"] | None = None, staff_id: int | None = None,
                 service_id: int | None = None, service_category_id: int | None = None, expense_category_id: int | None = None,
                 job_status: Literal["Pending", "In Process", "On Hold"] | None = None,
                 payment_mode: Literal["Cash", "GPay", "PhonePe", "UPI", "Card", "Bank"] | None = None, q: str | None = Query(None, max_length=100),
                 source: str | None = Query(None, max_length=160), kind: Literal["single", "double", "custom"] | None = None,
                 part: Literal["Morning", "Afternoon", "Evening", "Night"] | None = None, batch_state: Literal["active", "inactive", "ended"] | None = None,
                 seats_state: Literal["free", "full", "over"] | None = None, sort: str | None = Query(None, max_length=40),
                 dir: Literal["asc", "desc"] = "asc"):
        self.date_from, self.date_to = date_from, date_to
        self.sort, self.dir = sort, dir
        self.kw = dict(course_id=course_id, time_slot_id=time_slot_id, student_status=student_status, student_state=student_state,
                       admitted_from=admitted_from, admitted_to=admitted_to, fee_status=fee_status, staff_id=staff_id,
                       service_id=service_id, service_category_id=service_category_id, expense_category_id=expense_category_id,
                       job_status=job_status, payment_mode=payment_mode, q=(q or "").strip() or None, source=(source or "").strip() or None,
                       kind=kind, part=part, batch_state=batch_state, seats_state=seats_state)


def _report(slug: str) -> Report:
    r = REPORTS.get(slug)
    if r is None:
        raise not_found("report")
    return r


@router.get("")
def catalog(user: CurrentUser = Depends(require("reports.view"))):
    return [_meta(r) for r in REPORTS.values() if not r.perm or user.can(r.perm)]


@router.get("/{slug}")
def run_report(slug: str, rq: ReportQuery = Depends(), p: Paging = Depends(paging), db: Session = Depends(get_db),
               user: CurrentUser = Depends(require("reports.view"))):
    r = _report(slug)
    f = _filters(r, rq.date_from, rq.date_to, **rq.kw)
    rows, totals = _run(r, db, user, f, rq)
    # ponytail: rows are built in full then sliced; report volumes for one institute are small. Move to SQL paging if a report grows past ~50k rows.
    page = rows[(p.page - 1) * p.page_size: p.page * p.page_size]
    kinds = {k: kind for k, _, kind in r.cols}
    return _meta(r) | {
        "applied_filters": _applied(r, f, rq), "sort": rq.sort, "dir": rq.dir, "summary": _summary(r, db, f, rows),
        "items": [{k: _cell(v, kinds.get(k, T)) for k, v in row.items()} for row in page],
        "totals": {k: money(v) for k, v in totals.items()},
        "page": p.page, "page_size": p.page_size, "total": len(rows), "pages": -(-len(rows) // p.page_size), "generated_at": now()}


@router.get("/{slug}/export", dependencies=[Depends(limited("export"))])
def export_rows(slug: str, rq: ReportQuery = Depends(), db: Session = Depends(get_db), user: CurrentUser = Depends(require("reports.view"))):
    """Every matching row, in the screen's order, for the PDF and print the browser draws (Marathi-safe)."""
    r = _report(slug)
    f = _filters(r, rq.date_from, rq.date_to, **rq.kw)
    rows, totals = _run(r, db, user, f, rq)
    _too_many(rows)
    kinds = {k: kind for k, _, kind in r.cols}
    applied = _applied(r, f, rq)
    out = _meta(r) | {"applied_filters": applied, "filter_text": _filter_text(db, applied), "summary": _summary(r, db, f, rows),
                      "items": [{k: _cell(v, kinds.get(k, T)) for k, v in row.items()} for row in rows],
                      "totals": {k: money(v) for k, v in totals.items()}, "total": len(rows), "generated_at": now(), "generated_by": user.full_name}
    _log_export(db, user, r, applied, len(rows), "PDF/print")
    return out


@router.get("/{slug}/export.xlsx", dependencies=[Depends(limited("export"))])
def export_xlsx(slug: str, rq: ReportQuery = Depends(), db: Session = Depends(get_db), user: CurrentUser = Depends(require("reports.view"))):
    r = _report(slug)
    f = _filters(r, rq.date_from, rq.date_to, **rq.kw)
    rows, totals = _run(r, db, user, f, rq)
    _too_many(rows)
    wb = Workbook()
    ws = wb.active
    ws.title = r.name[:31]
    ws.append([r.name])
    ws["A1"].font = Font(bold=True, size=14)
    applied = _applied(r, f, rq)
    ws.append(["Period", f"{f.date_from.isoformat()} to {f.date_to.isoformat()}"] if r.dated else ["Period", "Current state"])
    if text := _filter_text(db, applied):
        ws.append(["Filters", text])
    ws.append(["Generated", datetime.now(settings.tz).strftime("%Y-%m-%d %H:%M") + f" by {user.full_name}"])
    ws.append(["Records", len(rows)])
    if r.note:
        ws.append(["Note", r.note])
    ws.append([])
    ws.append([label for _, label, _ in r.cols])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for row in rows:
        out = []
        for k, _, _kind in r.cols:
            v = row.get(k)
            if isinstance(v, datetime):
                v = v.astimezone(settings.tz).replace(tzinfo=None)  # Excel has no time zones: show institute-local time
            out.append(float(v) if isinstance(v, Decimal) else v)  # Excel cells are numeric; money keeps 2dp via number_format
        ws.append(out)
        for c, (_, _, kind) in zip(ws[ws.max_row], r.cols):
            if kind in (M, N):
                c.number_format = "#,##0.00"
            elif kind == DT:
                c.number_format = "yyyy-mm-dd hh:mm"
            elif kind == D:
                c.number_format = "yyyy-mm-dd"
            elif kind == PC and c.value is not None:
                c.number_format = '0.0"%"'
    if totals:
        ws.append([("Total" if i == 0 else float(totals[k]) if k in totals else None) for i, (k, _, _) in enumerate(r.cols)])
        for c, (_, _, kind) in zip(ws[ws.max_row], r.cols):
            c.font = Font(bold=True)
            if kind == M:
                c.number_format = "#,##0.00"
    for row in ws.iter_rows():  # QA-10: the export never writes formulas, so user text starting with '=' stays text
        for c in row:
            if c.data_type == "f":
                c.data_type = "s"
            if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
                c.quotePrefix = True  # Module 05: as the enquiry exports do, so Excel never evaluates it either
    _log_export(db, user, r, applied, len(rows), "Excel")
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"{r.slug}-{today().isoformat()}.xlsx"
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})
