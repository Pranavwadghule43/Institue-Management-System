-- IMS Module 01 – Enquiry management (client final change list, 14 Dec 2026: ENQ-01..07, ENQ-13 form fields, ENQ-06
-- edit/delete, ENQ-08 export). PostgreSQL 16+ (tested locally on 18.6).
--
-- WHAT: additive only.
--   * enquiries: title, gender, parent_mobile, education_qualification, next_follow_up_date, remark, idempotency_key,
--     soft delete (deleted_at, deleted_by, delete_reason). All nullable: existing enquiries keep their values unchanged.
--   * "Enquiry source" reuses the existing enquiries.reference column (historical free text stays as it is and is shown
--     as source "Other: <text>"); no column is renamed or dropped. guardian_name and email stay (already nullable) and
--     keep their historical values; the new form simply no longer asks for them.
--   * two CHECK constraints (title values; soft-delete shape), one UNIQUE (idempotency_key), two indexes.
--   * two permission codes: enquiries.edit (grantable to Staff, not granted to anyone by this script) and
--     enquiries.delete (Admin only).
-- DATA: no UPDATE/DELETE of existing rows. Enquiry codes and number_sequences are not touched.
-- GRANTS: ims_api already has SELECT/INSERT/UPDATE on enquiries at table level (2026-11-23_lock_down_data_api.sql), which
--   covers new columns; no grant change. No DELETE right is needed (deletion is a soft delete = UPDATE).
-- WHEN: after the release migrations of Gate 5A; may run before or after 2026-11-23_lock_down_data_api.sql.
-- Safe to run twice. Rollback: 2026-12-14_enquiry_module_01_ROLLBACK.sql (owner approval required, see that file).

SET client_min_messages = warning;
BEGIN;
SET LOCAL lock_timeout = '10s';

ALTER TABLE public.enquiries
  ADD COLUMN IF NOT EXISTS title                   varchar(10),
  ADD COLUMN IF NOT EXISTS gender                  varchar(40),
  ADD COLUMN IF NOT EXISTS parent_mobile           varchar(20),
  ADD COLUMN IF NOT EXISTS education_qualification varchar(200),
  ADD COLUMN IF NOT EXISTS next_follow_up_date     date,
  ADD COLUMN IF NOT EXISTS remark                  text,
  ADD COLUMN IF NOT EXISTS idempotency_key         varchar(120),
  ADD COLUMN IF NOT EXISTS deleted_at              timestamptz,
  ADD COLUMN IF NOT EXISTS deleted_by              bigint,
  ADD COLUMN IF NOT EXISTS delete_reason           text;

DO $c$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'enquiries_title_check' AND conrelid = 'public.enquiries'::regclass) THEN
    ALTER TABLE public.enquiries ADD CONSTRAINT enquiries_title_check CHECK (title IS NULL OR title IN ('Mr.', 'Mrs.', 'Miss'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'enquiries_soft_delete_check' AND conrelid = 'public.enquiries'::regclass) THEN
    ALTER TABLE public.enquiries ADD CONSTRAINT enquiries_soft_delete_check CHECK (
      (deleted_at IS NULL AND deleted_by IS NULL AND delete_reason IS NULL) OR
      (deleted_at IS NOT NULL AND deleted_by IS NOT NULL AND length(btrim(delete_reason)) >= 5));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'enquiries_deleted_by_fkey' AND conrelid = 'public.enquiries'::regclass) THEN
    ALTER TABLE public.enquiries ADD CONSTRAINT enquiries_deleted_by_fkey FOREIGN KEY (deleted_by) REFERENCES public.users (id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'enquiries_idempotency_key_key' AND conrelid = 'public.enquiries'::regclass) THEN
    ALTER TABLE public.enquiries ADD CONSTRAINT enquiries_idempotency_key_key UNIQUE (idempotency_key);
  END IF;
END $c$;

CREATE INDEX IF NOT EXISTS idx_enquiries_parent_mobile ON public.enquiries (parent_mobile);
CREATE INDEX IF NOT EXISTS idx_enquiries_course_created ON public.enquiries (course_id, created_at);

INSERT INTO public.permissions (code, description, admin_only) VALUES
  ('enquiries.edit', 'Edit enquiries', false),
  ('enquiries.delete', 'Delete enquiries', true)
ON CONFLICT (code) DO NOTHING;

-- Self-check: the release is unusable without these objects, so fail loudly instead of half-applying.
DO $v$
DECLARE missing text;
BEGIN
  SELECT string_agg(c, ', ') INTO missing FROM unnest(ARRAY['title','gender','parent_mobile','education_qualification',
    'next_follow_up_date','remark','idempotency_key','deleted_at','deleted_by','delete_reason']) c
  WHERE NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'enquiries' AND column_name = c);
  IF missing IS NOT NULL THEN RAISE EXCEPTION 'IMS_M01_INCOMPLETE: missing enquiries columns %', missing; END IF;
  IF (SELECT count(*) FROM public.permissions WHERE code IN ('enquiries.edit', 'enquiries.delete')) <> 2 THEN
    RAISE EXCEPTION 'IMS_M01_INCOMPLETE: permission codes missing';
  END IF;
END $v$;

COMMIT;
