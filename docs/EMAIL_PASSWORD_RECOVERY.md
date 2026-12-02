# Email-based password recovery (2 Dec 2026)

Branch `feature/email-password-recovery` (on `dhruvank-dpdp-aadhaar-removal` @ 06f43d6). Owner: Dhruvank.
Tested with Python 3.14.6 and PostgreSQL 18.6, using synthetic accounts only. Production VPS and live database not touched.

## 1. What changed

| Before | Now |
|---|---|
| Every account had a one-time recovery key, shown at sign-in | **Removed.** No key is generated, shown or accepted. `/auth/recovery-key` and `/auth/recover` are gone (404). |
| Forgot password: username + recovery key | **Admin:** registered email → reset link (Gmail SMTP) → new password → every session signed out |
| Admin reset Staff with one click | **Staff:** Administration → Staff → Reset password. The Admin confirms with their own password, then generates or types a temporary password. The staff member must change it at the next sign-in. Their sessions end, and the reset is audited without the password. |

## 2. How the Admin reset works

1. On the sign-in page the Admin clicks **Forgot password?** and enters an email address.
2. IMS answers the same way for any address: *"If that email is registered to the IMS Admin, a password reset link has
   been sent to it…"*. Nobody can use this page to find out which addresses are registered.
3. If the address is the active Admin's registered email (`users.email`, case-insensitive), IMS sends the link to that
   **stored** address through Gmail SMTP, after the response has gone back. The link looks like
   `<APP_PUBLIC_URL>/#/reset-password?token=…`. Because the token comes after `#`, browsers never send it to any server or
   log, and the page removes it from the address bar as soon as it loads.
4. The link works **once**, for **15 minutes** (`PASSWORD_RESET_MINUTES`). A newer request, a completed reset or a change
   of email cancels any older link.
5. The new password must follow the usual rules. Once it is saved:
   - every session is signed out;
   - waits and address blocks for that account are cleared;
   - the audit log records `PASSWORD_RESET_BY_EMAIL`;
   - a "password changed" notice is emailed.

**Security details**

- **Tokens:** 256 random bits (`secrets.token_urlsafe(32)`). Only the SHA-256 is stored, in `password_reset_requests.token_hash`.
- **Rate limits:**
  - 5 Forgot Password requests per network address per 15 minutes. After that the answer is 429, whatever email was typed.
  - At most 3 reset emails per hour for an account. Further requests still get the same 202 answer but send nothing.
  - 20 reset-link submissions per address per 15 minutes.
- **Enumeration:** the answer is the same for every address. An address that matches no Admin leaves nothing in the
  database beyond the time and network address of the request. Requests older than 30 days are deleted.
- **Recipients:** links go only to the registered Admin email. Staff accounts and disabled Admins never receive links.
- **Logs:** they record what kind of email was sent and the masked recipient (`r***@gmail.com`). Tokens, links, passwords,
  the SMTP password and full addresses are never logged. Request bodies are never logged.
- **SMTP:** connects to `smtp.gmail.com:587`, upgrades with STARTTLS (certificate and host name checked) and only then
  logs in with the App Password. A server that doesn't offer STARTTLS is refused, so the password is never sent in clear text.
- **Production start checks:** the server refuses to start in production without `SMTP_USERNAME`/`SMTP_PASSWORD`,
  with a non-https `APP_PUBLIC_URL`, with `SMTP_PORT` other than 587, or with a link lifetime outside 5–60 minutes.

**The Admin's recovery email**

- Set it from Account menu → **Recovery email**. The current password is required, and both the old and the new address
  are notified.
- **Send test email** checks delivery.
- A banner reminds the Admin until an email is set.
- From the server console: `python -m app.cli set-admin-email <address>`.

## 3. Settings (backend environment only, never Git)

```
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=<the sending Gmail address>
SMTP_PASSWORD=<16-character Gmail App Password>
SMTP_FROM_NAME=Updaate Computers IMS
PASSWORD_RESET_MINUTES=15
APP_PUBLIC_URL=https://<the IMS web address>     # links are built from this; https only in production
```

**Gmail App Password**

1. Sign in to the sending Gmail account.
2. Turn on 2-Step Verification (Google Account → Security).
3. Create an App Password named "IMS" (Google Account → Security → App passwords).
4. Put the 16 characters in `SMTP_PASSWORD`. Use a development Gmail account for testing and a separate one for production.

**Behind nginx or another proxy:** start uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy IP>`. Otherwise every
request appears to come from the proxy, and the per-address limits apply to everyone together.

## 4. Deployment order

| Step | What | Where |
|---|---|---|
| 1 | Laptop or staging: `scripts/send_test_email.py --env-file <env> --to <you>` with a **development** Gmail account | Dhruvank |
| 2 | Laptop or staging: full flow (set email → Send test email → Forgot password → link → new password; Staff reset) | Dhruvank |
| 3 | `sql/2026-12-02_email_password_recovery.sql`. Additive only: `users.email` and `password_reset_requests`. Safe to run twice. | Pranav, after approval |
| 4 | Add the SMTP settings and `APP_PUBLIC_URL` to the server env; deploy this backend and frontend; run `python -m app.cli check-production` | Pranav, after approval |
| 5 | Admin sets the recovery email, then **Send test email** (must arrive) | Admin |
| 6 | `sql/2026-12-02_remove_recovery_keys_AFTER_TESTING.sql`. It disables every old recovery key and drops `users.recovery_key_hash`. | Pranav, after approval |

Step 6 checks the database itself and stops without changing anything until:
- the email migration has run;
- the Admin has a recovery email; and
- a test email or an emailed reset has succeeded on that database.

It is safe to run twice. The new code no longer reads the column, so old keys are already useless after step 4. Step 6
removes the stored hashes.

**Backups:** the VPS runs PostgreSQL 18, so `scripts/backup_db.py` needs pg_dump 18 (`PG_BIN`).

**Rollback:** before step 6, redeploy the previous build; the new column and table are simply unused. After step 6, the
recovery keys are gone for good, and the previous build would need the column again
(`ALTER TABLE users ADD COLUMN recovery_key_hash text`), with every account starting without a key.

## 5. Tests

- **Automated (pytest, Python 3.14.6, PostgreSQL 18.6):** `IMS_TEST_DATABASE_URL=postgresql+psycopg://…/ims_test` runs the
  suite against any disposable PostgreSQL. pgserver, which has no Python 3.13+ wheels, is now used only on Python 3.12 or
  older. New file: `tests/test_email_password_recovery.py`.
- **Migration rehearsal:** on PostgreSQL 18.6, with a copy of the current schema that includes recovery keys and the Supabase-style lock-down.
- **End to end:** the API and the browser, with a local SMTP server that requires STARTTLS and AUTH.
- **Real Gmail delivery** has to be tested on the laptop with a development account (step 1 above). The build workspace
  cannot reach Gmail.
