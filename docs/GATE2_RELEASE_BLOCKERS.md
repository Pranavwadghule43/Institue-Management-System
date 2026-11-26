# Release QA items (Gate 2 record, updated at Gate 4 and after the owner's decisions of 26 Nov 2026)

All three items are now resolved under the owner's decisions. Their tests pass, and no expected failures remain.

Gate 2 recorded these business items as potential client-release blockers. Gate 4 corrected what the approved rules
already decide, and left the rest as explicit owner decisions. Tests: `backend/tests/test_qa_regressions.py` and
`backend/tests/test_gate4_qa.py`.

## QA-02 (High): cancelling a paid service bill removed collected cash from that day. **Resolved (owner decision implemented).**

- **Before:** Daily Cash counted service bills with status `Paid` only. When the Admin cancelled a paid bill, the cash
  collected that day disappeared from the day's transactions and payment-mode totals, with nothing to explain it.
- **Root cause:** revenue (bill status) and cash received (the payment event) were read from the same query.
- **Approved rule kept:** cancelled bills are excluded from revenue (Daily Cash "Service bills", Net, P&L, reports).
- **Correction:**
  - The payment event stays a cash fact of the day it was received.
  - Daily Cash lists it as "Service bill (cancelled later)".
  - It is counted in the payment-mode totals, which are meant to match the cash drawer.
  - A note explains the difference between drawer and revenue.
  - Nothing else changes: the payment row, the cancellation, its reason and the audit entries are kept. No refund is
    invented, and only the Admin can cancel.
- **Owner decision (26 Nov 2026), implemented:** Admin-controlled carry-over and refund recording.
  - The payment of a cancelled bill stays as unapplied credit for that service job.
  - Only the Admin can settle the corrected replacement bill with it (`POST /service-bills/{code}/settle-with-credit`).
    This is a carry-over: no new receipt and no money moved.
    - New bill lower than the credit: the rest stays as credit.
    - New bill higher: only the difference is collected, in the same step. There is no part-paid state.
  - Only the Admin can record an actual refund (`POST /service-bills/{code}/refunds`): cash out on its date and in its mode.
  - Both are append-only events in `service_bill_adjustments`. Each one records:
    - the original bill and payment
    - the replacement bill (carry-overs)
    - the amount, and the mode where money moves
    - the Admin, the time and the mandatory reason
    - its own audit entry
  - Safeguards:
    - row locks on the payments
    - an idempotency key on every action
    - limits checked against the remaining credit
    - only the replacement bill of the same job
    - cancelled bills can't be paid
  - If a corrected bill is cancelled again, its carried amount becomes credit again, and the history keeps the whole
    chain.
  - Normal payment of a bill is refused while the job still has credit (`CREDIT_AVAILABLE`), so nothing is collected
    twice.
  - Reports updated:
    - Daily Cash: cash received, refunds out, carry-overs listed separately
    - service income and service payment by mode (a "Carried over" line)
    - cancelled bills (paid, carried over, refunded, credit left)
    - a new "Carry-overs & refunds" report, with its Excel export
    - customer history (unapplied credit, refunds)
    - the bill print note ("carried over from …")
  - Tests: `test_gate4_final.py` (the owner's three examples, refunds, concurrency, Staff refused, re-cancellation
    chain, reports, exports) and `test_gate2_database.py` (migration, rights, append-only).
- **Files:**
  - `backend/app/routers/finance.py`
  - `frontend/src/pages/Finance.tsx`
  - tests: `test_qa_regressions.py::test_cancelling_a_paid_bill_keeps_collected_cash_visible` (no longer xfail),
    `test_gate4_qa.py`

## QA-08 (Medium): duplicate admissions. **Resolved (owner decision implemented).**

- **Verified prevention:**
  - One enquiry gives at most one admission, through a row lock on the enquiry plus the database constraint
    `students_enquiry_id_key`.
  - Concurrent submissions create exactly one student, one fee plan and one receipt; the others get 409
    `ENQUIRY_ALREADY_CONVERTED`.
  - A retry without an Idempotency-Key is refused and adds nothing; a retry with the same key replays the original.
  - In the browser, a double click on "Save admission" created one admission.
- **Owner decision (26 Nov 2026), implemented: warn, and allow only with an Admin override.**
  - The same normalized mobile in the same course returns 409 `DUPLICATE_ADMISSION_WARNING`, with the matching
    admissions (code, name, date, status). Nothing is created.
  - Only the Admin can resubmit with `duplicate_override_reason`, at least 5 characters. Staff get 403
    `DUPLICATE_OVERRIDE_ADMIN_ONLY`; there is no password sharing, because the Admin performs the admission.
  - The override is audited (`ADMISSION_DUPLICATE_OVERRIDE`, with the reason).
  - A transaction-scoped advisory lock on (mobile, course) makes concurrent admissions from different enquiries consistent.
  - `UNIQUE(enquiry_id)` and the enquiry row lock are unchanged; an override never bypasses them. There is no uniqueness
    constraint on mobile + course (siblings).
- **Tests:** `test_qa_regressions.py::test_same_person_cannot_be_admitted_twice` (no longer xfail), `test_gate4_final.py`
  and `test_gate4_qa.py`.

## QA-18 (Low): input-validation gaps. **Resolved.**

| Case | Before | Now |
|---|---|---|
| First due date in year 9999 | HTTP 500 (date overflow) | 400 `INSTALLMENT_DATE_INVALID` on `first_due_date` (integration merge `b56c8c5`) |
| First due date before the admission date | Accepted, instantly overdue | 400 `INSTALLMENT_DATE_INVALID` (integration merge `b56c8c5`) |
| `null` for a customer's name or mobile | 409 `CONFLICT` from the database | 400 `FIELD_REQUIRED` with the field named |
| Any other NOT NULL violation | 409 `CONFLICT` | 400 `FIELD_REQUIRED` naming the column; no SQL text in the response |

Approved boundary: the first due date may be from the admission date onward. Historical admissions are simulated in tests
by dating the admission itself. No other date limit was invented.
