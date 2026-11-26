# Aadhaar removal (DPDP data minimisation): runbook

Code removal: 25 Nov 2026 (`dhruvank-dpdp-aadhaar-removal`). Final removal: 26 Nov 2026 (Dhruvank, commit `06f43d6`).
Combined at Gate 3 (branch `fix/gate3-database-verification`) with the Gate 2 safeguards (commit `0d54ecc`). Owner of the
code: Dhruvank (QA/security). Supabase changes are applied by the project owner through the deployment runbook.
Tested on synthetic data only. No real Aadhaar number appears in this file, the tests, the scripts or their output.

## 1. Decision

**Client decision:** Updaate Computers has already approved the removal of Aadhaar collection and storage from IMS, as
confirmed by the project owner. No additional client authorization is required for this approved scope.

IMS does not collect, store or retain anyone's personal Aadhaar information.

- IMS has no business need for Aadhaar. Admission, enquiries, fees and service jobs work with name, guardian name,
  date of birth, mobile and address.
- No other identity document replaces it, and nothing new becomes mandatory.
- "Udyog Aadhaar" is an MSME business registration, not a person's Aadhaar, and stays allowed as a document type.
- The shop's own services stay: "Aadhaar Update" (service list) and "Aadhar Card Print" (billing rate card) are service
  names and prices, never a customer's Aadhaar.

Live Supabase status, read-only inventory of 26 Nov 2026 (Gate 3): the six columns exist and hold zero non-null values
(students 0 of 1 rows, enquiries 0 of 1); zero Aadhaar documents, zero files, zero Supabase Storage buckets; no Aadhaar
trigger, index, view or policy.

## 2. What changed in the code

| Area | Change |
|---|---|
| API input | Every request model refuses any field named like Aadhaar (`aadhaar`, `aadhar`, `adhaar`, `adhar`, `uidai`, any case or suffix): `422 aadhaar_not_collected`. The value is never stored, echoed back or logged. |
| API output | No Aadhaar field in any response. The two reveal endpoints are removed (404). |
| Search | Name, guardian, Student ID and mobile only. |
| Documents | Uploads typed or named as Aadhaar or UIDAI are refused with `AADHAAR_NOT_COLLECTED` before the file is read or saved; the file name is not logged. "Udyog Aadhaar" is allowed. Old Aadhaar-named documents stay "sensitive" (restricted) until the cleanup removes them. |
| Models | No Aadhaar columns. `tests/test_aadhaar_final.py` fails if one is ever added back. |
| Crypto | Aadhaar hashing, last-4 masking and Aadhaar decryption are removed. Documents are still encrypted with `DATA_ENC_KEY` (the old name `AADHAAR_ENC_KEY` is still read). `AADHAAR_HASH_KEY` is unused. |
| Frontend, exports, PDFs | No Aadhaar field, line or button; Excel exports, receipts and bills contain no Aadhaar field. |

## 3. Database and storage: order of work

| Step | What | Kind | Who |
|---|---|---|---|
| 1 | `sql/2026-11-25_aadhaar_inventory_READ_ONLY.sql`: save the result (the "before") | Read only | Project owner |
| 2 | Stop or upgrade every backend that still reads the Aadhaar columns (`integration/mysql84-dhruvank` @ 7ec0c92 and older). Deploy the reviewed release first. | Deployment | Project owner |
| 3 | Encrypted backup: `scripts/backup_db.py --env-file <env> backup`, then `verify <file>` | Backup | Project owner |
| 4 | Internal change record: change reference, the step 1 output, the verified step 3 backup, who runs steps 5 and 7 and when. Client approval is already given (section 1); this step asks for none. | Change control | Project owner |
| 5 | In ONE session: `SET ims.aadhaar_deletion_approval = '<change reference>';` then `sql/2026-11-26_aadhaar_final_removal.sql` (`psql -v ON_ERROR_STOP=1`, or the whole script in the Supabase SQL editor) | **Destructive schema change** (drops six empty columns) | Project owner, after step 4 |
| 6 | Inventory again: "columns removed - none stored", 0 Aadhaar documents, only the `ims_refuse_aadhaar_*` safeguards | Read only | Project owner |
| 7 | On the machine that holds `FILE_STORAGE_ROOT` for the live API: `scripts/aadhaar_documents.py --env-file <env> inventory`, `delete` (dry run), then `delete --confirm --change-ref <ref>` (add `--orphans` only after reviewing the dry-run count) | Destructive (files) | Project owner, after step 5 |
| 8 | Backups taken before step 5 still hold the old (empty) columns: let them age out under the reviewed retention (`backup_db.py prune --min-age-days 30`, review, then `--approve <code>`). Never automatic. | Retention | Project owner |
| — | Optional, not part of the standard sequence: `sql/2026-11-26_aadhaar_schema_guard_OPTIONAL.sql` (database-wide event trigger; see its header) | Optional | Only with the project owner's agreement |

**What the migration does** (one transaction: everything or nothing).
- **Execution gate (Gate 2, kept).** Refuses to run, changing nothing, unless the same session set
  `ims.aadhaar_deletion_approval` to the internal change reference (at least 8 characters). The reference goes into the
  audit entry. It is internal change control, not a request for client approval.
- **Preflight (06f43d6, extended at Gate 3).** With students and enquiries locked against writes, it stops with "Stopped,
  nothing changed" if any of the six columns still holds a value, if a view, policy, or an index or constraint that also
  covers another column depends on them, or if another trigger on those tables runs a function that mentions Aadhaar.
  Values are never printed and never cleared by this file.
- **Removal.** Drops the 25 Nov guard trigger if present, then the six columns (RESTRICT, never CASCADE). Indexes and
  constraints that exist only for them go with them.
- **Safeguards.** A document trigger (Aadhaar or UIDAI type or file name refused; Udyog allowed) and a file-rename trigger
  (a job document's file can't be renamed to Aadhaar). Their functions are not executable by PUBLIC.
- **Audit.** One entry: column names and the change reference only.
- **Repeat runs.** Safe; the second run drops nothing and adds no audit entry.

**What it does not touch.** Every other table, row, column, index, constraint, RLS policy and grant (tested on
PostgreSQL 17, see section 7).

The 25 Nov files `2026-11-25_aadhaar_block_new_values.sql` and `2026-11-25_aadhaar_DELETE_requires_approval.sql` are
replaced by this file: their safeguards (change-reference gate, trigger-before-column order, stale-trigger repair,
document and rename guards, audit entry) are all in it. The old "clear values" path is gone: values must already be zero.

## 4. Storage, temporary files, exports and backups

- **Document storage** (`FILE_STORAGE_ROOT`): `scripts/aadhaar_documents.py` finds Aadhaar documents by metadata,
  including ones already deleted in the app.
  - `delete --confirm --change-ref <ref>` overwrites and removes their files, scrubs the old file name, type and checksum
    from the metadata and keeps the rows marked deleted, so job history stays consistent. One audit entry with counts and
    the change reference.
  - With `--orphans` it also removes orphan files, but only files that look exactly like an app upload
    (`jobs/<job id>/<32 hex>.<pdf|png|jpg|jpeg>`), are older than 24 hours and have no `files` row. Anything else is
    counted and left alone.
  - It never follows a symbolic link or junction, never touches anything outside `FILE_STORAGE_ROOT`, and refuses a
    storage root that is missing, redirected or a drive root. A document whose file sits behind a link is skipped and
    reported for a manual check.
- **Temporary uploads:** uploads are read in memory; a refused Aadhaar upload is rejected before anything is stored.
- **Exports and PDFs:** built in memory, never stored on the server. Copies downloaded earlier are outside IMS; staff
  delete any that show Aadhaar.
- **App backups** (`backup_db.py`): encrypted, never deleted automatically. Recommended retention 30 days through the
  reviewed `prune` (it lists; only `--approve <code>` of exactly that list deletes). Backups from before 25 Nov could
  still hold Aadhaar values; they go once reviewed and pruned.
- **Supabase's own backups / point-in-time recovery:** expire with the plan's retention; they cannot be edited.

## 5. Outside IMS (staff)

- Paper photocopies of Aadhaar cards in admission files: return or shred them.
- Staff must not type Aadhaar numbers into job notes, and must return original documents.

## 6. Leftover mentions of "Aadhaar" in the code (classified)

| Where | Why it stays |
|---|---|
| `common.py` `AADHAAR_FIELD`, `In._no_aadhaar`; `jobs.py` `mentions_aadhaar`, `refuse_aadhaar_document`, `_SENSITIVE` | The refusal itself, and restriction of any old document until cleanup |
| `config.py` alias `aadhaar_enc_key` | Old name of the document key |
| `common.py` `_CATEGORY_RULES`, `admin.py` filter, `Admin.tsx` tone | Historical audit entries still show under Security (the audit log is append-only) |
| `PrintDocs.tsx` "Aadhar Card Print", "Udyog Adhar" | Rate-card text of services the shop sells, not data |
| `sql/2026-11-26_*`, `sql/2026-11-25_*inventory*`, `scripts/aadhaar_documents.py`, tests | Removal tooling and its tests |

## 7. Tests

- **Reported by Dhruvank for 06f43d6 (26 Nov 2026, not re-run here):** backend 156 passed, 1 skipped, 5 xfailed;
  migration rehearsal on a Supabase-like copy; 19/19 migration tests; API 31/31; browser 15/15 and 29 screens.
- **Gate 3, combined branch, PostgreSQL 17.12 disposable servers:** see `_local/reviews` Gate 3 report and
  `_local/logs/gate3-pg17-*.txt`: refusal without change reference, refusal on remaining values and on unrelated
  dependents, exact six-column drop with everything else identical, repeat runs, stale 25 Nov trigger repaired,
  document and rename guards, inventory read-only, full chain with `lock_down_data_api.sql` in both orders, `ims_api`
  unable to run it, optional event trigger scope, document cleanup safety (links, junctions, recent uploads, change
  reference).

## 8. Rollback

No data is lost: the columns are verified empty before they are dropped. If an old build must run again, restore the
step 3 backup into a spare database, or re-add the six empty columns by hand (drop the optional event trigger first, if
it was installed).
