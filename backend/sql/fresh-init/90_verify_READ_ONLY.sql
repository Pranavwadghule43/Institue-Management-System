-- IMS fresh database: read-only verification. Run as the OWNER after 05-30. Any line in the "problems" result = STOP.
-- Usage: psql ... -v runtime_role=knowit_ims_api -f 90_verify_READ_ONLY.sql   (default knowit_ims_api)
\set ON_ERROR_STOP on
\if :{?runtime_role}
\else
  \set runtime_role knowit_ims_api
\endif
SET default_transaction_read_only = on;
SELECT set_config('ims.rt', :'runtime_role', false);
\echo == facts
SELECT 'server' AS item, current_setting('server_version') AS value
UNION ALL SELECT 'database / owner', current_database() || ' / ' || (SELECT datdba::regrole::text FROM pg_database WHERE datname = current_database())
UNION ALL SELECT 'tables in public', count(*)::text FROM pg_tables WHERE schemaname = 'public'
UNION ALL SELECT 'tables with RLS', count(*)::text FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' AND relrowsecurity
UNION ALL SELECT 'policies for runtime role', count(*)::text FROM pg_policies WHERE schemaname = 'public' AND current_setting('ims.rt') = ANY (roles::text[])
UNION ALL SELECT 'IMS triggers (enabled)', count(*)::text FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE 'ims\_%' AND tgenabled = 'O'
UNION ALL SELECT 'users / admins', (SELECT count(*) FROM public.users)::text || ' / ' || (SELECT count(*) FROM public.users WHERE role = 'ADMIN')::text
UNION ALL SELECT 'permissions', count(*)::text FROM public.permissions
UNION ALL SELECT 'account_limits', (SELECT max_admin || ' admin / ' || max_staff || ' staff' FROM public.account_limits WHERE id = 1)
UNION ALL SELECT 'number_sequences rows', count(*)::text FROM public.number_sequences
UNION ALL SELECT 'transactional rows', ((SELECT count(*) FROM public.enquiries) + (SELECT count(*) FROM public.students) +
   (SELECT count(*) FROM public.student_payments) + (SELECT count(*) FROM public.service_bills) + (SELECT count(*) FROM public.user_sessions))::text;
\echo == problems (expect 0 rows)
SELECT p AS problem FROM (
  SELECT 'expected 41 tables, found ' || count(*) AS p FROM pg_tables WHERE schemaname = 'public' HAVING count(*) <> 41
  UNION ALL SELECT 'RLS off on ' || relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' AND NOT relrowsecurity
  UNION ALL SELECT 'expected 8 IMS triggers, found ' || count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgname LIKE 'ims\_%' AND tgenabled = 'O' HAVING count(*) <> 8
  UNION ALL SELECT 'expected 112 runtime policies, found ' || count(*) FROM pg_policies WHERE schemaname = 'public' AND current_setting('ims.rt') = ANY (roles::text[]) HAVING count(*) <> 112
  UNION ALL SELECT 'a policy for another role: ' || tablename || '.' || policyname FROM pg_policies WHERE schemaname = 'public' AND NOT (current_setting('ims.rt') = ANY (roles::text[]))
  UNION ALL SELECT 'PUBLIC can CREATE in schema public' FROM pg_namespace n, aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a WHERE n.nspname = 'public' AND a.grantee = 0 AND a.privilege_type = 'CREATE'
  UNION ALL SELECT 'PUBLIC can ' || a.privilege_type || ' on this database' FROM pg_database d, aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a WHERE d.datname = current_database() AND a.grantee = 0
  UNION ALL SELECT 'runtime role missing or privileged' WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_setting('ims.rt') AND rolcanlogin AND NOT (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication))
  UNION ALL SELECT 'runtime role is member of ' || m.roleid::regrole FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = current_setting('ims.rt')
  UNION ALL SELECT 'runtime role owns ' || c.relname FROM pg_class c JOIN pg_roles r ON r.oid = c.relowner WHERE r.rolname = current_setting('ims.rt')
  UNION ALL SELECT 'runtime role can CREATE in public' WHERE has_schema_privilege(current_setting('ims.rt'), 'public', 'CREATE')
  UNION ALL SELECT 'runtime role can TEMP' WHERE has_database_privilege(current_setting('ims.rt'), current_database(), 'TEMP')
  UNION ALL SELECT 'runtime role can CONNECT: no' WHERE NOT has_database_privilege(current_setting('ims.rt'), current_database(), 'CONNECT')
  UNION ALL SELECT 'runtime role can change or delete audit_logs' WHERE has_table_privilege(current_setting('ims.rt'), 'public.audit_logs', 'UPDATE, DELETE, TRUNCATE')
  UNION ALL SELECT 'runtime role can change users.role' WHERE has_column_privilege(current_setting('ims.rt'), 'public.users', 'role', 'UPDATE')
  UNION ALL SELECT 'runtime role can execute ' || p.oid::regprocedure FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND has_function_privilege(current_setting('ims.rt'), p.oid, 'EXECUTE')
  UNION ALL SELECT 'account_limits row missing' WHERE NOT EXISTS (SELECT 1 FROM public.account_limits WHERE id = 1)
  UNION ALL SELECT 'institute_settings row missing' WHERE NOT EXISTS (SELECT 1 FROM public.institute_settings WHERE id = 1)
  UNION ALL SELECT 'Aadhaar column present: ' || table_name || '.' || column_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name ILIKE '%aadhaar%'
) x;
