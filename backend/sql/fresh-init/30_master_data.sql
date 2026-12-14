-- IMS fresh database: essential master data (values recovered from the verified post-migration backup 27 Nov 2026).
-- WHO: the database OWNER role, after 20_security.sql. Then run `python -m app.cli seed` (permission catalog, idempotent)
-- and `python -m app.cli create-admin` (password prompted) as documented in README.md.
-- NOT carried over (by design): all transactional rows (none existed after C5c), audit_logs (52), login_attempts (24),
-- user_sessions (13), the Admin password hash, the soft-deleted course "123/DCA" (id 1) and its 2 sub-types.
-- Number sequences: OPTION CARRY (default) keeps the live counters, so no document number can ever repeat one that was
-- issued on Supabase. OPTION RESET = run with -v number_sequences=reset (all counters start at 0001; only acceptable when
-- no receipt / bill / enquiry / student number from Supabase was ever given to a real person).
\set ON_ERROR_STOP on
\if :{?number_sequences}
\else
  \set number_sequences carry
\endif
SET client_min_messages = warning;
BEGIN;
DO $e$ BEGIN
  IF EXISTS (SELECT 1 FROM public.account_limits) OR EXISTS (SELECT 1 FROM public.users) OR EXISTS (SELECT 1 FROM public.courses) THEN
    RAISE EXCEPTION 'IMS_FRESH_INIT_REFUSED: master data already present';
  END IF;
END $e$;

-- 1 Admin, 4 staff: the account-cap trigger needs this row (without it the cap would not apply).
INSERT INTO public.account_limits (id, max_admin, max_staff, updated_at) VALUES (1, 1, 4, now());

INSERT INTO public.institute_settings (id, name, tagline, address, phone, email, fee_receipt_prefix, service_bill_prefix,
  receipt_heading, receipt_footer, service_bill_footer, service_bill_account_note, timezone, updated_at) VALUES
 (1, 'Updaate Computers', 'Computer Education & Digital Services', 'Near Mhasoba Mandir, Mhasoba Chowk, Dattawadi Pune - 30',
  '7888280807 / 8690328080', '', 'RCP', 'SB', 'Fee Receipt',
  'Fees once paid are non-refundable and non-transferable. Please keep this receipt for your records.',
  'Government fees, if any, are charged at actuals. GST not applicable on these services.',
  'Login ID: provided separately. Password: use the secure setup or reset process; it is never printed.',
  'Asia/Kolkata', now());

INSERT INTO public.expense_categories (name, is_active) VALUES
 ('Rent', true), ('Salary', true), ('Electricity', true), ('Internet & Phone', true), ('Stationery', true),
 ('Printer & Toner', true), ('Maintenance', true), ('Marketing', true), ('Refreshments', true), ('Miscellaneous', true), ('Other', true);

-- Active course catalogue (ids kept so time-slot links stay identical).
INSERT INTO public.courses (id, code, name, duration, fee, description, is_active, created_at, updated_at)
 OVERRIDING SYSTEM VALUE VALUES (2, 'CO1', 'DCA', '3', 5000.00, '', true, now(), now());
INSERT INTO public.course_subtypes (id, course_id, name, is_active, created_at, fee) OVERRIDING SYSTEM VALUE VALUES
 (3, 2, 'Tally', true, now(), 5000.00), (4, 2, 'Advance Excel', true, now(), 5000.00);
INSERT INTO public.time_slots (id, course_id, name, start_time, end_time, days_of_week, faculty_name, capacity, is_active,
  created_at, course_subtype_id) OVERRIDING SYSTEM VALUE VALUES
 (1, 2, '1', '08:00', '09:00', 'Mon – Sat', 'Dinesh', 30, true, now(), 4),
 (2, 2, '2', '08:00', '09:00', 'Mon – Sat', 'Dinesh', 30, true, now(), 3);

INSERT INTO public.service_categories (id, name, is_active, created_at) OVERRIDING SYSTEM VALUE VALUES (1, 'Online form Filling', true, now());
INSERT INTO public.services (id, service_code, category_id, name, customer_price, is_active, created_at, updated_at)
 OVERRIDING SYSTEM VALUE VALUES (1, NULL, 1, 'Pan', 100.00, true, now(), now());

SELECT setval(pg_get_serial_sequence('public.courses', 'id'), 2);
SELECT setval(pg_get_serial_sequence('public.course_subtypes', 'id'), 4);
SELECT setval(pg_get_serial_sequence('public.time_slots', 'id'), 2);
SELECT setval(pg_get_serial_sequence('public.service_categories', 'id'), 1);
SELECT setval(pg_get_serial_sequence('public.services', 'id'), 1);
COMMIT;

SELECT (:'number_sequences' = 'carry') AS carry \gset
\if :carry
INSERT INTO public.number_sequences (entity_type, period_key, next_value, prefix, width) VALUES
 ('ENQUIRY', '2026', 2, 'EQ', 4), ('STUDENT', '2026', 2, 'UC', 4), ('RECEIPT', '2026', 2, 'RCP', 5),
 ('CUSTOMER', 'GLOBAL', 2, 'CU', 4), ('JOB', 'GLOBAL', 3, 'SJ', 4), ('BILL', '2026', 3, 'SB', 4);
\echo number_sequences: CARRIED OVER from live (next EQ-2026-0002, UC-2026-0002, RCP-00002, CU-0002, SJ-0003, SB-2026-0003)
\else
\echo number_sequences: RESET (no rows; every series starts at 0001)
\endif
