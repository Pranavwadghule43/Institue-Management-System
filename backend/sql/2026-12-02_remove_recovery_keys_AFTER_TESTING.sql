-- IMS: remove the old recovery keys (2 Dec 2026). PostgreSQL 13+ (tested on 18.6).
--
-- Run ONLY after email recovery has passed testing on this database:
--   1. 2026-12-02_email_password_recovery.sql has been run and the new backend is live;
--   2. the Admin's recovery email is set; and
--   3. a reset email has really arrived: either "Send test email" on the Recovery email screen
--      (audit RECOVERY_EMAIL_TESTED) or a completed reset with an emailed link (audit PASSWORD_RESET_BY_EMAIL).
-- The script checks 2 and 3 itself and stops without changing anything if either is missing.
--
-- What it does, in one transaction:
--   * disables every recovery key that was ever issued (clears users.recovery_key_hash), then
--   * drops the column (RESTRICT: stops if anything else depends on it), and
--   * writes one audit entry with the number of keys disabled (no key data).
-- Safe to run twice: the second run finds no column and changes nothing.
--
--   psql "<DATABASE_URL>" -v ON_ERROR_STOP=1 -f sql/2026-12-02_remove_recovery_keys_AFTER_TESTING.sql

BEGIN;
SET LOCAL lock_timeout = '5s';

DO $$
DECLARE
  has_column boolean := EXISTS (SELECT 1 FROM information_schema.columns
                                WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'recovery_key_hash');
  has_email_column boolean := EXISTS (SELECT 1 FROM information_schema.columns
                                      WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'email');
  keys bigint := 0;
BEGIN
  IF NOT has_column THEN
    RAISE NOTICE 'Recovery keys are already removed. Nothing to do.';
    RETURN;
  END IF;
  IF NOT has_email_column THEN
    RAISE EXCEPTION 'Stopped, nothing changed: run 2026-12-02_email_password_recovery.sql first.';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.users WHERE role = 'ADMIN' AND is_active AND deleted_at IS NULL AND email IS NOT NULL) THEN
    RAISE EXCEPTION 'Stopped, nothing changed: the Admin has no recovery email yet. Set it (Account menu -> Recovery email) and test it first.';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM public.audit_logs WHERE action IN ('RECOVERY_EMAIL_TESTED', 'PASSWORD_RESET_BY_EMAIL')) THEN
    RAISE EXCEPTION 'Stopped, nothing changed: no reset email has been confirmed on this database yet. Use "Send test email" on the Recovery email screen (or complete one Forgot Password reset), then run this again.';
  END IF;

  EXECUTE 'SELECT count(*) FROM public.users WHERE recovery_key_hash IS NOT NULL' INTO keys;
  EXECUTE 'UPDATE public.users SET recovery_key_hash = NULL WHERE recovery_key_hash IS NOT NULL';   -- every key stops working
  ALTER TABLE public.users DROP COLUMN recovery_key_hash;                                          -- RESTRICT

  INSERT INTO public.audit_logs (actor_id, category, action, entity_type, entity_id, summary, after_data)
  VALUES (NULL, 'Security', 'RECOVERY_KEYS_REMOVED', 'Auth', 'users',
          format('Recovery keys removed: %s key(s) disabled and the recovery_key_hash column dropped; email recovery in use', keys),
          jsonb_build_object('keys_disabled', keys));
  RAISE NOTICE 'Done: % recovery key(s) disabled, column dropped.', keys;
END $$;

COMMIT;

SELECT count(*) AS recovery_key_columns_left   -- expect 0
  FROM information_schema.columns
 WHERE table_schema = 'public' AND table_name = 'users' AND column_name = 'recovery_key_hash';
