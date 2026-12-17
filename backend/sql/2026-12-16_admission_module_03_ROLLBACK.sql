-- ROLLBACK of 2026-12-16_admission_module_03.sql. DESTRUCTIVE for data entered after the release: it drops the title and
-- the parent / relative number of every student.
--
-- Prefer a code-only rollback: the Module 02 API works on this schema unchanged (it ignores the new columns, always sends
-- a guardian name itself, and shows an empty one as blank). Student photos stay: their files, "files" rows and
-- students.photo_file_id existed before Module 03 and are not touched here.
-- Run this file only with the project owner's written approval and after a verified backup. It refuses to run unless the
-- session carries that approval:   SET ims.admission_m03_rollback_approval = '<change reference>';
-- It also stops while students without a guardian name exist, because the old rule can't hold for them.
-- The message_templates rights given to knowit_ims_api belong to Module 02 and stay.

SET client_min_messages = warning;
BEGIN;
DO $g$
BEGIN
  IF coalesce(current_setting('ims.admission_m03_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_M03_ROLLBACK_NOT_APPROVED: set ims.admission_m03_rollback_approval to the owner-approved change reference';
  END IF;
  IF EXISTS (SELECT 1 FROM public.students WHERE guardian_name IS NULL) THEN
    RAISE EXCEPTION 'IMS_M03_ROLLBACK_BLOCKED: students without a guardian name exist; use a code-only rollback instead';
  END IF;
END $g$;

ALTER TABLE public.students
  DROP CONSTRAINT IF EXISTS students_title_check,
  DROP COLUMN IF EXISTS title, DROP COLUMN IF EXISTS parent_mobile,
  ALTER COLUMN guardian_name SET NOT NULL;
COMMIT;
