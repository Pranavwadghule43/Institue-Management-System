-- 25 Nov 2026 Gate 2 — shared request limits for the public sign-in endpoints (backend/app/throttle.py).
-- Apply as the IMS schema owner, after review, BEFORE starting the backend that contains app/throttle.py and BEFORE
-- 2026-11-23_lock_down_data_api.sql. Non-destructive: one new table, no existing table or row is touched. Safe to run twice.
-- Holds digests and counters only: no address, username or key in readable form.
SET client_min_messages = warning;
BEGIN;

CREATE TABLE IF NOT EXISTS public.security_rate_limits (
    bucket       varchar(40)  NOT NULL,
    key_hash     varchar(64)  NOT NULL,
    window_start timestamptz  NOT NULL,
    hits         integer      NOT NULL CONSTRAINT security_rate_limits_hits_check CHECK (hits > 0),
    PRIMARY KEY (bucket, key_hash)
);
CREATE INDEX IF NOT EXISTS idx_security_rate_limits_window ON public.security_rate_limits (window_start);

-- Not reachable through the Data API: no policy and no grant for the web roles.
ALTER TABLE public.security_rate_limits ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.security_rate_limits FROM PUBLIC;
DO $permissions$
DECLARE role_name text;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON public.security_rate_limits FROM %I', role_name);
        END IF;
    END LOOP;
END;
$permissions$;

COMMIT;

-- Check (read-only): expect one row with rls = true.
SELECT c.relname AS table_name, c.relrowsecurity AS rls FROM pg_class c WHERE c.oid = 'public.security_rate_limits'::regclass;
