-- IMS Module 06 - Student lifecycle: Active, Inactive, Completed, Dropout; removal from a batch.
-- PostgreSQL 16+ (tested locally on 18.6).
--
-- WHAT
--   * students_status_check also allows 'Inactive' and 'Dropout'. It only gets wider, so no existing student can break it.
--   * students.batch_removed_at (new, empty): when a Completed or Left student was taken out of the batch. time_slot_id stays as
--     the last batch, because receipts and admission reports need it. students_batch_removed_check: never set for an Active student.
--   Nothing else: the lifecycle history (old status, new status, reason, person, time) is the append-only audit_logs, action
--   STUDENT_STATUS_CHANGED, which already holds the changes made before Module 06.
-- DATA: no INSERT, UPDATE or DELETE. 'Left' stays valid and every Left student stays Left. No migration may map them
--   (owner, 22 Dec 2026); the Admin can correct a single student in the application, with a reason.
-- GRANTS: none needed (table rights cover the new column). ims_api and knowit_ims_api already read and change students, and read and add audit_logs.
-- WHEN: after 2026-12-17_academics_module_04.sql and BEFORE the Module 06 API starts (without it, every student
--   page fails). The older API keeps working after it.
-- Safe to run twice. Rollback: 2026-12-22_student_lifecycle_module_06_ROLLBACK.sql (owner approval required, see that file).

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';

DO $c$
BEGIN
  IF to_regclass('public.seat_limits') IS NULL THEN
    RAISE EXCEPTION 'IMS_M06_REFUSED: apply 2026-12-17_academics_module_04.sql first';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'students_status_check' AND conrelid = 'public.students'::regclass
             AND position('Dropout' IN pg_get_constraintdef(oid)) = 0) THEN
    ALTER TABLE public.students DROP CONSTRAINT students_status_check;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'students_status_check' AND conrelid = 'public.students'::regclass) THEN
    ALTER TABLE public.students ADD CONSTRAINT students_status_check
      CHECK (status IN ('Active', 'Inactive', 'Completed', 'Dropout', 'Left'));
  END IF;
  ALTER TABLE public.students ADD COLUMN IF NOT EXISTS batch_removed_at timestamptz;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'students_batch_removed_check' AND conrelid = 'public.students'::regclass) THEN
    ALTER TABLE public.students ADD CONSTRAINT students_batch_removed_check CHECK (batch_removed_at IS NULL OR status <> 'Active');
  END IF;
END $c$;

-- Self-check: fail loudly instead of half-applying.
DO $v$
DECLARE s text;
BEGIN
  FOREACH s IN ARRAY ARRAY['Active', 'Inactive', 'Completed', 'Dropout', 'Left'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.students'::regclass AND conname = 'students_status_check'
                   AND convalidated AND position(quote_literal(s) IN pg_get_constraintdef(oid)) > 0) THEN
      RAISE EXCEPTION 'IMS_M06_INCOMPLETE: students_status_check does not allow %', s;
    END IF;
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.students'::regclass AND conname = 'students_batch_removed_check' AND convalidated) THEN
    RAISE EXCEPTION 'IMS_M06_INCOMPLETE: students_batch_removed_check is missing';
  END IF;
END $v$;

COMMIT;

-- Read-only: how many legacy students there are.
-- SELECT count(*) FROM public.students WHERE status = 'Left';
