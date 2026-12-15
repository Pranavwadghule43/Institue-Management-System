-- ROLLBACK of 2026-12-15_enquiry_module_02.sql. DESTRUCTIVE for data entered after the release: it drops the follow-up
-- details in the history (contact time, mode, outcome, reason, next date) and every WhatsApp message template.
--
-- Prefer a code-only rollback: the Module 01 API ignores the new columns and table. One exception: it does not know the
-- status 'Not Interested', so reopen those enquiries first (the script below also stops while any exist).
-- Run this file only with the project owner's written approval and after a verified backup. It refuses to run unless the
-- session carries that approval:   SET ims.enquiry_m02_rollback_approval = '<change reference>';
-- Template pictures stay as encrypted files on disk and as rows in "files" (no file is removed here).

SET client_min_messages = warning;
BEGIN;
DO $g$
BEGIN
  IF coalesce(current_setting('ims.enquiry_m02_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_M02_ROLLBACK_NOT_APPROVED: set ims.enquiry_m02_rollback_approval to the owner-approved change reference';
  END IF;
  IF EXISTS (SELECT 1 FROM public.enquiries WHERE status = 'Not Interested') THEN
    RAISE EXCEPTION 'IMS_M02_ROLLBACK_BLOCKED: enquiries with status Not Interested exist; the previous release cannot show them';
  END IF;
END $g$;

DROP TABLE IF EXISTS public.message_templates;
DROP INDEX IF EXISTS public.idx_enquiries_follow_up;
DROP INDEX IF EXISTS public.idx_enquiry_activities_enquiry;
ALTER TABLE public.enquiry_activities
  DROP CONSTRAINT IF EXISTS enquiry_activities_kind_check,
  DROP COLUMN IF EXISTS activity_kind, DROP COLUMN IF EXISTS contacted_at, DROP COLUMN IF EXISTS contact_mode,
  DROP COLUMN IF EXISTS outcome, DROP COLUMN IF EXISTS lost_reason, DROP COLUMN IF EXISTS next_follow_up_date;
ALTER TABLE public.enquiries
  DROP CONSTRAINT IF EXISTS enquiries_lost_reason_check,
  DROP CONSTRAINT IF EXISTS enquiries_status_check,
  DROP COLUMN IF EXISTS lost_reason;
ALTER TABLE public.enquiries ADD CONSTRAINT enquiries_status_check CHECK (status IN ('New', 'Pending', 'Follow-Up', 'Converted'));
DELETE FROM public.user_permissions WHERE permission_id IN (SELECT id FROM public.permissions WHERE code = 'templates.manage');
DELETE FROM public.permissions WHERE code = 'templates.manage';
COMMIT;
