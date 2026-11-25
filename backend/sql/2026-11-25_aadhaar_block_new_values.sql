-- 25 Nov 2026 — Aadhaar removal, TASK A4: NON-DESTRUCTIVE database guard. No data is changed or deleted.
-- The application (branch dpdp-aadhaar-removal) already refuses Aadhaar. This guard makes the database refuse it too,
-- for any client or script that bypasses the API:
--   * students / enquiries: a NEW Aadhaar value can't be written (insert, or update to a different non-empty value).
--     Clearing an old value (setting it to NULL) is still allowed, so the approved deletion migration can run later.
--   * service_job_documents: a document can't be added, or retyped, as Aadhaar ("Udyog Aadhaar" — MSME — is allowed);
--     files: a file that belongs to a job document can't be renamed to Aadhaar.
-- Shared database: run only after review/approval (it is a schema change, though not destructive).
--
-- Gate 2 (ordering): safe in ANY order relative to 2026-11-25_aadhaar_DELETE_requires_approval.sql, and safe to run twice.
--   * The guard function names no Aadhaar column: it looks at the columns the row really has, so a trigger that outlives
--     the columns can never break inserts or updates ("record new has no field aadhaar_ciphertext").
--   * The students / enquiries trigger is only created while the table still has an Aadhaar column. Run after the
--     deletion migration, this file creates none and removes any stale one.
SET client_min_messages = warning;
BEGIN;

CREATE OR REPLACE FUNCTION public.ims_refuse_new_aadhaar() RETURNS trigger LANGUAGE plpgsql SET search_path TO 'public' AS $f$
DECLARE after_row jsonb := to_jsonb(NEW); before_row jsonb := '{}'; col text;
BEGIN
  IF TG_OP = 'UPDATE' THEN before_row := to_jsonb(OLD); END IF;
  FOR col IN SELECT k FROM jsonb_object_keys(after_row) AS k WHERE k ~* '(a+d+h*a+a*r|adhar|uidai)' LOOP
    IF after_row ->> col IS NOT NULL AND after_row ->> col IS DISTINCT FROM before_row ->> col THEN
      RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: Aadhaar is no longer collected by IMS (%)', TG_TABLE_NAME
        USING ERRCODE = 'check_violation';
    END IF;
  END LOOP;
  RETURN NEW;
END $f$;

DO $guard$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['students', 'enquiries'] LOOP
    -- The table is locked first, so the columns can't be dropped between the check and the trigger.
    EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE', t);
    EXECUTE format('DROP TRIGGER IF EXISTS ims_refuse_new_aadhaar ON public.%I', t);
    IF EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = format('public.%I', t)::regclass AND attnum > 0 AND NOT attisdropped
                AND attname ~* '(a+d+h*a+a*r|adhar|uidai)') THEN
      EXECUTE format('CREATE TRIGGER ims_refuse_new_aadhaar BEFORE INSERT OR UPDATE ON public.%I
                      FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_new_aadhaar()', t);
    END IF;
  END LOOP;
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgfoid = 'public.ims_refuse_new_aadhaar()'::regprocedure) THEN
    DROP FUNCTION public.ims_refuse_new_aadhaar();  -- columns already removed: nothing left to guard
  END IF;
END $guard$;

CREATE OR REPLACE FUNCTION public.ims_refuse_aadhaar_document() RETURNS trigger LANGUAGE plpgsql SET search_path TO 'public' AS $f$
DECLARE label text;
BEGIN
  SELECT coalesce(NEW.document_type, '') || ' ' || coalesce(f.original_name, '') INTO label FROM public.files f WHERE f.id = NEW.file_id;
  label := coalesce(label, coalesce(NEW.document_type, ''));
  IF label ~* '(^|[^a-z])(aadhaa?r|aadhar|adhaar|adhar)(card)?([^a-z]|$)'
     AND label !~* 'udyog[ _.-]*(aadhaa?r|aadhar|adhaar|adhar)' THEN
    RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: Aadhaar documents are no longer collected by IMS'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $f$;

-- Only the columns that name the document: hiding an old document (deleted_at) must keep working.
DROP TRIGGER IF EXISTS ims_refuse_aadhaar_document ON public.service_job_documents;
CREATE TRIGGER ims_refuse_aadhaar_document BEFORE INSERT OR UPDATE OF document_type, file_id ON public.service_job_documents
  FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_aadhaar_document();

CREATE OR REPLACE FUNCTION public.ims_refuse_aadhaar_file_name() RETURNS trigger LANGUAGE plpgsql SET search_path TO 'public' AS $f$
BEGIN
  IF NEW.original_name IS DISTINCT FROM OLD.original_name
     AND NEW.original_name ~* '(^|[^a-z])(aadhaa?r|aadhar|adhaar|adhar)(card)?([^a-z]|$)'
     AND NEW.original_name !~* 'udyog[ _.-]*(aadhaa?r|aadhar|adhaar|adhar)'
     AND EXISTS (SELECT 1 FROM public.service_job_documents d WHERE d.file_id = NEW.id) THEN
    RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: Aadhaar documents are no longer collected by IMS'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $f$;

DROP TRIGGER IF EXISTS ims_refuse_aadhaar_file_name ON public.files;
CREATE TRIGGER ims_refuse_aadhaar_file_name BEFORE UPDATE OF original_name ON public.files
  FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_aadhaar_file_name();

COMMIT;

-- Check (read-only): expect 4 triggers before the deletion migration, 2 (documents, files) after it.
SELECT tgname AS trigger, tgrelid::regclass::text AS on_table
  FROM pg_trigger WHERE tgname IN ('ims_refuse_new_aadhaar', 'ims_refuse_aadhaar_document', 'ims_refuse_aadhaar_file_name') ORDER BY 2;

/* ---------------------------------------------------------------- MySQL 8.4 equivalent (production target, paused)
-- MySQL triggers name their columns: create these only while the columns exist, and drop them BEFORE the columns.
DELIMITER //
CREATE TRIGGER ims_refuse_new_aadhaar_students_ins BEFORE INSERT ON students FOR EACH ROW
  IF NEW.aadhaar_ciphertext IS NOT NULL OR NEW.aadhaar_lookup_hash IS NOT NULL OR NEW.aadhaar_last4 IS NOT NULL THEN
    SIGNAL SQLSTATE '23514' SET MESSAGE_TEXT = 'IMS_AADHAAR_NOT_COLLECTED'; END IF;//
CREATE TRIGGER ims_refuse_new_aadhaar_students_upd BEFORE UPDATE ON students FOR EACH ROW
  IF (NEW.aadhaar_ciphertext IS NOT NULL AND NOT (NEW.aadhaar_ciphertext <=> OLD.aadhaar_ciphertext))
     OR (NEW.aadhaar_lookup_hash IS NOT NULL AND NOT (NEW.aadhaar_lookup_hash <=> OLD.aadhaar_lookup_hash))
     OR (NEW.aadhaar_last4 IS NOT NULL AND NOT (NEW.aadhaar_last4 <=> OLD.aadhaar_last4)) THEN
    SIGNAL SQLSTATE '23514' SET MESSAGE_TEXT = 'IMS_AADHAAR_NOT_COLLECTED'; END IF;//
-- (repeat both for enquiries)
DELIMITER ;
*/
