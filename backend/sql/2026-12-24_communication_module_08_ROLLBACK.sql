-- ROLLBACK of 2026-12-24_communication_module_08.sql. DESTRUCTIVE: it drops the "WhatsApp opened" log, the bell's read state,
-- the template categories and the WhatsApp footers.
--
-- Prefer a code-only rollback: the older API ignores every Module 08 column and table (new templates of other categories would
-- then show up as enquiry templates; switch them off first). Run this file only with the project owner's written approval and
-- after a verified backup. It refuses to run unless the session carries that approval:
--   SET ims.communication_m08_rollback_approval = '<change reference>';
-- Fee reminder history is kept: only the dedupe_key column (and its unique rule) is dropped from fee_reminder_events.

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';
DO $g$
BEGIN
  IF coalesce(current_setting('ims.communication_m08_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_M08_ROLLBACK_NOT_APPROVED: set ims.communication_m08_rollback_approval to the owner-approved change reference';
  END IF;
END $g$;

DROP TABLE IF EXISTS public.user_notifications;
DROP TABLE IF EXISTS public.whatsapp_open_events;
ALTER TABLE public.fee_reminder_events DROP CONSTRAINT IF EXISTS fee_reminder_events_dedupe_key_key;
ALTER TABLE public.fee_reminder_events DROP COLUMN IF EXISTS dedupe_key;
ALTER TABLE public.institute_settings DROP COLUMN IF EXISTS whatsapp_footer_en, DROP COLUMN IF EXISTS whatsapp_footer_mr;
ALTER TABLE public.message_templates DROP CONSTRAINT IF EXISTS message_templates_category_check;
ALTER TABLE public.message_templates DROP COLUMN IF EXISTS category;
COMMIT;
