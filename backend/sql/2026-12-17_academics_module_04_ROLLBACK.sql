-- ROLLBACK of 2026-12-17_academics_module_04.sql. DESTRUCTIVE: it drops the seats entered per hour.
--
-- Prefer a code-only rollback: nothing that older code uses was removed, it ignores seat_limits and never creates a batch
-- after 9 PM. Batches that already end later stay usable for their students, but the older API refuses to edit them.
-- Run this file only with the project owner's written approval and after a verified backup. It refuses to run unless the
-- session carries that approval:   SET ims.academics_m04_rollback_approval = '<change reference>';
-- It also stops while batches ending after 9 PM exist, because the old rule can't hold for them.

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';
DO $g$
BEGIN
  IF coalesce(current_setting('ims.academics_m04_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_M04_ROLLBACK_NOT_APPROVED: set ims.academics_m04_rollback_approval to the owner-approved change reference';
  END IF;
  IF EXISTS (SELECT 1 FROM public.time_slots WHERE end_time > '21:00') THEN
    RAISE EXCEPTION 'IMS_M04_ROLLBACK_BLOCKED: batches that end after 9 PM exist; use a code-only rollback instead';
  END IF;
END $g$;

DROP TABLE IF EXISTS public.seat_limits;
ALTER TABLE public.time_slots DROP CONSTRAINT IF EXISTS time_slots_check;
ALTER TABLE public.time_slots ADD CONSTRAINT time_slots_check
  CHECK (start_time >= '08:00' AND end_time <= '21:00' AND end_time > start_time);
COMMIT;
