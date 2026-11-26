-- IMS: OPTIONAL schema guard against new Aadhaar columns (26 Nov 2026). NOT part of the standard migration sequence.
--
-- Source: the event trigger proposed in Dhruvank's commit 06f43d6 (inside 2026-11-26_aadhaar_final_removal.sql), moved
-- here at Gate 3 so the standard migration has no database-wide side effect.
--
-- Why optional:
--   * An event trigger is DATABASE-WIDE: it runs after every CREATE TABLE / ALTER TABLE / CREATE VIEW by any role the
--     platform does not exempt, in every schema (the function itself only looks at "public"). A defect in it would block
--     unrelated schema changes, including developers' and dashboard changes.
--   * On Supabase only the postgres role may create event triggers (supautils). Never grant extra privileges to install it.
--   * The same rule is already enforced without it: the API refuses Aadhaar fields, the models map no Aadhaar column
--     (tests/test_aadhaar_final.py), the ims_api role cannot create or alter tables, and the inventory finds any column.
--
-- Install only with the project owner's agreement, after 2026-11-26_aadhaar_final_removal.sql, as the postgres role.
-- If the role may not create event triggers it prints a NOTICE and changes nothing. Remove with:
--   DROP EVENT TRIGGER IF EXISTS ims_refuse_aadhaar_columns; DROP FUNCTION IF EXISTS public.ims_refuse_aadhaar_columns();

SET client_min_messages = notice;
BEGIN;

CREATE OR REPLACE FUNCTION public.ims_refuse_aadhaar_columns() RETURNS event_trigger LANGUAGE plpgsql
  SET search_path TO 'pg_catalog' AS $f$
DECLARE r record; found text;
BEGIN
  FOR r IN SELECT objid, object_identity FROM pg_event_trigger_ddl_commands()
            WHERE schema_name = 'public' AND object_type IN ('table', 'table column', 'view', 'materialized view')
              AND classid = 'pg_class'::regclass
  LOOP
    SELECT string_agg(quote_ident(a.attname), ', ') INTO found
      FROM pg_attribute a
     WHERE a.attrelid = r.objid AND a.attnum > 0 AND NOT a.attisdropped
       AND a.attname ~* '(aadhaa?r|aadhar|adhaar|adhar|uidai)' AND a.attname !~* 'udyog';
    IF found IS NOT NULL THEN
      RAISE EXCEPTION 'IMS_AADHAAR_NOT_COLLECTED: IMS does not store Aadhaar; column % on % refused', found, r.object_identity
        USING ERRCODE = 'check_violation';
    END IF;
  END LOOP;
END $f$;
REVOKE ALL ON FUNCTION public.ims_refuse_aadhaar_columns() FROM PUBLIC;

DO $guard$
BEGIN
  DROP EVENT TRIGGER IF EXISTS ims_refuse_aadhaar_columns;
  CREATE EVENT TRIGGER ims_refuse_aadhaar_columns ON ddl_command_end
    WHEN TAG IN ('CREATE TABLE', 'CREATE TABLE AS', 'ALTER TABLE', 'CREATE VIEW', 'CREATE MATERIALIZED VIEW')
    EXECUTE FUNCTION public.ims_refuse_aadhaar_columns();
  RAISE NOTICE 'Schema guard installed (event trigger ims_refuse_aadhaar_columns).';
EXCEPTION WHEN insufficient_privilege THEN
  RAISE NOTICE 'Schema guard NOT installed: this role may not create event triggers (only the unused function exists).';
END $guard$;

COMMIT;
