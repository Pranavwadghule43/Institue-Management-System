-- 23 Nov 2026 SEC-01 / SEC-14, narrowed at Gate 2 (25 Nov 2026) — close the Supabase Data API to IMS data and create a
-- limited role for the API.
-- WHO: the Supabase project owner, in the SQL editor, after review and approval (shared database).
-- WHEN: after 2026-11-23_security_patches.sql and 2026-11-25_security_rate_limits.sql.
--       Run 2026-11-23_check_data_api_access.sql before and after.
-- WHAT IT CHANGES:
--   * turns on row level security for every table in "public" (the API's own roles keep working: see below);
--   * removes every table / sequence / function privilege from anon and authenticated (the browser keys), now and for
--     objects created later by the role that runs this file; and takes EXECUTE on the IMS trigger functions from PUBLIC,
--     which is how the browser roles would otherwise still reach them (triggers fire without it);
--   * creates role ims_api (no password yet, cannot log in until the owner sets one) with exactly the table rights listed
--     in section 3, which are the ones backend/app uses: no blanket grant, DELETE on 9 tables only, append-only audit log,
--     no right to change users.role or account limits, no function EXECUTE, no schema changes.
-- WHAT IT DOES NOT CHANGE: no data, no existing developer role, its grants or its policies, no table owner, the postgres
-- login, service_role.
-- It ends with a self-check in the same transaction: if any rule above does not hold, everything is rolled back.
-- Safe to run twice; also corrects an ims_api created by the first (broader) version of this file.
SET client_min_messages = warning;
BEGIN;

-- 1. Row level security on every IMS table. Table owners and the postgres role are not affected by RLS.
DO $rls$
DECLARE t record;
BEGIN
  FOR t IN SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relrowsecurity LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.relname);
  END LOOP;
END $rls$;

-- 2. The browser roles get nothing in "public", now or later.
DO $web$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', r);
      EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', r);
      EXECUTE format('REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM %I', r);
      EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I', r);
      EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I', r);
      EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM %I', r);
    END IF;
  END LOOP;
END $web$;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
DO $fn$
DECLARE f record;
BEGIN
  FOR f IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public' AND p.prorettype = 'trigger'::regtype AND p.proname LIKE 'ims\_%' LOOP
    EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', f.sig);
  END LOOP;
END $fn$;

-- 3. The API's own role: data in and out, no DDL, no bypassing RLS, no superuser.
DO $role$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ims_api') THEN
    CREATE ROLE ims_api NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT;
  END IF;
END $role$;

-- Start from nothing (undoes the broader grants of the first version), then grant the list below.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM ims_api;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM ims_api;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM ims_api;
REVOKE ALL ON SCHEMA public FROM ims_api;
GRANT USAGE ON SCHEMA public TO ims_api;

-- s = SELECT, i = INSERT, u = UPDATE, d = DELETE. Where update_columns is given, UPDATE covers only those columns.
-- Checked by backend/tests/test_gate2_database.py (exact list, forbidden actions) and by running the whole test suite
-- with every API request executed as ims_api (IMS_TEST_API_ROLE=1).
CREATE TEMP TABLE ims_api_rights (table_name text PRIMARY KEY, verbs text NOT NULL, update_columns text) ON COMMIT DROP;
INSERT INTO ims_api_rights VALUES
  -- accounts and security
  ('account_limits',              'su',   'id'),   -- the account-cap trigger locks this row FOR UPDATE; the limits stay read-only
  ('users',                       'siu',  'full_name, mobile, designation, password_hash, is_active, failed_attempts, locked_until, last_login_at, must_change_password, recovery_key_hash, updated_at, deleted_at'),
  ('permissions',                 'si',   NULL),
  ('user_permissions',            'sid',  NULL),
  ('user_sessions',               'siu',  'revoked_at, last_activity_at'),
  ('login_attempts',              'si',   NULL),
  ('security_rate_limits',        'siud', 'window_start, hits'),
  ('audit_logs',                  'si',   NULL),   -- SEC-14: append-only
  ('backup_runs',                 's',    NULL),
  ('institute_settings',          'siu',  NULL),
  ('number_sequences',            'siu',  NULL),
  -- academics, enquiries, students
  ('courses',                     'siu',  NULL),
  ('course_subtypes',             'siu',  NULL),
  ('time_slots',                  'siu',  NULL),
  ('enquiries',                   'siu',  NULL),
  ('enquiry_activities',          'si',   NULL),
  ('enquiry_course_subtypes',     'sid',  NULL),
  ('students',                    'siu',  NULL),
  ('student_course_subtypes',     'sid',  NULL),
  ('student_time_slot_history',   'si',   NULL),
  -- fees
  ('student_installments',        'siud', NULL),
  ('student_payments',            'siu',  NULL),
  ('student_payment_allocations', 'sid',  NULL),   -- rebuilt from the valid payments after every payment / reversal
  ('fee_receipts',                'si',   NULL),
  ('fee_reminder_events',         'si',   NULL),
  -- services
  ('customers',                   'siu',  NULL),
  ('service_categories',          'siud', NULL),
  ('services',                    'siu',  NULL),
  ('service_jobs',                'siu',  NULL),
  ('service_job_items',           'si',   NULL),
  ('service_job_staff',           'sid',  NULL),
  ('service_job_events',          'si',   NULL),
  ('service_job_documents',       'siu',  NULL),   -- removal is a soft delete
  ('files',                       'siu',  NULL),
  ('service_bills',               'siu',  NULL),
  ('service_bill_items',          'sid',  NULL),   -- lines of an unpaid bill are replaced on edit
  ('service_payments',            'si',   NULL),
  ('service_bill_adjustments',    'si',   NULL),   -- QA-02 carry-overs / refunds: append-only (2026-11-26_service_bill_adjustments.sql)
  ('whatsapp_document_deliveries','siu',  NULL),
  -- expenses
  ('expense_categories',          'siu',  NULL),
  ('expenses',                    'siu',  NULL);   -- removal is a soft delete
-- Module 02 (2026-12-15_enquiry_module_02.sql): listed only once that table exists, so this file still runs before it.
INSERT INTO ims_api_rights SELECT 'message_templates', 'siu', NULL WHERE to_regclass('public.message_templates') IS NOT NULL;
-- Module 04 (2026-12-17_academics_module_04.sql): the same.
INSERT INTO ims_api_rights SELECT 'seat_limits', 'siu', NULL WHERE to_regclass('public.seat_limits') IS NOT NULL;
-- Password reset by email (2026-12-21_password_reset_email.sql): the same; the API may also change users.email.
INSERT INTO ims_api_rights SELECT 'password_reset_tokens', 'siu', 'used_at, revoked_at' WHERE to_regclass('public.password_reset_tokens') IS NOT NULL;
UPDATE ims_api_rights SET update_columns = update_columns || ', email' WHERE table_name = 'users'
   AND EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'email');

DO $grants$
DECLARE r record; s record; missing text; extra text;
BEGIN
  SELECT string_agg(x.table_name, ', ' ORDER BY x.table_name) INTO missing FROM ims_api_rights x WHERE to_regclass(format('public.%I', x.table_name)) IS NULL;
  IF missing IS NOT NULL THEN
    RAISE EXCEPTION 'IMS_LOCKDOWN_REFUSED: apply the earlier migrations first, missing tables: %', missing;
  END IF;
  SELECT string_agg(c.relname, ', ' ORDER BY c.relname) INTO extra FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT EXISTS (SELECT 1 FROM ims_api_rights x WHERE x.table_name = c.relname);
  IF extra IS NOT NULL THEN
    RAISE WARNING 'Tables not in the ims_api list get RLS and no ims_api access: %', extra;
  END IF;

  FOR r IN SELECT * FROM ims_api_rights LOOP
    IF r.verbs LIKE '%s%' THEN EXECUTE format('GRANT SELECT ON public.%I TO ims_api', r.table_name); END IF;
    IF r.verbs LIKE '%i%' THEN EXECUTE format('GRANT INSERT ON public.%I TO ims_api', r.table_name); END IF;
    IF r.verbs LIKE '%u%' THEN
      EXECUTE format('GRANT UPDATE %s ON public.%I TO ims_api', coalesce('(' || r.update_columns || ')', ''), r.table_name);
    END IF;
    IF r.verbs LIKE '%d%' THEN EXECUTE format('GRANT DELETE ON public.%I TO ims_api', r.table_name); END IF;

    -- 4. RLS policies for ims_api, one per granted action: the API checks permissions itself, so it sees every row.
    EXECUTE format('DROP POLICY IF EXISTS ims_api_rw ON public.%I', r.table_name);
    EXECUTE format('DROP POLICY IF EXISTS ims_api_read ON public.%I', r.table_name);
    EXECUTE format('DROP POLICY IF EXISTS ims_api_append ON public.%I', r.table_name);
    EXECUTE format('DROP POLICY IF EXISTS ims_api_select ON public.%I', r.table_name);
    EXECUTE format('DROP POLICY IF EXISTS ims_api_insert ON public.%I', r.table_name);
    EXECUTE format('DROP POLICY IF EXISTS ims_api_update ON public.%I', r.table_name);
    EXECUTE format('DROP POLICY IF EXISTS ims_api_delete ON public.%I', r.table_name);
    IF r.verbs LIKE '%s%' THEN EXECUTE format('CREATE POLICY ims_api_select ON public.%I FOR SELECT TO ims_api USING (true)', r.table_name); END IF;
    IF r.verbs LIKE '%i%' THEN EXECUTE format('CREATE POLICY ims_api_insert ON public.%I FOR INSERT TO ims_api WITH CHECK (true)', r.table_name); END IF;
    IF r.verbs LIKE '%u%' THEN EXECUTE format('CREATE POLICY ims_api_update ON public.%I FOR UPDATE TO ims_api USING (true) WITH CHECK (true)', r.table_name); END IF;
    IF r.verbs LIKE '%d%' THEN EXECUTE format('CREATE POLICY ims_api_delete ON public.%I FOR DELETE TO ims_api USING (true)', r.table_name); END IF;

    -- Identity columns need no sequence right. Only a "serial" column's own sequence does (USAGE: next value, no reset).
    IF r.verbs LIKE '%i%' THEN
      FOR s IN SELECT d.objid::regclass AS seq FROM pg_depend d JOIN pg_class q ON q.oid = d.objid AND q.relkind = 'S'
                WHERE d.refobjid = format('public.%I', r.table_name)::regclass AND d.classid = 'pg_class'::regclass
                  AND d.refobjsubid > 0 AND d.deptype = 'a' LOOP
        EXECUTE format('GRANT USAGE ON SEQUENCE %s TO ims_api', s.seq);
      END LOOP;
    END IF;
  END LOOP;

  -- Leftover policies of the first version on tables outside the list.
  FOR r IN SELECT tablename, policyname FROM pg_policies WHERE schemaname = 'public' AND 'ims_api' = ANY (roles)
            AND NOT EXISTS (SELECT 1 FROM ims_api_rights x WHERE x.table_name = tablename) LOOP
    EXECUTE format('DROP POLICY %I ON public.%I', r.policyname, r.tablename);
  END LOOP;
END $grants$;

-- 5. Self-check: any finding rolls the whole file back.
DO $check$
DECLARE problems text;
BEGIN
  SELECT string_agg(p, '; ') INTO problems FROM (
    SELECT 'ims_api has a role attribute it must not have' AS p FROM pg_roles
     WHERE rolname = 'ims_api' AND (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication)
    UNION ALL SELECT 'ims_api is a member of ' || m.roleid::regrole FROM pg_auth_members m WHERE m.member = 'ims_api'::regrole
    UNION ALL SELECT 'ims_api owns ' || c.relname FROM pg_class c WHERE c.relowner = 'ims_api'::regrole
    UNION ALL SELECT 'ims_api (directly or through PUBLIC) can create objects in public; run: REVOKE CREATE ON SCHEMA public FROM PUBLIC'
     WHERE has_schema_privilege('ims_api', 'public', 'CREATE')
    UNION ALL SELECT 'row level security is off on ' || c.relname FROM pg_class c
     WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p') AND NOT c.relrowsecurity
    UNION ALL SELECT 'ims_api must not have ' || v.verb || ' on ' || c.relname
      FROM pg_class c CROSS JOIN (VALUES ('SELECT', 's'), ('INSERT', 'i'), ('UPDATE', 'u'), ('DELETE', 'd'), ('TRUNCATE', '-'),
                                         ('REFERENCES', '-'), ('TRIGGER', '-')) AS v(verb, letter)
      LEFT JOIN ims_api_rights x ON x.table_name = c.relname
     WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
       AND has_table_privilege('ims_api', c.oid, v.verb)
       AND (coalesce(position(v.letter IN x.verbs), 0) = 0 OR (v.verb = 'UPDATE' AND x.update_columns IS NOT NULL))
    UNION ALL SELECT r.rolname || ' still has rights on ' || c.relname
      FROM pg_class c CROSS JOIN pg_roles r
     WHERE r.rolname IN ('anon', 'authenticated') AND c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
       AND (has_any_column_privilege(r.rolname, c.oid, 'SELECT, INSERT, UPDATE') OR has_table_privilege(r.rolname, c.oid, 'DELETE, TRUNCATE'))
    UNION ALL SELECT 'a policy lets a web role or everyone into ' || tablename || ' (' || policyname || ')' FROM pg_policies
     WHERE schemaname = 'public' AND roles && ARRAY['anon', 'authenticated', 'public']::name[]
    UNION ALL SELECT r.rolname || ' can execute ' || p.oid::regprocedure
      FROM pg_proc p CROSS JOIN pg_roles r
     WHERE r.rolname IN ('anon', 'authenticated', 'ims_api') AND p.pronamespace = 'public'::regnamespace
       AND p.prorettype = 'trigger'::regtype AND p.proname LIKE 'ims\_%' AND has_function_privilege(r.rolname, p.oid, 'EXECUTE')
  ) AS found;
  IF problems IS NOT NULL THEN
    RAISE EXCEPTION 'IMS_LOCKDOWN_REFUSED: %', problems;
  END IF;
END $check$;

COMMIT;

-- NEXT (owner, by hand — never put the password in a file or in chat):
--   ALTER ROLE ims_api WITH LOGIN PASSWORD '<long random password>';
-- Then set the live API's DATABASE_URL to user "ims_api.<project-ref>" on the session pooler, with
-- ?sslmode=verify-full&sslrootcert=<Supabase CA file>. Keep the postgres / developer logins for migrations only.
-- Backups do NOT run as ims_api (row level security would hide rows): see docs/SECURITY_DEPLOYMENT.md, section 5.
-- Tables added later: add one line to the list in section 3 and run this file again.
-- `python -m app.cli create-admin / seed` work as ims_api; changing a user's role does not, by design.

-- Check (read-only): expect no rows from parts 1-3 of 2026-11-23_check_data_api_access.sql.
