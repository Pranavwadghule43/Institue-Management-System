# Gate 2: open business decisions recorded as potential client-release blockers (25 Nov 2026)

Gate 2 corrected security findings only. The two items below are business rules. They were **not** changed, each stays
covered by a strict `xfail` test that describes the correct behaviour (the test fails the suite as soon as the rule is
fixed, so the marker must then be removed), and each needs its own owner decision before client release.

## QA-02 (High): cancelling a paid service bill removes cash that was already collected

- What happens: Daily Cash, P&L and reports count service bills with status `Paid` only. When the Admin cancels a paid bill, the
  money disappears from the day it was collected, with no refund or adjustment line to explain it.
- Why it may block release: a past day's cash total changes after the fact, so the cash book may not match the drawer.
- Contained today: only the Admin can cancel, with a reason, and it is audited; the replacement bill can't collect money
  until the refund rule exists (`PREVIOUS_PAYMENT_UNRESOLVED`).
- Decision needed (owner: Updaate Computers): keep the receipt in that day's cash and add a refund entry on the refund
  date, or carry the payment to the replacement bill.
- Test: `backend/tests/test_qa_regressions.py::test_cancelling_a_paid_bill_keeps_collected_cash_visible` (xfail).

## QA-08 (Medium): the same person can be admitted twice

- What happens: two enquiries with the same mobile and course can both be converted; nothing warns about the duplicate.
- Why it may block release: duplicate students, fee plans and receipts, and wrong batch occupancy and outstanding fees.
- Contained today: one enquiry can be converted only once.
- Decision needed (owner: Updaate Computers): refuse, or warn and allow with a reason (siblings can share a mobile number).
- Test: `backend/tests/test_qa_regressions.py::test_same_person_cannot_be_admitted_twice` (xfail).

The three QA-18 edge cases (dates past year 9999, `null` for a required field, past first due date) are also still `xfail`,
unchanged by Gate 2.
