-- ROLLBACK of 2026-12-23_finance_module_07.sql. It drops student_payments.corrects_payment_id.
--
-- Prefer a code-only rollback: the older API ignores the column, and corrected payments stay correct in every total.
-- Run this file only with the project owner's written approval and after a verified backup. It refuses to run unless the
-- session carries that approval:   SET ims.finance_m07_rollback_approval = '<change reference>';
-- It also stops when corrections exist: dropping the link would lose financial history.

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';
DO $g$
BEGIN
  IF coalesce(current_setting('ims.finance_m07_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_M07_ROLLBACK_NOT_APPROVED: set ims.finance_m07_rollback_approval to the owner-approved change reference';
  END IF;
  IF EXISTS (SELECT 1 FROM public.student_payments WHERE corrects_payment_id IS NOT NULL) THEN
    RAISE EXCEPTION 'IMS_M07_ROLLBACK_BLOCKED: corrected payments exist; use a code-only rollback instead';
  END IF;
END $g$;

ALTER TABLE public.student_payments DROP COLUMN IF EXISTS corrects_payment_id;
COMMIT;
