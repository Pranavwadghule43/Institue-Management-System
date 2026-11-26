-- ============================================================================================================
-- 25 Nov 2026 — Aadhaar removal, TASK A4: DESTRUCTIVE. *** RUN ONLY THROUGH THE CHANGE PROCEDURE BELOW. ***
-- Client decision: Updaate Computers has already approved the removal of Aadhaar collection and storage from IMS, as confirmed
-- by the project owner. No additional client authorization is required for this approved scope.
-- ============================================================================================================
-- What it does (one transaction, all or nothing):
--   1. records the counts it is about to delete;
--   2. clears every stored Aadhaar value (ciphertext, lookup hash, last 4 digits) on students and enquiries;
--   3. marks every Aadhaar document row deleted (the FILES are removed afterwards by scripts/aadhaar_documents.py);
--   4. drops the guard triggers that watch the Aadhaar columns, THEN the three columns on both tables (and their indexes);
--   5. writes one audit entry with the counts (no values).
--
-- BEFORE running — every box must be ticked and kept with the internal change record:
--   [ ] An internal change reference exists for this run (who runs it, when). No new client approval is needed.
--   [ ] No legal hold or legal retention duty applies to these values (see docs/DPDP_AADHAAR_REMOVAL.md, "Retention").
--   [ ] 2026-11-25_aadhaar_inventory_READ_ONLY.sql was run and its result saved (the "before" counts).
--   [ ] A fresh encrypted backup exists (scripts/backup_db.py backup) and was verified (scripts/backup_db.py verify).
--       It is kept only for the agreed rollback window (e.g. 30 days), then destroyed — it still holds the old values.
--   [ ] The application from branch dpdp-aadhaar-removal (or later) is deployed: it does not read these columns.
--   [ ] 2026-11-25_aadhaar_block_new_values.sql was applied (its students / enquiries triggers are dropped here, before
--       the columns; its document and file-name triggers stay). Running it again afterwards is safe: it creates no trigger
--       on a table without Aadhaar columns.
--
-- EXECUTION GATE (Gate 2): this file refuses to run — and changes nothing — unless the SAME session first sets the internal
-- change reference (explicit authorization to run destructive SQL, kept in the audit entry), so "apply every file in sql/"
-- can never delete data by accident:
--     SET ims.aadhaar_deletion_approval = '<internal change reference, at least 8 characters>';
--
-- AFTER running:
--   * Run scripts/aadhaar_documents.py delete --confirm to remove the document files from FILE_STORAGE_ROOT.
--   * Run the inventory again: parts 1-3 must show no Aadhaar columns, records or visible documents.
--   * Old values stay in Supabase backups / point-in-time recovery until they age out (plan retention), and in the
--     table's old row versions until VACUUM: run `VACUUM (FULL, ANALYZE) public.students, public.enquiries;` in a quiet
--     period (it locks the tables briefly; it cannot run inside this transaction).
-- ROLLBACK: restore the two tables (or the database) from the backup taken above into a spare database and copy back.
-- ============================================================================================================
SET client_min_messages = warning;
BEGIN;

DO $approval$
BEGIN
  IF length(btrim(coalesce(current_setting('ims.aadhaar_deletion_approval', true), ''))) < 8 THEN
    RAISE EXCEPTION 'IMS_AADHAAR_DELETION_NOT_APPROVED: set ims.aadhaar_deletion_approval to the internal change reference first'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
END $approval$;

CREATE TEMP TABLE aadhaar_removal_counts (students bigint, enquiries bigint, documents bigint) ON COMMIT DROP;

DO $remove$
DECLARE n_students bigint := 0; n_enquiries bigint := 0; n_docs bigint := 0; n bigint; t text; cols text[];
  doc_match constant text := $m$(coalesce(d.document_type, '') || ' ' || f.original_name) ~* '(^|[^a-z])(aadhaa?r|aadhar|adhaar|adhar)(card)?([^a-z]|$)'
                     AND (coalesce(d.document_type, '') || ' ' || f.original_name) !~* 'udyog[ _.-]*(aadhaa?r|aadhar|adhaar|adhar)'$m$;
BEGIN
  -- 1 + 2. Count and clear stored values, table by table. Works on whichever of the three columns still exist (none on a
  -- second run, some after an interrupted manual change).
  FOREACH t IN ARRAY ARRAY['students', 'enquiries'] LOOP
    EXECUTE format('LOCK TABLE public.%I IN ACCESS EXCLUSIVE MODE', t);
    SELECT array_agg(attname::text ORDER BY attname) INTO cols FROM pg_attribute
     WHERE attrelid = format('public.%I', t)::regclass AND attnum > 0 AND NOT attisdropped
       AND attname IN ('aadhaar_ciphertext', 'aadhaar_lookup_hash', 'aadhaar_last4');
    n := 0;
    IF cols IS NOT NULL THEN
      EXECUTE (SELECT format('UPDATE public.%I SET %s WHERE %s', t, string_agg(format('%I = NULL', c), ', '),
                             string_agg(format('%I IS NOT NULL', c), ' OR ')) FROM unnest(cols) AS c);
      GET DIAGNOSTICS n = ROW_COUNT;
    END IF;
    IF t = 'students' THEN n_students := n; ELSE n_enquiries := n; END IF;
    -- 4. The guard trigger goes BEFORE the columns it watches, and goes even when the columns are already gone.
    EXECUTE format('DROP TRIGGER IF EXISTS ims_refuse_new_aadhaar ON public.%I', t);
    IF cols IS NOT NULL THEN
      EXECUTE (SELECT format('ALTER TABLE public.%I %s', t, string_agg(format('DROP COLUMN %I', c), ', ')) FROM unnest(cols) AS c);
    END IF;
  END LOOP;
  DROP FUNCTION IF EXISTS public.ims_refuse_new_aadhaar();

  -- 3. Hide Aadhaar documents in the app (the FILES are removed by scripts/aadhaar_documents.py).
  EXECUTE 'UPDATE public.files f SET deleted_at = coalesce(f.deleted_at, now()) FROM public.service_job_documents d
            WHERE f.id = d.file_id AND ' || doc_match;
  EXECUTE 'UPDATE public.service_job_documents d SET deleted_at = now() FROM public.files f
            WHERE f.id = d.file_id AND d.deleted_at IS NULL AND ' || doc_match;
  GET DIAGNOSTICS n_docs = ROW_COUNT;

  INSERT INTO aadhaar_removal_counts VALUES (n_students, n_enquiries, n_docs);
  -- 5. One audit entry with the counts only (the audit log is append-only: INSERT is allowed).
  IF n_students + n_enquiries + n_docs > 0 THEN
    INSERT INTO public.audit_logs (actor_id, category, action, entity_type, entity_id, summary, after_data)
    VALUES (NULL, 'Deleted', 'AADHAAR_DATA_DELETED', 'Database', 'students+enquiries+documents',
            format('Aadhaar removed (approved): %s students, %s enquiries, %s documents', n_students, n_enquiries, n_docs),
            jsonb_build_object('students', n_students, 'enquiries', n_enquiries, 'documents', n_docs,
                               'approval', btrim(current_setting('ims.aadhaar_deletion_approval'))));
  END IF;
END $remove$;

SELECT * FROM aadhaar_removal_counts;  -- what was removed (0 0 0 on a second run)
COMMIT;
