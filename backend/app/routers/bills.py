"""Service bills: server-calculated lines, Admin-only rate override, full payment only, paid lock, audited cancel + replacement.

QA-02 (approved 26 Nov 2026): the payment of a cancelled bill stays on record as unapplied customer credit for that service
job. Only the Admin can (a) settle the corrected replacement bill with that credit - a carry-over, not a new receipt - plus
the difference collected at the same moment when the new bill is higher, or (b) record an actual refund (cash out on its
own date and mode). Every such event is an append-only service_bill_adjustments row with its own audit entry."""
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, aliased, joinedload

from ..common import (
    PAY_LABEL, ZERO, In, Money, OptStr, Paging, PayMode, Reason, Str, amount_in_words, audit, audit_values, bounds, institute, like, money, next_code,
    now, paginate, paging, today, user_names, user_ref,
)
from ..db import get_db
from ..errors import AppError, bad, conflict, not_found
from ..models import AuditLog, Customer, Service, ServiceBill, ServiceBillAdjustment as Adj, ServiceBillItem, ServiceJob, ServicePayment
from ..security import CurrentUser, require, require_admin
from .jobs import get_job

router = APIRouter(prefix="/service-bills", tags=["service bills"])


class LineIn(In):
    service_id: int
    quantity: int = Field(ge=1, le=999)
    rate: Money | None = None  # omitted -> Service Master price; any other rate needs service_bill.rate_override


class BillDetails(In):
    items: list[LineIn] = Field(min_length=1, max_length=100)
    discount: Money = ZERO
    service_login_username: OptStr(256) = None

    @field_validator("service_login_username")
    @classmethod
    def single_line_username(cls, value: str | None) -> str | None:
        if value and not value.isprintable():
            raise ValueError("Enter a single-line username without control characters.")
        return value


class BillIn(BillDetails):
    job_code: Str(40)


class PayIn(In):
    payment_mode: PayMode
    reference: OptStr(150) = None


class CancelIn(In):
    reason: Reason


class SettleIn(In):
    """Settle a replacement bill with the job's credit. payment_mode/reference only when the new bill is higher."""
    reason: Reason
    payment_mode: PayMode | None = None
    reference: OptStr(150) = None


class RefundIn(In):
    amount: Money = Field(gt=0)
    payment_mode: PayMode
    reference: OptStr(150) = None
    reason: Reason


# ----------------------------------------------------------------- credit from cancelled paid bills (QA-02)


def _used(db: Session, payment_ids: list[int]) -> dict[int, Decimal]:
    """Per original payment: refunds + carry-overs to bills that are not cancelled (a re-cancelled bill releases its credit)."""
    if not payment_ids:
        return {}
    target = aliased(ServiceBill)
    rows = db.execute(select(Adj.source_payment_id, func.sum(Adj.amount)).outerjoin(target, target.id == Adj.target_bill_id)
                      .where(Adj.source_payment_id.in_(payment_ids), or_(Adj.kind == "REFUND", target.status != "Cancelled"))
                      .group_by(Adj.source_payment_id))
    return {pid: amount for pid, amount in rows}


def credit_rows(db: Session, job_id: int, lock: bool = False) -> list[tuple[ServicePayment, ServiceBill, Decimal]]:
    """(payment, its cancelled bill, unapplied credit) for this job, oldest first. lock=True first locks the service job
    row: every carry-over and refund of a job's credit takes that lock, so two concurrent requests can't use the same
    money twice. (The payment rows themselves are not locked: that would need UPDATE on service_payments, which the
    restricted ims_api role deliberately does not have.)"""
    if lock:
        db.execute(select(ServiceJob.id).where(ServiceJob.id == job_id).with_for_update())
    stmt = (select(ServicePayment, ServiceBill).join(ServiceBill, ServiceBill.id == ServicePayment.bill_id)
            .where(ServiceBill.job_id == job_id, ServiceBill.status == "Cancelled").order_by(ServicePayment.id))
    rows = db.execute(stmt).all()
    used = _used(db, [p.id for p, _ in rows])
    return [(p, b, p.amount - used.get(p.id, ZERO)) for p, b in rows]


def job_credit(db: Session, job_id: int) -> Decimal:
    return sum((left for _, _, left in credit_rows(db, job_id)), ZERO)


def adjustments_for(db: Session, bill_ids: list[int]) -> list[dict]:
    """History of carry-overs and refunds that touch these bills (as source or target), oldest first."""
    if not bill_ids:
        return []
    src, dst = aliased(ServiceBill), aliased(ServiceBill)
    rows = db.execute(select(Adj, src.bill_code, dst.bill_code, ServicePayment.payment_mode, ServicePayment.paid_at)
                      .join(src, src.id == Adj.source_bill_id).outerjoin(dst, dst.id == Adj.target_bill_id)
                      .join(ServicePayment, ServicePayment.id == Adj.source_payment_id)
                      .where(or_(Adj.source_bill_id.in_(bill_ids), Adj.target_bill_id.in_(bill_ids))).order_by(Adj.created_at, Adj.id)).all()
    names = user_names(db, [a.created_by for a, *_ in rows])
    return [{"id": a.id, "kind": a.kind, "amount": money(a.amount), "from_bill": s, "to_bill": d, "payment_mode": a.payment_mode,
             "reference": a.reference, "reason": a.reason, "original_payment": {"id": a.source_payment_id, "mode": pm, "paid_at": pat},
             "by": user_ref(names, a.created_by), "at": a.created_at, "audit_log_id": a.audit_log_id} for a, s, d, pm, pat in rows]


def _key(idempotency_key: str | None) -> str:
    if not idempotency_key or len(idempotency_key.strip()) < 8:
        raise bad("IDEMPOTENCY_KEY_REQUIRED", "This action needs an Idempotency-Key header (a new one per confirmation).")
    return idempotency_key.strip()


def _audit_row(db: Session, user: CurrentUser, action: str, code: str, summary: str, after: dict, reason: str) -> AuditLog:
    a = AuditLog(**audit_values(user.id, action, "Service Bill", code, summary, None, after, reason))
    db.add(a)
    db.flush()
    return a


def get_bill(db: Session, code: str, lock: bool = False, *, detail: bool = False) -> ServiceBill:
    stmt = select(ServiceBill).where(ServiceBill.bill_code == code)
    if detail:
        stmt = stmt.options(joinedload(ServiceBill.customer), joinedload(ServiceBill.job), joinedload(ServiceBill.items))
    b = db.scalars(stmt.with_for_update(of=ServiceBill) if lock else stmt).unique().first()
    if b is None:
        raise not_found("bill")
    return b


def build_lines(db: Session, items: list[LineIn], discount: Decimal, user: CurrentUser, existing: list[ServiceBillItem] = ()) -> tuple[list[ServiceBillItem], Decimal, Decimal, list[dict]]:
    """Server-side calculation. Same service at the same rate is combined (like the bill desk); unchanged existing lines keep their snapshot."""
    services = {s.id: s for s in db.scalars(select(Service).where(Service.id.in_({i.service_id for i in items})))}
    kept = {(x.service_id, x.rate): x for x in existing}
    merged: dict[tuple[int, Decimal], int] = {}
    for line in items:
        s = services.get(line.service_id)
        if s is None:
            raise bad("INVALID_SERVICE", "One of the services doesn't exist.", "items")
        rate = s.customer_price if line.rate is None else line.rate
        key = (s.id, rate)
        if key not in kept:
            if not s.is_active:
                raise bad("SERVICE_INACTIVE", f"{s.name} is no longer active.", "items")
            if rate != s.customer_price and not user.can("service_bill.rate_override"):
                raise AppError(403, "RATE_OVERRIDE_NOT_ALLOWED", "Only the Admin can change a service rate on a bill.")
        merged[key] = merged.get(key, 0) + line.quantity
        if merged[key] > 999:
            raise bad("QUANTITY_TOO_LARGE", "Quantity can't exceed 999 per line.", "items")
    lines, overrides = [], []
    for (sid, rate), qty in merged.items():
        s, old = services[sid], kept.get((sid, rate))
        master = old.master_rate_snapshot if old else s.customer_price
        by = old.overridden_by if old else (user.id if rate != master else None)
        if not old and by:
            overrides.append({"service": s.name, "master_rate": money(master), "rate": money(rate)})
        lines.append(ServiceBillItem(service_id=sid, service_name_snapshot=old.service_name_snapshot if old else s.name, quantity=qty,
                                     master_rate_snapshot=master, rate=rate, line_amount=rate * qty, overridden_by=by))
    subtotal = sum((x.line_amount for x in lines), ZERO)
    if discount > subtotal:
        raise bad("DISCOUNT_EXCEEDS_SUBTOTAL", "Discount can't be more than the subtotal.", "discount")
    return lines, subtotal, discount, overrides


def bill_out(db: Session, b: ServiceBill, *, include_login_username: bool = False, admin: bool = False) -> dict:
    pay = db.scalars(select(ServicePayment).where(ServicePayment.bill_id == b.id)).first()
    names = user_names(db, [b.created_by, b.paid_by, b.cancelled_by] + [i.overridden_by for i in b.items])
    inst = institute(db)
    replaces = db.scalars(select(ServiceBill.bill_code).where(ServiceBill.job_id == b.job_id, ServiceBill.status == "Cancelled", ServiceBill.id != b.id)).all()
    result = {
        "code": b.bill_code, "status": b.status,
        "job": {"code": b.job.job_code, "status": b.job.status, "application_name": b.job.application_name},
        "customer": {"code": b.customer.customer_code, "name": b.customer.full_name, "mobile": b.customer.mobile,
                     "whatsapp_number": b.customer.whatsapp_number or b.customer.mobile},
        "items": [{"id": i.id, "service_id": i.service_id, "name": i.service_name_snapshot, "quantity": i.quantity, "master_rate": money(i.master_rate_snapshot),
                   "rate": money(i.rate), "line_amount": money(i.line_amount), "overridden": i.rate != i.master_rate_snapshot,
                   "overridden_by": user_ref(names, i.overridden_by)} for i in b.items],
        "units": sum(i.quantity for i in b.items), "subtotal": money(b.subtotal), "discount": money(b.discount), "grand_total": money(b.grand_total),
        "amount_in_words": amount_in_words(b.grand_total),
        "created_by": user_ref(names, b.created_by), "created_at": b.created_at, "paid_by": user_ref(names, b.paid_by), "paid_at": b.paid_at,
        "payment": {"amount": money(pay.amount), "mode": pay.payment_mode, "mode_label": PAY_LABEL[pay.payment_mode], "reference": pay.reference} if pay else None,
        "cancelled_by": user_ref(names, b.cancelled_by), "cancelled_at": b.cancelled_at, "cancellation_reason": b.cancellation_reason,
        "replaces": replaces,
        **_credit_view(db, b, pay, admin),
        "institute": {"name": inst.name, "tagline": inst.tagline, "address": inst.address, "phone": inst.phone,
                      "bill_footer": inst.service_bill_footer, "account_note": inst.service_bill_account_note},
    }
    if include_login_username:
        result["service_login_username"] = b.service_login_username
    return result


def _credit_view(db: Session, b: ServiceBill, pay: ServicePayment | None, admin: bool) -> dict:
    """Carried-over / cash split of this bill and the job's unapplied credit (everyone with the bill), plus the sources and
    adjustment history with reasons (Admin only, server-side) (QA-02)."""
    carried = db.scalar(select(func.coalesce(func.sum(Adj.amount), 0)).where(Adj.kind == "CARRY_OVER", Adj.target_bill_id == b.id))
    job_bills = db.scalars(select(ServiceBill.id).where(ServiceBill.job_id == b.job_id)).all()
    rows = credit_rows(db, b.job_id)
    own = next(((p, left) for p, _, left in rows if p.bill_id == b.id), None)
    return {
        "settlement": {"carried_over": money(carried), "cash": money(pay.amount if pay else 0)} if b.status != "Unpaid" or carried else None,
        "job_credit": {"available": money(sum((left for *_, left in rows), ZERO)),
                       "sources": [{"bill": src.bill_code, "payment_id": p.id, "paid": money(p.amount), "mode": p.payment_mode, "paid_at": p.paid_at,
                                    "available": money(left)} for p, src, left in rows] if admin else []},
        "this_bill_credit": {"payment_id": own[0].id, "paid": money(own[0].amount), "available": money(own[1])} if own else None,
        "adjustments": adjustments_for(db, list(job_bills)) if admin else [],
    }


@router.get("")
def list_bills(q: str | None = None, status: Literal["Unpaid", "Paid", "Cancelled"] | None = None, date_from: date | None = None,
               date_to: date | None = None, p: Paging = Depends(paging), db: Session = Depends(get_db), _: CurrentUser = Depends(require("service_bill.create"))):
    stmt = select(ServiceBill, ServiceJob.job_code, Customer.full_name, ServicePayment.payment_mode, func.count(ServiceBillItem.id)).join(
        ServiceJob, ServiceJob.id == ServiceBill.job_id).join(Customer, Customer.id == ServiceBill.customer_id).outerjoin(
        ServicePayment, ServicePayment.bill_id == ServiceBill.id).outerjoin(ServiceBillItem, ServiceBillItem.bill_id == ServiceBill.id).group_by(
        ServiceBill.id, ServiceJob.job_code, Customer.full_name, ServicePayment.payment_mode)
    if q:
        stmt = stmt.where(or_(ServiceBill.bill_code.ilike(like(q)), ServiceJob.job_code.ilike(like(q)), Customer.full_name.ilike(like(q))))
    if status:
        stmt = stmt.where(ServiceBill.status == status)
    if date_from or date_to:
        start, end = bounds(date_from or date(2000, 1, 1), date_to or today())
        stmt = stmt.where(ServiceBill.created_at >= start, ServiceBill.created_at < end)
    totals = {s: {"amount": money(a), "count": c} for s, a, c in db.execute(
        select(ServiceBill.status, func.coalesce(func.sum(ServiceBill.grand_total), 0), func.count()).group_by(ServiceBill.status))}
    totals = {s: totals.get(s, {"amount": money(0), "count": 0}) for s in ("Paid", "Unpaid", "Cancelled")}
    paid = totals["Paid"]
    totals["average_paid"] = money(Decimal(paid["amount"]) / paid["count"] if paid["count"] else 0)
    stmt = stmt.order_by(ServiceBill.created_at.desc(), ServiceBill.id.desc())
    return paginate(db, stmt, p, lambda r: {"code": r[0].bill_code, "job_code": r[1], "customer": r[2], "items": r[4], "created_at": r[0].created_at,
                                            "paid_at": r[0].paid_at, "mode": r[3], "grand_total": money(r[0].grand_total), "status": r[0].status},
                    scalars=False, totals=totals)


@router.post("", status_code=201)
def create_bill(body: BillIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("service_bill.create"))):
    job = get_job(db, body.job_code, lock=True)
    if job.status == "Cancelled":
        raise conflict("JOB_CANCELLED", "Cancelled jobs can't be billed.")
    if db.scalar(select(ServiceBill.id).where(ServiceBill.job_id == job.id, ServiceBill.status != "Cancelled")):
        raise conflict("BILL_ALREADY_EXISTS", "This service job already has a current bill.")
    lines, subtotal, discount, overrides = build_lines(db, body.items, body.discount, user)
    b = ServiceBill(bill_code=next_code(db, "BILL"), job_id=job.id, customer_id=job.customer_id, subtotal=subtotal, discount=discount,
                    grand_total=subtotal - discount, status="Unpaid", created_by=user.id, service_login_username=body.service_login_username)
    db.add(b)
    db.flush()
    for x in lines:
        x.bill_id = b.id
        db.add(x)
    replaces = db.scalars(select(ServiceBill.bill_code).where(ServiceBill.job_id == job.id, ServiceBill.status == "Cancelled")).all()
    audit(db, user.id, "BILL_CREATED", "Service Bill", b.bill_code,
          f"Bill {b.bill_code} created for {job.job_code} - {money(b.grand_total)}" + (f" (replaces {', '.join(replaces)})" if replaces else ""),
          after={"grand_total": money(b.grand_total), "items": len(lines)})
    if overrides:
        audit(db, user.id, "BILL_RATE_OVERRIDDEN", "Service Bill", b.bill_code, f"Rate override on {b.bill_code}", after={"lines": overrides})
    db.commit()
    db.refresh(b)
    return bill_out(db, b, include_login_username=True, admin=user.is_admin)


@router.get("/{code}")
def get_bill_api(code: str, db: Session = Depends(get_db), user: CurrentUser = Depends(require("service_bill.create"))):
    return bill_out(db, get_bill(db, code, detail=True), include_login_username=True, admin=user.is_admin)


@router.get("/{code}/print-data")
def get_bill_print_data(code: str, db: Session = Depends(get_db), user: CurrentUser = Depends(require("service_bill.create"))):
    return bill_out(db, get_bill(db, code, detail=True), admin=user.is_admin)


@router.patch("/{code}")
def update_bill(code: str, body: BillDetails, db: Session = Depends(get_db), user: CurrentUser = Depends(require("service_bill.create"))):
    b = get_bill(db, code, lock=True)
    if b.status == "Paid":
        # Approved rule: financial fields lock after payment. Correction = Admin cancel + replacement bill.
        raise conflict("BILL_LOCKED", "Paid bills are locked. Cancel the bill and issue a replacement instead.")
    if b.status == "Cancelled":
        raise conflict("BILL_CANCELLED", "Cancelled bills can't be changed.")
    before = {"grand_total": money(b.grand_total), "items": [f"{i.quantity} x {i.service_name_snapshot} @ {money(i.rate)}" for i in b.items]}
    lines, subtotal, discount, overrides = build_lines(db, body.items, body.discount, user, b.items)
    for old in list(b.items):
        db.delete(old)
    db.flush()
    for x in lines:
        x.bill_id = b.id
        db.add(x)
    b.subtotal, b.discount, b.grand_total = subtotal, discount, subtotal - discount
    if "service_login_username" in body.model_fields_set:
        b.service_login_username = body.service_login_username
    db.flush()
    db.refresh(b)
    audit(db, user.id, "BILL_UPDATED", "Service Bill", b.bill_code, f"Bill {b.bill_code} updated", before,
          {"grand_total": money(b.grand_total), "items": [f"{i.quantity} x {i.service_name_snapshot} @ {money(i.rate)}" for i in b.items]})
    if overrides:
        audit(db, user.id, "BILL_RATE_OVERRIDDEN", "Service Bill", b.bill_code, f"Rate override on {b.bill_code}", after={"lines": overrides})
    db.commit()
    return bill_out(db, b, include_login_username=True, admin=user.is_admin)


@router.post("/{code}/pay")
def pay_bill(code: str, body: PayIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
             db: Session = Depends(get_db), user: CurrentUser = Depends(require("service_bill.create"))):
    b = get_bill(db, code, lock=True)
    if idempotency_key:
        prior = db.scalars(select(ServicePayment).where(ServicePayment.idempotency_key == idempotency_key)).first()
        if prior is not None:
            if prior.bill_id != b.id:
                raise conflict("IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was already used for another bill.")
            db.rollback()
            return bill_out(db, b, include_login_username=True, admin=user.is_admin) | {"replayed": True}
    if b.status == "Paid":
        raise conflict("BILL_ALREADY_PAID", "This bill is already paid.")
    if b.status == "Cancelled":
        raise conflict("BILL_CANCELLED", "Cancelled bills can't be paid.")
    if b.job.status == "Cancelled":  # QA-09: same rule as create_bill - a cancelled job doesn't collect money
        raise conflict("JOB_CANCELLED", "This service job was cancelled, so its bill can't be paid.")
    if b.grand_total <= 0:
        raise bad("ZERO_TOTAL", "A bill with a zero total can't be paid.")
    if body.payment_mode == "Bank" and not body.reference:
        raise bad("REFERENCE_REQUIRED", "Transaction / UTR reference is required for bank transfers.", "reference")
    if job_credit(db, b.job_id) > 0:
        # QA-02: never collect again while money from the cancelled bill is unapplied. The Admin settles with credit or refunds.
        raise conflict("CREDIT_AVAILABLE", "This job has money from a cancelled bill. The Admin settles this bill with that credit "
                       "(and collects only the difference), or records the refund first.")
    at = now()
    db.add(ServicePayment(bill_id=b.id, amount=b.grand_total, payment_mode=body.payment_mode, reference=body.reference, paid_by=user.id,
                          paid_at=at, idempotency_key=idempotency_key))
    b.status, b.paid_by, b.paid_at = "Paid", user.id, at
    audit(db, user.id, "BILL_PAID", "Service Bill", b.bill_code, f"Full payment {money(b.grand_total)} received ({body.payment_mode})",
          {"status": "Unpaid"}, {"status": "Paid", "amount": money(b.grand_total), "mode": body.payment_mode})
    db.commit()
    return bill_out(db, b, include_login_username=True, admin=user.is_admin) | {"replayed": False}


@router.post("/{code}/cancel")
def cancel_bill(code: str, body: CancelIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("service_bill.cancel"))):
    b = get_bill(db, code, lock=True)
    if b.status == "Cancelled":
        raise conflict("BILL_ALREADY_CANCELLED", "This bill is already cancelled.")
    before = b.status
    b.status, b.cancelled_by, b.cancelled_at, b.cancellation_reason = "Cancelled", user.id, now(), body.reason
    # Items and any payment row are kept; revenue queries count status = 'Paid' only. No refund is assumed.
    audit(db, user.id, "BILL_CANCELLED", "Service Bill", b.bill_code, f"Bill {b.bill_code} cancelled ({money(b.grand_total)})",
          {"status": before, "grand_total": money(b.grand_total)}, {"status": "Cancelled"}, body.reason)
    db.commit()
    return bill_out(db, b, admin=user.is_admin)


@router.post("/{code}/settle-with-credit")
def settle_with_credit(code: str, body: SettleIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
                       db: Session = Depends(get_db), user: CurrentUser = Depends(require_admin)):
    """Admin: pay a corrected replacement bill from the job's unapplied credit (carry-over, no new receipt). When the bill
    is higher than the credit, the difference is collected now, in the same transaction; there is no part-paid state."""
    key = _key(idempotency_key)
    b = get_bill(db, code, lock=True)
    if db.scalar(select(Adj.id).where(Adj.idempotency_key == key)):  # a retried confirmation returns the first result
        if not db.scalar(select(Adj.id).where(Adj.idempotency_key == key, Adj.target_bill_id == b.id)):
            raise conflict("IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was already used for another action.")
        db.rollback()
        return bill_out(db, get_bill(db, code, detail=True), include_login_username=True, admin=user.is_admin) | {"replayed": True}
    if b.status == "Paid":
        raise conflict("BILL_ALREADY_PAID", "This bill is already paid.")
    if b.status == "Cancelled":
        raise conflict("BILL_CANCELLED", "Cancelled bills can't be paid or settled.")
    if b.job.status == "Cancelled":
        raise conflict("JOB_CANCELLED", "This service job was cancelled, so its bill can't be settled. Refund the credit instead.")
    if b.grand_total <= 0:
        raise bad("ZERO_TOTAL", "A bill with a zero total can't be paid.")
    rows = [(p, src, left) for p, src, left in credit_rows(db, b.job_id, lock=True) if left > 0]
    credit = sum((left for *_, left in rows), ZERO)
    if credit <= 0:
        raise conflict("NO_CREDIT", "This job has no unapplied credit. Use the normal payment.")
    carried = min(credit, b.grand_total)
    difference = b.grand_total - carried
    if difference > 0:
        if body.payment_mode is None:
            raise bad("PAYMENT_MODE_REQUIRED", f"The new bill is {money(difference)} more than the credit. Choose how that difference "
                      "is paid now; it is collected together with the carry-over.", "payment_mode")
        if body.payment_mode == "Bank" and not body.reference:
            raise bad("REFERENCE_REQUIRED", "Transaction / UTR reference is required for bank transfers.", "reference")
    elif body.payment_mode is not None:
        raise bad("NOTHING_TO_COLLECT", "The credit covers this bill; nothing is collected, so leave the payment mode empty.", "payment_mode")
    at = now()
    left_after = credit - carried
    entry = _audit_row(db, user, "BILL_SETTLED_WITH_CREDIT", b.bill_code,
                       f"Bill {b.bill_code} settled: {money(carried)} carried over from {', '.join(sorted({s.bill_code for _, s, _ in rows}))}"
                       + (f" + {money(difference)} collected ({body.payment_mode})" if difference > 0 else "") + " - no new receipt for the carried amount",
                       {"bill": b.bill_code, "grand_total": money(b.grand_total), "carried_over": money(carried), "additional_payment": money(difference),
                        "payment_mode": body.payment_mode if difference > 0 else None, "unapplied_credit_left": money(left_after),
                        "sources": [{"bill": s.bill_code, "payment_id": p.id} for p, s, _ in rows]}, body.reason)
    need = carried
    for p, src, left in rows:  # oldest money first
        take = min(left, need)
        if take <= 0:
            break
        db.add(Adj(kind="CARRY_OVER", source_payment_id=p.id, source_bill_id=src.id, target_bill_id=b.id, amount=take, reason=body.reason,
                   audit_log_id=entry.id, idempotency_key=key, created_by=user.id, created_at=at))
        need -= take
    if difference > 0:
        db.add(ServicePayment(bill_id=b.id, amount=difference, payment_mode=body.payment_mode, reference=body.reference, paid_by=user.id,
                              paid_at=at, idempotency_key=f"settle:{key}"))
    b.status, b.paid_by, b.paid_at = "Paid", user.id, at
    db.commit()
    return bill_out(db, get_bill(db, code, detail=True), include_login_username=True, admin=user.is_admin) | {"replayed": False}


@router.post("/{code}/refunds", status_code=201)
def record_refund(code: str, body: RefundIn, idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=120),
                  db: Session = Depends(get_db), user: CurrentUser = Depends(require_admin)):
    """Admin: record money actually returned to the customer from a cancelled bill's payment (cash out today, in this mode)."""
    key = _key(idempotency_key)
    b = get_bill(db, code, lock=True)
    if db.scalar(select(Adj.id).where(Adj.idempotency_key == key)):
        if not db.scalar(select(Adj.id).where(Adj.idempotency_key == key, Adj.source_bill_id == b.id, Adj.kind == "REFUND")):
            raise conflict("IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was already used for another action.")
        db.rollback()
        return bill_out(db, get_bill(db, code, detail=True), include_login_username=True, admin=user.is_admin) | {"replayed": True}
    if b.status != "Cancelled":
        raise conflict("BILL_NOT_CANCELLED", "Refunds are recorded on the cancelled bill whose money is returned.")
    if body.payment_mode == "Bank" and not body.reference:
        raise bad("REFERENCE_REQUIRED", "Transaction / UTR reference is required for bank transfers.", "reference")
    own = [(p, src, left) for p, src, left in credit_rows(db, b.job_id, lock=True) if src.id == b.id]
    if not own:
        raise conflict("NOTHING_PAID", "This bill was never paid, so there is nothing to refund.")
    p, _, left = own[0]
    if body.amount > left:
        raise bad("REFUND_EXCEEDS_CREDIT", f"Only {money(left)} of this bill's payment is still unapplied.", "amount")
    entry = _audit_row(db, user, "BILL_REFUND_RECORDED", b.bill_code,
                       f"Refund {money(body.amount)} ({body.payment_mode}) recorded on cancelled bill {b.bill_code}",
                       {"bill": b.bill_code, "original_payment_id": p.id, "refund": money(body.amount), "payment_mode": body.payment_mode,
                        "unapplied_credit_left": money(left - body.amount)}, body.reason)
    db.add(Adj(kind="REFUND", source_payment_id=p.id, source_bill_id=b.id, amount=body.amount, payment_mode=body.payment_mode,
               reference=body.reference, reason=body.reason, audit_log_id=entry.id, idempotency_key=key, created_by=user.id))
    db.commit()
    return bill_out(db, get_bill(db, code, detail=True), include_login_username=True, admin=user.is_admin) | {"replayed": False}


class ShareIn(In):
    event_type: Literal["WHATSAPP_OPENED", "NATIVE_PDF_SHARE_OPENED"] = "WHATSAPP_OPENED"


@router.post("/{code}/share-events", status_code=204)
def bill_shared(code: str, body: ShareIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("service_bill.create"))):
    b = get_bill(db, code)
    action = "device PDF sharing opened" if body.event_type == "NATIVE_PDF_SHARE_OPENED" else "opened in WhatsApp"
    audit(db, user.id, "BILL_SHARED", "Service Bill", b.bill_code, f"Bill {b.bill_code} {action} ({body.event_type})")
    db.commit()
