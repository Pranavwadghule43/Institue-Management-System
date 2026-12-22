-- ROLLBACK of 2026-12-22_student_lifecycle_module_06.sql. It drops students.batch_removed_at.
--
-- Prefer a code-only rollback: the older API works with the wider rule. It shows Inactive and Dropout students in its lists
-- but offers no filter for them, and shows removed students in their last batch.
-- Run this file only with the project owner's written approval and after a verified backup. It refuses to run unless the
-- session carries that approval:   SET ims.student_lifecycle_m06_rollback_approval = '<change reference>';
-- It also stops while Inactive or Dropout students, or students removed from a batch, exist: the old schema can't hold that.

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';
DO $g$
BEGIN
  IF coalesce(current_setting('ims.student_lifecycle_m06_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_M06_ROLLBACK_NOT_APPROVED: set ims.student_lifecycle_m06_rollback_approval to the owner-approved change reference';
  END IF;
  IF EXISTS (SELECT 1 FROM public.students WHERE status IN ('Inactive', 'Dropout')) THEN
    RAISE EXCEPTION 'IMS_M06_ROLLBACK_BLOCKED: Inactive or Dropout students exist; use a code-only rollback instead';
  END IF;
  IF EXISTS (SELECT 1 FROM public.students WHERE batch_removed_at IS NOT NULL) THEN
    RAISE EXCEPTION 'IMS_M06_ROLLBACK_BLOCKED: students removed from a batch exist; use a code-only rollback instead';
  END IF;
END $g$;

ALTER TABLE public.students DROP CONSTRAINT IF EXISTS students_batch_removed_check;
ALTER TABLE public.students DROP COLUMN IF EXISTS batch_removed_at;
ALTER TABLE public.students DROP CONSTRAINT IF EXISTS students_status_check;
ALTER TABLE public.students ADD CONSTRAINT students_status_check CHECK (status IN ('Active', 'Completed', 'Left'));
COMMIT;
