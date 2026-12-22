-- IMS Module 07 - Finance: link between a cancelled student payment and its correction.
-- PostgreSQL 16+ (tested locally on 18.6).
--
-- WHAT
--   * student_payments.corrects_payment_id (new, empty): on a corrected payment, the cancelled payment it replaces. Unique, so a
--     payment is corrected once; a payment can't correct itself.
-- DATA: no INSERT, UPDATE or DELETE. Payments, receipts, allocations and installments are not touched.
-- GRANTS: none needed. ims_api and knowit_ims_api already read, add and change student_payments and never delete them; their
--   table rights cover the new column. fee_receipts stays append-only for them.
-- WHEN: after 2026-12-22_student_lifecycle_module_06.sql and BEFORE the Module 07 API starts (every fee page reads the column).
--   The older API keeps working after it.
-- Safe to run twice. Rollback: 2026-12-23_finance_module_07_ROLLBACK.sql (owner approval required, see that file).

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';

DO $c$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'students' AND column_name = 'batch_removed_at') THEN
    RAISE EXCEPTION 'IMS_M07_REFUSED: apply 2026-12-22_student_lifecycle_module_06.sql first';
  END IF;
  ALTER TABLE public.student_payments ADD COLUMN IF NOT EXISTS corrects_payment_id bigint;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'student_payments_corrects_payment_id_fkey' AND conrelid = 'public.student_payments'::regclass) THEN
    ALTER TABLE public.student_payments ADD CONSTRAINT student_payments_corrects_payment_id_fkey
      FOREIGN KEY (corrects_payment_id) REFERENCES public.student_payments (id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'student_payments_corrects_payment_id_key' AND conrelid = 'public.student_payments'::regclass) THEN
    ALTER TABLE public.student_payments ADD CONSTRAINT student_payments_corrects_payment_id_key UNIQUE (corrects_payment_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'student_payments_corrects_check' AND conrelid = 'public.student_payments'::regclass) THEN
    ALTER TABLE public.student_payments ADD CONSTRAINT student_payments_corrects_check CHECK (corrects_payment_id <> id);
  END IF;
END $c$;

-- Self-check: fail loudly instead of half-applying.
DO $v$
BEGIN
  IF (SELECT count(*) FROM pg_constraint WHERE conrelid = 'public.student_payments'::regclass AND convalidated AND conname IN
        ('student_payments_corrects_payment_id_fkey', 'student_payments_corrects_payment_id_key', 'student_payments_corrects_check')) <> 3 THEN
    RAISE EXCEPTION 'IMS_M07_INCOMPLETE: a rule of student_payments.corrects_payment_id is missing';
  END IF;
END $v$;

COMMIT;
