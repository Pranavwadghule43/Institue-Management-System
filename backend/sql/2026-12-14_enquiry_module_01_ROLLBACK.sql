-- ROLLBACK of 2026-12-14_enquiry_module_01.sql. DESTRUCTIVE for data entered after the release: it drops the Module 01
-- columns (title, gender, parent WhatsApp number, education, follow-up date, remark, soft-delete markers).
--
-- Prefer a code-only rollback: the previous API (e5170dd) ignores the new columns, so leaving them in place is safe.
-- Run this file only with the project owner's written approval and after a verified backup. It refuses to run unless the
-- session carries that approval:   SET ims.enquiry_m01_rollback_approval = '<change reference>';
-- Soft-deleted enquiries would reappear in lists after this rollback; the script therefore stops while any exist.

SET client_min_messages = warning;
BEGIN;
DO $g$
BEGIN
  IF coalesce(current_setting('ims.enquiry_m01_rollback_approval', true), '') = '' THEN
    RAISE EXCEPTION 'IMS_M01_ROLLBACK_NOT_APPROVED: set ims.enquiry_m01_rollback_approval to the owner-approved change reference';
  END IF;
  IF EXISTS (SELECT 1 FROM public.enquiries WHERE deleted_at IS NOT NULL) THEN
    RAISE EXCEPTION 'IMS_M01_ROLLBACK_BLOCKED: soft-deleted enquiries exist; they would become visible again';
  END IF;
END $g$;

DROP INDEX IF EXISTS public.idx_enquiries_parent_mobile;
DROP INDEX IF EXISTS public.idx_enquiries_course_created;
ALTER TABLE public.enquiries
  DROP CONSTRAINT IF EXISTS enquiries_title_check,
  DROP CONSTRAINT IF EXISTS enquiries_soft_delete_check,
  DROP CONSTRAINT IF EXISTS enquiries_deleted_by_fkey,
  DROP CONSTRAINT IF EXISTS enquiries_idempotency_key_key,
  DROP COLUMN IF EXISTS title, DROP COLUMN IF EXISTS gender, DROP COLUMN IF EXISTS parent_mobile,
  DROP COLUMN IF EXISTS education_qualification, DROP COLUMN IF EXISTS next_follow_up_date, DROP COLUMN IF EXISTS remark,
  DROP COLUMN IF EXISTS idempotency_key, DROP COLUMN IF EXISTS deleted_at, DROP COLUMN IF EXISTS deleted_by,
  DROP COLUMN IF EXISTS delete_reason;
-- user_permissions rows referencing the codes go first (FK), then the codes.
DELETE FROM public.user_permissions WHERE permission_id IN (SELECT id FROM public.permissions WHERE code IN ('enquiries.edit', 'enquiries.delete'));
DELETE FROM public.permissions WHERE code IN ('enquiries.edit', 'enquiries.delete');
COMMIT;
