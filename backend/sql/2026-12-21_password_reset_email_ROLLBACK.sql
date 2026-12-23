-- ROLLBACK of 2026-12-21_password_reset_email.sql. DESTRUCTIVE: it drops the stored email addresses and the reset-link history.
--
-- Prefer a code-only rollback: the older API ignores users.email and password_reset_tokens. The older API brings the
-- recovery key back; accounts whose old key still exists can use it, the others are asked for a new key at sign-in.
-- Run this file only with the project owner's written approval and after a verified backup. It refuses to run unless the
-- session carries that approval:   SET ims.password_reset_email_rollback_approval = '<change reference>';

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';
DO $g$
BEGIN
  IF coalesce(current_setting('ims.password_reset_email_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_PWRESET_ROLLBACK_NOT_APPROVED: set ims.password_reset_email_rollback_approval to the owner-approved change reference';
  END IF;
END $g$;

DROP TABLE IF EXISTS public.password_reset_tokens;
DROP INDEX IF EXISTS public.users_email_lower_key;
ALTER TABLE public.users DROP COLUMN IF EXISTS email;
COMMIT;
