# Fresh IMS database on cPanel PostgreSQL 13

Run as the **owner** login (`knowit_ims_owner`), never as the runtime login, in this order:

| File | What |
|---|---|
| `05_database_access.sql` (`-v runtime_role=knowit_ims_api`) | Only owner + runtime can connect; no PUBLIC CREATE in `public`, no TEMP. Stops with `IMS_FRESH_INIT_BLOCKED` if the PG13 default cannot be removed (needs `public` owned by the owner role; provider: `ALTER SCHEMA public OWNER TO knowit_ims_owner;`) |
| `10_schema.sql` | 41 tables, constraints, indexes, 5 functions, 8 triggers, RLS: the live schema after Gate 5C (from the 27 Nov post-migration backup), PG13-compatible. Refuses a non-empty `public` |
| `20_security.sql` | Generated from `../2026-11-23_lock_down_data_api.sql` for `knowit_ims_api` (regenerate with `_local/tmp/pg-fresh-init/build_fresh_init.py <role>`). Rights per table, 112 policies, self-check |
| `30_master_data.sql` | Settings, account limits, course catalogue, expense categories, service catalogue; number sequences carried over (`-v number_sequences=reset` to restart at 0001) |
| then `python -m app.cli seed` and `create-admin` | as the runtime role, with `DB_RUNTIME_ROLE=knowit_ims_api`. From Module 08 on, run these two AFTER the release migrations of the next row: the Module 08 code reads `institute_settings.whatsapp_footer_en/_mr`, so `seed` stops before that migration (checked 22 Dec on PostgreSQL 18.6: 10/20/30, migrations 01-08, then `seed`) |
| then the release migrations, in this order, as the owner | `../2026-12-14_enquiry_module_01.sql`, `../2026-12-15_enquiry_module_02.sql`, `../2026-12-16_admission_module_03.sql`, `../2026-12-17_academics_module_04.sql`, `../2026-12-22_student_lifecycle_module_06.sql`, `../2026-12-23_finance_module_07.sql`, `../2026-12-24_communication_module_08.sql`. `10_schema.sql` is the schema before them. The Module 03 file gives `knowit_ims_api` its rights on `message_templates`. The Module 04 file gives it its rights on `seat_limits`. The Module 06 file allows two more student statuses and adds `students.batch_removed_at`; it needs no new rights. The Module 07 file adds `student_payments.corrects_payment_id`; no new rights either. The Module 08 file adds the template category, the WhatsApp footers and `fee_reminder_events.dedupe_key`, and gives `knowit_ims_api` its rights on the new `whatsapp_open_events` (read / add) and `user_notifications` (read / add / change). Checked by `tests/test_admission_module_03.py`, `tests/test_academics_module_04.py` and `tests/test_student_lifecycle_module_06.py` and `tests/test_communication_module_08.py` |
| `90_verify_READ_ONLY.sql` | facts + problems (must be 0 rows) |

Full procedure, evidence and rollback: `_local/deployment/pgfresh-release-e5170dd-plus/CPANEL-PG13-FRESH-INIT-RUNBOOK.md`.
