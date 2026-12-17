-- IMS Module 03 – Admission management (client final change list: ADM-01..07).
-- PostgreSQL 16+ (tested locally on 18.6).
--
-- WHAT: additive, plus one relaxed rule.
--   * students.guardian_name may be empty: the admission form no longer asks for it (ADM-01). Stored names stay.
--   * students.title and students.parent_mobile: new, nullable, copied from the enquiry at admission (ADM-07).
--   Nothing else is needed: students already has education_qualification, photo_file_id and a nullable email, and the
--   conversion history uses enquiry_activities and audit_logs as they are.
-- DATA: no UPDATE/DELETE of existing rows. Student IDs and number sequences are not touched.
-- GRANTS: the API role keeps its table-level rights on students, which cover the new columns. Module 02 gave
--   message_templates rights to ims_api only; a database whose API role is knowit_ims_api gets the same rights here.
-- WHEN: after 2026-12-15_enquiry_module_02.sql and BEFORE the Module 03 API starts (it reads the new columns).
-- Safe to run twice. Rollback: 2026-12-16_admission_module_03_ROLLBACK.sql (owner approval required, see that file).

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';

DO $p$
BEGIN
  IF to_regclass('public.message_templates') IS NULL THEN
    RAISE EXCEPTION 'IMS_M03_REFUSED: apply 2026-12-15_enquiry_module_02.sql first';
  END IF;
END $p$;

ALTER TABLE public.students
  ALTER COLUMN guardian_name DROP NOT NULL,
  ADD COLUMN IF NOT EXISTS title         varchar(10),
  ADD COLUMN IF NOT EXISTS parent_mobile varchar(20);

DO $c$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'students_title_check' AND conrelid = 'public.students'::regclass) THEN
    ALTER TABLE public.students ADD CONSTRAINT students_title_check CHECK (title IS NULL OR title IN ('Mr.', 'Mrs.', 'Miss'));
  END IF;
END $c$;

DO $g$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'knowit_ims_api') AND has_table_privilege('knowit_ims_api', 'public.students', 'INSERT') THEN
    GRANT SELECT, INSERT, UPDATE ON public.message_templates TO knowit_ims_api;
    DROP POLICY IF EXISTS knowit_ims_api_select ON public.message_templates;
    DROP POLICY IF EXISTS knowit_ims_api_insert ON public.message_templates;
    DROP POLICY IF EXISTS knowit_ims_api_update ON public.message_templates;
    CREATE POLICY knowit_ims_api_select ON public.message_templates FOR SELECT TO knowit_ims_api USING (true);
    CREATE POLICY knowit_ims_api_insert ON public.message_templates FOR INSERT TO knowit_ims_api WITH CHECK (true);
    CREATE POLICY knowit_ims_api_update ON public.message_templates FOR UPDATE TO knowit_ims_api USING (true) WITH CHECK (true);
  END IF;
END $g$;

-- Self-check: fail loudly instead of half-applying.
DO $v$
DECLARE r text;
BEGIN
  IF (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'students'
        AND column_name IN ('guardian_name', 'title', 'parent_mobile') AND is_nullable = 'YES') <> 3 THEN
    RAISE EXCEPTION 'IMS_M03_INCOMPLETE: students columns are not as expected';
  END IF;
  -- Whichever API role this database uses must reach what Module 03 reads and writes.
  FOREACH r IN ARRAY ARRAY['ims_api', 'knowit_ims_api'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) AND has_table_privilege(r, 'public.enquiries', 'INSERT') AND NOT (
         has_table_privilege(r, 'public.students', 'SELECT') AND has_table_privilege(r, 'public.students', 'INSERT')
         AND has_table_privilege(r, 'public.students', 'UPDATE') AND has_table_privilege(r, 'public.files', 'INSERT')
         AND has_table_privilege(r, 'public.files', 'UPDATE') AND has_table_privilege(r, 'public.message_templates', 'SELECT')) THEN
      RAISE EXCEPTION 'IMS_M03_INCOMPLETE: role % lacks rights on students, files or message_templates', r;
    END IF;
  END LOOP;
END $v$;

COMMIT;
