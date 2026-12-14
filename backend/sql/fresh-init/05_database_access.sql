-- IMS fresh database: database-level access (cPanel PostgreSQL 13). Run FIRST, as the database OWNER role, connected
-- to the new IMS database. Usage:  psql ... -v runtime_role=knowit_ims_api -f 05_database_access.sql
--
-- PostgreSQL 13 gives PUBLIC two rights that IMS does not allow:
--   * CREATE on schema public (removed only in PG15). Any login could create objects there (CVE-2018-1058 pattern) and
--     20_security.sql refuses to finish while the runtime role has it.
--   * CONNECT/TEMP on every new database. Only the IMS roles should be able to connect.
-- In PG13 schema public belongs to the server's bootstrap superuser, not to the database owner, so the owner's REVOKE
-- below has NO effect unless the hosting provider has already made the owner the owner of schema public (or revoked
-- the right itself). This file therefore checks the result and stops with IMS_FRESH_INIT_BLOCKED instead of continuing
-- silently. Fix: hosting provider runs, as superuser, connected to this database (this is the PostgreSQL 15+ default):
--     ALTER SCHEMA public OWNER TO <owner role>;
-- (A bare REVOKE CREATE ... FROM PUBLIC by the provider is NOT enough: tested on 13.23, the owner then cannot create the
-- IMS tables either, because in PG13 it only had CREATE through PUBLIC.)
\set ON_ERROR_STOP on
SET client_min_messages = warning;
SELECT set_config('ims.runtime_role', :'runtime_role', false);
DO $db$
DECLARE rt text := current_setting('ims.runtime_role'); problems text;
BEGIN
  IF rt !~ '^[a-z_][a-z0-9_]{0,62}$' OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = rt) THEN
    RAISE EXCEPTION 'IMS_FRESH_INIT_REFUSED: runtime role % does not exist (create it in cPanel first)', rt;
  END IF;
  IF rt = current_user THEN
    RAISE EXCEPTION 'IMS_FRESH_INIT_REFUSED: run this as the owner role, not as the runtime role';
  END IF;
  IF NOT pg_has_role(current_user, (SELECT datdba FROM pg_database WHERE datname = current_database()), 'MEMBER') THEN
    RAISE EXCEPTION 'IMS_FRESH_INIT_REFUSED: % does not own database %', current_user, current_database();
  END IF;
  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), rt);
  IF pg_has_role(current_user, (SELECT nspowner FROM pg_namespace WHERE nspname = 'public'), 'MEMBER') THEN
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;
  END IF;
  SELECT string_agg(p, '; ') INTO problems FROM (
    SELECT 'PUBLIC (every login) can still CREATE in schema public (owner: ' || nspowner::regrole || ')' AS p
      FROM pg_namespace n WHERE n.nspname = 'public' AND EXISTS (
        SELECT 1 FROM aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a
         WHERE a.grantee = 0 AND a.privilege_type = 'CREATE')
    UNION ALL SELECT 'runtime role ' || rt || ' can CREATE in schema public' WHERE has_schema_privilege(rt, 'public', 'CREATE')
    UNION ALL SELECT 'runtime role ' || rt || ' is a member of ' || m.roleid::regrole FROM pg_auth_members m WHERE m.member = rt::regrole
    UNION ALL SELECT 'runtime role ' || rt || ' has a privileged attribute' FROM pg_roles
     WHERE rolname = rt AND (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication)
    UNION ALL SELECT 'runtime role ' || rt || ' can create TEMP tables' WHERE has_database_privilege(rt, current_database(), 'TEMP')
  ) f;
  IF problems IS NOT NULL THEN
    RAISE EXCEPTION 'IMS_FRESH_INIT_BLOCKED: %', problems
      USING HINT = 'Hosting provider (superuser), in this database: ALTER SCHEMA public OWNER TO <IMS owner role>; then run this file again. Do not continue.';
  END IF;
END $db$;
SELECT 'database access OK: only the owner and ' || current_setting('ims.runtime_role') || ' can connect; nobody else can create in public' AS result;
