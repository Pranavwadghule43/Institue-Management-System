# Release QA items (Gate 2 record, updated at Gate 4 on 26 Nov 2026)

Gate 2 recorded these business items as potential client-release blockers. Gate 4 corrected what the approved rules
already decide, and left the rest as explicit owner decisions. Tests: `backend/tests/test_qa_regressions.py` and
`backend/tests/test_gate4_qa.py`.

## QA-02 (High): cancelling a paid service bill removed collected cash from that day. **Corrected; one decision open.**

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
- **Open decision (owner: Updaate Computers):** how a refund or carry-over is recorded. Either a refund entry on the
  refund date, or the payment carried to the replacement bill. Until then a replacement bill for the same job cannot
  collect money (`PREVIOUS_PAYMENT_UNRESOLVED`), so nothing is double-counted.
- **Files:**
  - `backend/app/routers/finance.py`
  - `frontend/src/pages/Finance.tsx`
  - tests: `test_qa_regressions.py::test_cancelling_a_paid_bill_keeps_collected_cash_visible` (no longer xfail),
    `test_gate4_qa.py`

## QA-08 (Medium): duplicate admissions. **Unintended duplicates prevented; one decision open.**

- **Verified prevention:**
  - One enquiry gives at most one admission, through a row lock on the enquiry plus the database constraint
    `students_enquiry_id_key`.
  - Concurrent submissions create exactly one student, one fee plan and one receipt; the others get 409
    `ENQUIRY_ALREADY_CONVERTED`.
  - A retry without an Idempotency-Key is refused and adds nothing; a retry with the same key replays the original.
  - In the browser, a double click on "Save admission" created one admission.
- **Not changed:** the same person (same mobile and course) can still be admitted through a second enquiry. Siblings can
  share a mobile number, so refusing that would be an invented rule.
- **Open decision (owner):** refuse it, or warn and allow with a reason.
- **Tests:** `test_qa_regressions.py::test_same_person_cannot_be_admitted_twice` stays a strict xfail until the decision;
  `test_gate4_qa.py` covers the verified prevention above.

## QA-18 (Low): input-validation gaps. **Resolved.**

| Case | Before | Now |
|---|---|---|
| First due date in year 9999 | HTTP 500 (date overflow) | 400 `INSTALLMENT_DATE_INVALID` on `first_due_date` (integration merge `b56c8c5`) |
| First due date before the admission date | Accepted, instantly overdue | 400 `INSTALLMENT_DATE_INVALID` (integration merge `b56c8c5`) |
| `null` for a customer's name or mobile | 409 `CONFLICT` from the database | 400 `FIELD_REQUIRED` with the field named |
| Any other NOT NULL violation | 409 `CONFLICT` | 400 `FIELD_REQUIRED` naming the column; no SQL text in the response |

Approved boundary: the first due date may be from the admission date onward. Historical admissions are simulated in tests
by dating the admission itself. No other date limit was invented.
