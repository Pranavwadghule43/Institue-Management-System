-- IMS: final Aadhaar removal (26 Nov 2026). PostgreSQL / Supabase. DESTRUCTIVE SCHEMA CHANGE (drops six empty columns).
--
-- Client decision: Updaate Computers has already approved the removal of Aadhaar collection and storage from IMS, as
-- confirmed by the project owner. No additional client authorization is required for this approved scope.
--
-- Source: Dhruvank's commit 06f43d6 (branch dhruvank-dpdp-aadhaar-removal), combined at Gate 3 with the Gate 2 safeguards
-- (commit 0d54ecc). It replaces 2026-11-25_aadhaar_block_new_values.sql and 2026-11-25_aadhaar_DELETE_requires_approval.sql.
-- The optional schema guard (event trigger) is in 2026-11-26_aadhaar_schema_guard_OPTIONAL.sql and is NOT run by this file.
--
-- What it does, in ONE transaction (all or nothing):
--   0. Execution gate: refuses to run, changing nothing, unless the SAME session first sets the internal change reference
--      (explicit authorization to run this destructive SQL; it is written to the audit entry), so "apply every file in
--      sql/" can never drop anything by accident:
--          SET ims.aadhaar_deletion_approval = '<internal change reference, at least 8 characters>';
--   1. Preflight, with students and enquiries locked against writes. It stops without changing anything if:
--      - any of the six columns still holds a value (verified zero on Supabase on 26 Nov 2026; never cleared here), or
--      - any other object depends on them (a view, a policy, an index or constraint that also covers another column), or
--      - a trigger other than the old guard on students / enquiries runs a function that mentions Aadhaar (it would fail
--        on every insert once the columns are gone).
--   2. Removes the 25 Nov guard trigger on students and enquiries (it watches these columns), then the six columns
--      (RESTRICT). Indexes and constraints that cover ONLY these columns go with them and are listed first.
--   3. Keeps Aadhaar out afterwards: a trigger on service_job_documents refuses Aadhaar documents by type or file name, and
--      a trigger on files refuses renaming a job document's file to Aadhaar (Udyog Aadhaar / MSME is allowed in both).
--   4. Writes one audit entry: column names and the change reference only, no data.
--
-- ORDER (see docs/DPDP_AADHAAR_REMOVAL.md and _local/deployment runbook):
--   a. Every backend that still reads these columns is stopped or upgraded FIRST (integration/mysql84-dhruvank @ 7ec0c92
--      and older read them and would fail once they are gone).
--   b. Take and verify an encrypted backup: scripts/backup_db.py backup, then verify <file>.
--   c. Run 2026-11-25_aadhaar_inventory_READ_ONLY.sql and keep its result (the "before").
--   d. In ONE session:  SET ims.aadhaar_deletion_approval = '<change reference>';  then this file
--      (psql -v ON_ERROR_STOP=1 -f ..., or the Supabase SQL editor as one script).
--   e. Run the inventory again: no Aadhaar columns, no Aadhaar documents; only the ims_refuse_aadhaar_* safeguards.
--
-- Safe to run twice: the second run finds nothing to drop, re-creates the safeguards and writes no audit entry.
-- Touches only: the six columns, the indexes/constraints that exist only for them, the old guard trigger and its function,
-- and the safeguard objects named ims_refuse_aadhaar_*. No rows are deleted or changed (one audit row is added).

SET client_min_messages = notice;
BEGIN;
SET LOCAL lock_timeout = '5s';         -- fail fast instead of queueing behind app traffic; just run it again
SET LOCAL statement_timeout = '120s';

-- ------------------------------------------------------------------ 0. Execution gate (Gate 2, kept)
DO $gate$
BEGIN
  IF length(btrim(coalesce(current_setting('ims.aadhaar_deletion_approval', true), ''))) < 8 THEN
    RAISE EXCEPTION 'IMS_AADHAAR_DELETION_NOT_APPROVED: set ims.aadhaar_deletion_approval to the internal change reference first'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
END $gate$;

-- ------------------------------------------------------------------ 1. Preflight
-- No writes to these tables between the checks below and the column drops (reads go on until the ALTER).
LOCK TABLE public.students, public.enquiries IN SHARE ROW EXCLUSIVE MODE;

CREATE TEMP TABLE aadhaar_cols ON COMMIT DROP AS
  SELECT a.attrelid AS rel, a.attrelid::regclass::text AS tbl, a.attnum, a.attname::text AS col
    FROM pg_attribute a
   WHERE a.attrelid IN (to_regclass('public.students'), to_regclass('public.enquiries'))
     AND a.attname IN ('aadhaar_ciphertext', 'aadhaar_last4', 'aadhaar_lookup_hash')
     AND a.attnum > 0 AND NOT a.attisdropped;

DO $pre$
DECLARE c record; n bigint; problems text := ''; removed text := '';
BEGIN
  -- a. No values may remain (verified zero on Supabase; this guards against anything written since).
  FOR c IN SELECT * FROM aadhaar_cols ORDER BY tbl, col LOOP
    EXECUTE format('SELECT count(*) FROM %s WHERE %I IS NOT NULL', c.tbl, c.col) INTO n;
    IF n > 0 THEN problems := problems || format(E'\n  %s.%s holds %s value(s)', c.tbl, c.col, n); END IF;
  END LOOP;

  -- b. Every object that depends on these columns must exist only for them.
  FOR c IN
    SELECT d.classid::regclass::text AS kind,
           CASE d.classid
             WHEN 'pg_class'::regclass      THEN d.objid::regclass::text
             WHEN 'pg_constraint'::regclass THEN (SELECT conname::text FROM pg_constraint WHERE oid = d.objid)
             WHEN 'pg_trigger'::regclass    THEN (SELECT tgname::text FROM pg_trigger WHERE oid = d.objid)
             WHEN 'pg_policy'::regclass     THEN (SELECT polname::text FROM pg_policy WHERE oid = d.objid)
             WHEN 'pg_rewrite'::regclass    THEN (SELECT 'view ' || ev_class::regclass::text FROM pg_rewrite WHERE oid = d.objid)
             ELSE d.objid::text END AS name,
           d.classid, d.objid
      FROM pg_depend d
     WHERE d.refclassid = 'pg_class'::regclass
       AND (d.refobjid, d.refobjsubid) IN (SELECT rel, attnum FROM aadhaar_cols)
       AND d.classid <> 'pg_attrdef'::regclass          -- a column's own default goes with the column
     GROUP BY d.classid, d.objid
  LOOP
    IF c.classid = 'pg_class'::regclass
       AND NOT EXISTS (SELECT 1 FROM pg_depend o                  -- an index: every column it uses must be an Aadhaar column
                        WHERE o.classid = 'pg_class'::regclass AND o.objid = c.objid
                          AND o.refclassid = 'pg_class'::regclass AND o.refobjsubid > 0
                          AND (o.refobjid, o.refobjsubid) NOT IN (SELECT rel, attnum FROM aadhaar_cols)) THEN
      removed := removed || format(E'\n  index %s', c.name);
    ELSIF c.classid = 'pg_constraint'::regclass
       AND (SELECT bool_and(k = ANY (SELECT x.attnum FROM aadhaar_cols x WHERE x.rel = con.conrelid))
              FROM pg_constraint con, unnest(con.conkey) k WHERE con.oid = c.objid) THEN
      removed := removed || format(E'\n  constraint %s', c.name);
    ELSE
      problems := problems || format(E'\n  %s %s depends on an Aadhaar column and on other things', c.kind, c.name);
    END IF;
  END LOOP;

  -- c. Trigger functions are not tracked as dependencies: one that reads an Aadhaar column would break every insert.
  FOR c IN SELECT t.tgname::text AS trg, t.tgrelid::regclass::text AS tbl, p.oid::regprocedure::text AS fn
             FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
            WHERE t.tgrelid IN (to_regclass('public.students'), to_regclass('public.enquiries')) AND NOT t.tgisinternal
              AND t.tgname <> 'ims_refuse_new_aadhaar' AND p.prosrc ~* '(a+d+h*a+a*r|adhar|uidai)'
  LOOP
    problems := problems || format(E'\n  trigger %s on %s runs %s, which mentions Aadhaar', c.trg, c.tbl, c.fn);
  END LOOP;

  IF problems <> '' THEN
    RAISE EXCEPTION 'Stopped, nothing changed:%', problems
      USING HINT = 'Send this message to the developer. Do not drop anything by hand.';
  END IF;
  RAISE NOTICE 'Preflight OK. Columns to drop: %. Also removed with them: %',
    coalesce((SELECT string_agg(tbl || '.' || col, ', ' ORDER BY tbl, col) FROM aadhaar_cols), 'none (already removed)'),
    CASE WHEN removed = '' THEN 'nothing' ELSE removed END;
END $pre$;

-- Remember what this run removes, for the audit entry and the result table.
CREATE TEMP TABLE aadhaar_removed ON COMMIT DROP AS SELECT tbl, col FROM aadhaar_cols;

-- ------------------------------------------------------------------ 2. Remove the columns
-- The old guard goes BEFORE the columns it watches, and goes even when the columns are already gone.
DROP TRIGGER IF EXISTS ims_refuse_new_aadhaar ON public.students;
DROP TRIGGER IF EXISTS ims_refuse_new_aadhaar ON public.enquiries;
DROP FUNCTION IF EXISTS public.ims_refuse_new_aadhaar();

ALTER TABLE public.students
  DROP COLUMN IF EXISTS aadhaar_ciphertext,
  DROP COLUMN IF EXISTS aadhaar_last4,
  DROP COLUMN IF EXISTS aadhaar_lookup_hash;          -- RESTRICT (default): fails if anything unexpected still depends
ALTER TABLE public.enquiries
  DROP COLUMN IF EXISTS aadhaar_ciphertext,
  DROP COLUMN IF EXISTS aadhaar_last4,
  DROP COLUMN IF EXISTS aadhaar_lookup_hash;

-- ------------------------------------------------------------------ 3. Refuse Aadhaar documents
CREATE OR REPLACE FUNCTION public.ims_refuse_aadhaar_document() RETURNS trigger LANGUAGE plpgsql SET search_path TO 'public' AS $f$
DECLARE label text;
BEGIN
  SELECT coalesce(NEW.document_type, '') || ' ' || coalesce(f.original_name, '') INTO label FROM public.files f WHERE f.id = NEW.file_id;
  label := coalesce(label, coalesce(NEW.document_type, ''));
  -- Udyog Aadhaar is an MSME business registration, not a person's Aadhaar: it is allowed.
  label := regexp_replace(label, 'udyog[^a-z]*(aadhaa?r|aadhar|adhaar|adhar)', ' ', 'gi');
  IF label ~* '(^|[^a-z])(aadhaa?r|aadhar|adhaar|adhar|uidai)(card)?([^a-z]|$)' THEN
    RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: Aadhaar documents are not collected by IMS'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $f$;
REVOKE ALL ON FUNCTION public.ims_refuse_aadhaar_document() FROM PUBLIC;

-- Only the columns that name the document: hiding an old document (deleted_at) must keep working.
DROP TRIGGER IF EXISTS ims_refuse_aadhaar_document ON public.service_job_documents;
CREATE TRIGGER ims_refuse_aadhaar_document BEFORE INSERT OR UPDATE OF document_type, file_id ON public.service_job_documents
  FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_aadhaar_document();

-- A job document's file can't be renamed to Aadhaar afterwards (Gate 2 guard, kept).
CREATE OR REPLACE FUNCTION public.ims_refuse_aadhaar_file_name() RETURNS trigger LANGUAGE plpgsql SET search_path TO 'public' AS $f$
BEGIN
  IF NEW.original_name IS DISTINCT FROM OLD.original_name
     AND regexp_replace(NEW.original_name, 'udyog[^a-z]*(aadhaa?r|aadhar|adhaar|adhar)', ' ', 'gi')
         ~* '(^|[^a-z])(aadhaa?r|aadhar|adhaar|adhar|uidai)(card)?([^a-z]|$)'
     AND EXISTS (SELECT 1 FROM public.service_job_documents d WHERE d.file_id = NEW.id) THEN
    RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: Aadhaar documents are not collected by IMS'
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $f$;
REVOKE ALL ON FUNCTION public.ims_refuse_aadhaar_file_name() FROM PUBLIC;

DROP TRIGGER IF EXISTS ims_refuse_aadhaar_file_name ON public.files;
CREATE TRIGGER ims_refuse_aadhaar_file_name BEFORE UPDATE OF original_name ON public.files
  FOR EACH ROW EXECUTE FUNCTION public.ims_refuse_aadhaar_file_name();

-- ------------------------------------------------------------------ 4. Audit entry (names and change reference only, no data)
INSERT INTO public.audit_logs (actor_id, category, action, entity_type, entity_id, summary, after_data)
SELECT NULL, 'Deleted', 'AADHAAR_COLUMNS_DROPPED', 'Database', 'students+enquiries',
       format('Aadhaar removed from IMS: %s empty column(s) dropped; document guards in place', count(*)),
       jsonb_build_object('columns', coalesce(jsonb_agg(tbl || '.' || col ORDER BY tbl, col), '[]'::jsonb),
                          'change_reference', btrim(current_setting('ims.aadhaar_deletion_approval')))
  FROM aadhaar_removed
HAVING count(*) > 0;                    -- a repeat run that drops nothing adds no entry

-- Result: what this run dropped (empty on a second run).
SELECT tbl || '.' || col AS dropped_column FROM aadhaar_removed ORDER BY 1;
COMMIT;

-- Check (read-only): expect the two triggers and 'columns left' = 0.
SELECT 'trigger' AS safeguard, tgname::text AS name, tgrelid::regclass::text AS on_object
  FROM pg_trigger WHERE tgname IN ('ims_refuse_aadhaar_document', 'ims_refuse_aadhaar_file_name')
UNION ALL
SELECT 'columns left', count(*)::text, 'must be 0'
  FROM information_schema.columns
 WHERE table_schema = 'public' AND column_name ~* '(aadhaa?r|aadhar|adhaar|adhar|uidai)' AND column_name !~* 'udyog'
ORDER BY 1, 2;
