"""Forgotten password by email (21 Dec 2026), replacing the one-time recovery key.

A username or registered email asks for a link; the link goes only to the account's registered address, works once,
expires, and is stored only as SHA-256. The answer never says whether the account exists. Setting the password ends every
session and is audited. Requests and token checks are rate limited. Mail is captured here, never sent: synthetic data in
the suite's throwaway local PostgreSQL only (the real Gmail check is a separate, manual local step).
"""
import hashlib
import logging
import os
import re
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url

from app import db_target, mailer, security
from app.config import Settings, production_problems, settings
from app.db import SessionLocal
from app.models import AuditLog, PasswordResetToken, User, UserSession
from conftest import PASSWORD, TEST_DATABASE_URL, login, ok
from test_schema_drift import LATER_M08, drift, without

ADMIN_EMAIL = "admin.reset@example.test"  # synthetic: the suite never sends mail
REQUEST, CHECK, CONFIRM = "/api/v1/auth/password-reset/request", "/api/v1/auth/password-reset/check", "/api/v1/auth/password-reset/confirm"
NEW = "Fresh-chief-pass-2026"
SQL = Path(__file__).resolve().parents[1] / "sql"


@pytest.fixture
def outbox(monkeypatch):
    sent = []

    def capture(to, subject, text_body, html_body=None):
        sent.append({"to": to, "subject": subject, "text": text_body, "html": html_body})
        return True
    monkeypatch.setattr(mailer, "send", capture)
    return sent


def set_email(username, email):
    with SessionLocal() as db:
        db.execute(text("UPDATE users SET email = :e WHERE username = :u"), {"e": email, "u": username})
        db.commit()


@pytest.fixture
def admin_email():
    set_email("admin", ADMIN_EMAIL)
    return ADMIN_EMAIL


def ask(client, identifier):
    return client.post(REQUEST, json={"identifier": identifier})


def token_of(mail) -> str:
    m = re.search(r"#/reset-password\?token=([A-Za-z0-9_-]+)", mail["text"])
    assert m, mail["text"]
    return m.group(1)


def confirm(client, token, new=NEW, again=None, **extra):
    return client.post(CONFIRM, json={"token": token, "new_password": new, "confirm_password": again or new} | extra)


def sign_in(client, password=PASSWORD, username="admin"):
    return client.post("/api/v1/auth/login", json={"username": username, "password": password})


def actions():
    with SessionLocal() as db:
        return [a for a, in db.execute(select(AuditLog.action).order_by(AuditLog.id))]


# ----------------------------------------------------------------- request


def test_request_emails_one_link_to_the_registered_address_and_stores_only_a_hash(client, admin_email, outbox):
    r = ask(client, "admin")
    assert r.status_code == 202 and r.json() == security.RESET_SENT
    assert "token" not in r.text.lower()
    assert len(outbox) == 1 and outbox[0]["to"] == ADMIN_EMAIL and outbox[0]["subject"] == "Reset your IMS password"
    token = token_of(outbox[0])
    assert len(token) >= 43 and token in outbox[0]["html"]
    with SessionLocal() as db:
        row = db.scalars(select(PasswordResetToken)).one()
        stored = db.execute(text("SELECT row_to_json(t)::text FROM password_reset_tokens t")).scalar()
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest() and token not in stored
    minutes = (row.expires_at - row.created_at).total_seconds() / 60
    assert minutes == settings.password_reset_token_minutes and 15 <= minutes <= 30
    assert ask(client, ADMIN_EMAIL.upper()).status_code == 202 and outbox[1]["to"] == ADMIN_EMAIL  # registered email, any case


def test_the_answer_is_the_same_whether_or_not_the_account_exists(client, admin, make_staff, outbox):
    make_staff(["students.view"], "noemail")
    gone = make_staff(["students.view"], "disabled1")
    set_email("disabled1", "disabled1@example.test")
    with SessionLocal() as db:
        db.execute(text("UPDATE users SET is_active = false WHERE username = 'disabled1'"))
        db.commit()
    set_email("admin", ADMIN_EMAIL)
    answers = {ident: ask(client, ident) for ident in ("admin", "nobody-here", "nobody@example.test", "noemail", "disabled1", "disabled1@example.test")}
    assert {(r.status_code, r.text) for r in answers.values()} == {(202, answers["admin"].text)}
    assert [m["to"] for m in outbox] == [ADMIN_EMAIL]  # only the real, active account with an address got mail
    assert "PASSWORD_RESET_NO_EMAIL" in actions()
    assert gone.get("/auth/me").status_code == 401


# ----------------------------------------------------------------- the link


def test_valid_link_sets_the_password_once_ends_every_session_and_is_audited(client, admin, admin_email, outbox):
    other = login(client, "admin")
    ask(client, "admin")
    token = token_of(outbox[0])
    assert ok(client.post(CHECK, json={"token": token})) == {"valid": True}
    r = confirm(client, token)
    assert r.status_code == 204 and r.text == ""
    assert admin.get("/auth/me").status_code == 401 and other.get("/auth/me").status_code == 401  # every session ended
    assert sign_in(client).status_code == 401 and sign_in(client, NEW).status_code == 200
    with SessionLocal() as db:
        u = db.scalars(select(User).where(User.username == "admin")).one()
        assert security.verify_password(NEW, u.password_hash) and NEW not in u.password_hash
        assert db.scalar(select(func.count()).select_from(UserSession).where(UserSession.revoked_at.is_(None))) == 1  # the sign-in above
        link = db.scalars(select(PasswordResetToken)).one()
        assert link.used_at is not None and link.request_ip and link.user_agent
        done = db.scalars(select(AuditLog).where(AuditLog.action == "PASSWORD_RESET_COMPLETED")).one()
        assert done.actor_id == u.id and token not in (done.summary or "")
    assert {"PASSWORD_RESET_REQUESTED", "PASSWORD_RESET_COMPLETED"} <= set(actions())
    again = confirm(client, token, "Another-chief-pass-77")  # reuse
    assert again.status_code == 400 and again.json()["error"]["code"] == "RESET_LINK_INVALID"
    assert client.post(CHECK, json={"token": token}).json()["error"]["code"] == "RESET_LINK_INVALID"


def test_expired_and_invalid_links_are_refused(client, admin_email, outbox):
    ask(client, "admin")
    token = token_of(outbox[0])
    with SessionLocal() as db:
        db.execute(text("UPDATE password_reset_tokens SET created_at = now() - interval '2 hours', expires_at = now() - interval '1 second'"))
        db.commit()
    for t in (token, "not-a-real-token", token[:-1] + ("A" if token[-1] != "A" else "B")):
        assert confirm(client, t).json()["error"]["code"] == "RESET_LINK_INVALID"
        assert client.post(CHECK, json={"token": t}).status_code == 400
    assert sign_in(client).status_code == 200  # nothing changed


def test_weak_and_mismatched_passwords_keep_the_link_usable(client, admin_email, outbox):
    ask(client, "admin")
    token = token_of(outbox[0])
    weak = confirm(client, token, "password123")
    assert weak.status_code == 400 and weak.json()["error"]["code"] == "PASSWORD_TOO_WEAK"
    assert confirm(client, token, "admin-pass-2026x").json()["error"]["code"] == "PASSWORD_TOO_WEAK"  # contains the username
    mismatch = confirm(client, token, NEW, NEW + "x")
    assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == "PASSWORD_MISMATCH"
    assert mismatch.json()["error"]["field_errors"] == {"confirm_password": "The two passwords don't match."}
    assert confirm(client, token).status_code == 204


def test_only_the_newest_link_works_and_password_changes_revoke_links(client, admin, admin_email, outbox, make_staff):
    ask(client, "admin")
    ask(client, "admin")
    first, second = token_of(outbox[0]), token_of(outbox[1])
    assert confirm(client, first).json()["error"]["code"] == "RESET_LINK_INVALID"
    assert admin.post("/auth/change-password", json={"current_password": PASSWORD, "new_password": "Changed-chief-2026"}).status_code == 204
    assert confirm(client, second).json()["error"]["code"] == "RESET_LINK_INVALID"  # the password was changed meanwhile
    staff = make_staff(["students.view"], "ravi")
    set_email("ravi", "ravi@example.test")
    ask(client, "ravi")
    link = token_of(outbox[2])
    uid = ok(staff.get("/auth/me"))["id"]
    ok(admin.post(f"/staff/{uid}/reset-password"))  # the Admin's existing reset workflow
    assert confirm(client, link, "Ravi-own-pass-2026").json()["error"]["code"] == "RESET_LINK_INVALID"


def test_parallel_use_of_one_link_wins_once(client, admin_email, outbox):
    ask(client, "admin")
    token = token_of(outbox[0])
    with ThreadPoolExecutor(4) as pool:
        codes = sorted(pool.map(lambda i: confirm(client, token, f"Parallel-chief-{i}{i}x").status_code, range(4)))
    assert codes == [204, 400, 400, 400]
    assert actions().count("PASSWORD_RESET_COMPLETED") == 1


def test_a_reset_lifts_the_sign_in_wait(client, admin_email, outbox):
    for _ in range(6):
        sign_in(client, "wrong-guess")
    assert sign_in(client).status_code == 429
    ask(client, "admin")
    assert confirm(client, token_of(outbox[0])).status_code == 204
    assert sign_in(client, NEW).status_code == 200


# ----------------------------------------------------------------- staff and other accounts


def test_staff_reset_their_own_password_by_email(client, admin, make_staff, outbox):
    staff = make_staff(["students.view"], "meera")
    uid = ok(staff.get("/auth/me"))["id"]
    ok(admin.patch(f"/staff/{uid}", json={"email": "Meera.Desk@example.test"}))  # set by the Admin on the Staff page
    assert ok(admin.get(f"/staff/{uid}"))["email"] == "Meera.Desk@example.test"
    assert ask(client, "meera.desk@example.test").status_code == 202
    assert [m["to"] for m in outbox] == ["Meera.Desk@example.test"]
    assert confirm(client, token_of(outbox[0]), "Desk-own-pass-2026").status_code == 204
    assert sign_in(client, "Desk-own-pass-2026", "meera").status_code == 200
    assert sign_in(client).status_code == 200  # the Admin is not affected
    with SessionLocal() as db:
        u = db.scalars(select(User).where(User.username == "meera")).one()
        assert u.is_active and u.deleted_at is None  # never deactivated or removed by a reset


def test_signed_in_user_cannot_reset_another_account(client, admin_email, make_staff, outbox):
    staff = make_staff(["students.view", "staff.manage"], "intruder")
    set_email("intruder", "intruder@example.test")
    r = staff.post("/auth/password-reset/request", json={"identifier": "admin"})
    assert r.status_code == 202 and "token" not in r.text
    assert [m["to"] for m in outbox] == [ADMIN_EMAIL]  # the link went to the Admin's own address, not to the requester
    # The confirm step takes nothing but the token: no session, name or id can point it at an account.
    assert staff.post("/auth/password-reset/confirm", json={"token": "guess", "new_password": NEW, "confirm_password": NEW}).status_code == 400
    extra = staff.post("/auth/password-reset/confirm", json={"token": "guess", "new_password": NEW, "confirm_password": NEW, "username": "admin"})
    assert extra.status_code in (400, 422)
    assert staff.post("/auth/password-reset/request", json={"identifier": "admin", "email": "intruder@example.test"}).status_code in (400, 422)
    ask(client, "intruder")
    own = token_of(outbox[-1])
    assert confirm(client, own, "Second-own-pass-2026").status_code == 204
    assert sign_in(client).status_code == 200 and sign_in(client, "Second-own-pass-2026", "intruder").status_code == 200  # only its own account


def test_email_addresses_are_unique_and_validated(admin, make_staff):
    make_staff(["students.view"], "one")
    two = make_staff(["students.view"], "two")
    set_email("one", "shared@example.test")
    uid = ok(two.get("/auth/me"))["id"]
    r = admin.patch(f"/staff/{uid}", json={"email": "SHARED@example.test"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "EMAIL_IN_USE"
    assert admin.patch(f"/staff/{uid}", json={"email": "not-an-email"}).status_code in (400, 422)
    created = admin.post("/staff", json={"username": "three", "full_name": "Three", "email": "shared@example.test"})
    assert created.status_code == 409
    assert ok(admin.patch(f"/staff/{uid}", json={"email": "two@example.test"}))["email"] == "two@example.test"
    assert "STAFF_EMAIL_CHANGED" in actions()


# ----------------------------------------------------------------- limits


def test_requests_are_limited_per_account_and_per_address(client, admin_email, outbox):
    codes = [ask(client, "admin").status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429] and len(outbox) == 3
    codes = [ask(client, f"nobody{i}").status_code for i in range(7)]  # 4 + 7 = 11 from this address
    assert codes[:6] == [202] * 6 and codes[6] == 429
    assert ask(client, "admin").json()["error"]["code"] == "RATE_LIMITED" and len(outbox) == 3


def test_token_checks_are_limited_per_address(client):
    codes = [client.post(CHECK, json={"token": f"guess-{i}"}).status_code for i in range(21)]
    assert codes[:20] == [400] * 20 and codes[20] == 429
    assert confirm(client, "guess").status_code == 429


# ----------------------------------------------------------------- recovery key removed


def test_recovery_key_workflow_is_gone(client, admin):
    assert client.post("/api/v1/auth/recover", json={"username": "admin", "recovery_key": "A" * 25, "new_password": NEW}).status_code in (404, 405)
    assert admin.post("/auth/recovery-key", json={"current_password": PASSWORD}).status_code in (404, 405)
    me = ok(admin.get("/auth/me"))
    assert not any("recovery" in k for k in me)
    assert not any("recovery" in k for k in ok(sign_in(client))["user"])
    staff = ok(admin.get("/staff"))["items"]
    assert staff and not any("recovery" in k for row in staff for k in row)
    paths = set(client.app.openapi()["paths"])
    assert not any("recover" in p for p in paths)
    assert {"/api/v1/auth/password-reset/request", "/api/v1/auth/password-reset/check", "/api/v1/auth/password-reset/confirm"} <= paths


# ----------------------------------------------------------------- mail delivery and logs


class FakeSMTP:
    sent: list = []
    calls: list = []

    def __init__(self, host, port, timeout=None, **kw):
        FakeSMTP.calls.append(("connect", host, port))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        pass

    def starttls(self, context=None):
        FakeSMTP.calls.append(("starttls", context is not None))

    def login(self, user, password):
        FakeSMTP.calls.append(("login", user, bool(password)))

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.sent, FakeSMTP.calls = [], []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    for k, v in (("smtp_host", "smtp.gmail.com"), ("smtp_port", 587), ("smtp_username", "sender@example.test"),
                 ("smtp_password", SecretStr("app-password-for-tests")), ("smtp_from_email", "sender@example.test"),
                 ("smtp_from_name", "IMS Test"), ("smtp_allowed_recipients", ADMIN_EMAIL), ("password_reset_base_url", "http://127.0.0.1:5184/")):
        monkeypatch.setattr(settings, k, v)
    return FakeSMTP


def test_gmail_smtp_uses_starttls_and_the_allow_list(client, admin_email, make_staff, smtp, caplog):
    caplog.set_level(logging.DEBUG)
    assert ask(client, "admin").status_code == 202
    assert smtp.calls[:3] == [("connect", "smtp.gmail.com", 587), ("starttls", True), ("login", "sender@example.test", True)]
    msg = smtp.sent[0]
    assert msg["To"] == ADMIN_EMAIL and msg["From"] == "IMS Test <sender@example.test>"
    body = msg.get_body(("plain",)).get_content()
    token = re.search(r"token=([A-Za-z0-9_-]+)", body).group(1)
    assert "http://127.0.0.1:5184/#/reset-password?token=" in body
    make_staff(["students.view"], "outside")
    set_email("outside", "someone.else@example.test")
    assert ask(client, "outside").status_code == 202 and len(smtp.sent) == 1  # not in SMTP_ALLOWED_RECIPIENTS: not sent
    assert confirm(client, token).status_code == 204
    logs = caplog.text
    for secret in (token, NEW, "app-password-for-tests", hashlib.sha256(token.encode()).hexdigest()):
        assert secret not in logs


def test_failed_delivery_is_audited_without_the_link(client, admin_email, monkeypatch):
    class Down(FakeSMTP):
        def __init__(self, *a, **kw):
            raise OSError("connection refused")
    monkeypatch.setattr(mailer.smtplib, "SMTP", Down)
    for k, v in (("smtp_host", "smtp.gmail.com"), ("smtp_from_email", "sender@example.test")):
        monkeypatch.setattr(settings, k, v)
    assert ask(client, "admin").status_code == 202  # the answer does not depend on delivery
    with SessionLocal() as db:
        row = db.scalars(select(AuditLog).where(AuditLog.action == "PASSWORD_RESET_EMAIL_FAILED")).one()
    assert "token" not in (row.summary or "").lower()


def test_mail_is_off_without_smtp_settings(caplog):
    caplog.set_level(logging.DEBUG)
    assert settings.mail_enabled is False  # the suite never configures SMTP
    assert mailer.send(ADMIN_EMAIL, "s", "body with secret-xyz") is False
    assert "secret-xyz" not in caplog.text


def test_production_needs_an_https_reset_address(tmp_path):
    s = Settings(_env_file=None, database_url="postgresql://x@127.0.0.1/x", smtp_host="smtp.gmail.com", smtp_from_email="a@example.test",
                 password_reset_base_url="http://127.0.0.1:5184/")
    assert any("PASSWORD_RESET_BASE_URL" in p for p in production_problems(s))
    s = s.model_copy(update={"password_reset_base_url": "https://ims.example.test/"})
    assert not any("PASSWORD_RESET_BASE_URL" in p for p in production_problems(s))
    assert Settings(_env_file=None, database_url="postgresql://x@/x", password_reset_token_minutes=20).password_reset_token_minutes == 20
    with pytest.raises(Exception):
        Settings(_env_file=None, database_url="postgresql://x@/x", password_reset_token_minutes=600)


# ----------------------------------------------------------------- migration


@pytest.mark.parametrize("role", ["ims_api", "knowit_ims_api"])
def test_migration_is_additive_repeatable_and_grants_only_what_is_needed(role):
    pg_bin = os.environ.get("IMS_TEST_PG_BIN")
    psql = Path(pg_bin or "") / ("psql.exe" if os.name == "nt" else "psql")
    if not pg_bin or not psql.exists():
        pytest.skip("set IMS_TEST_PG_BIN to a PostgreSQL bin folder with psql")
    admin_url = make_url(TEST_DATABASE_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    db_target.require_target(admin_url, "password reset migration test")
    name = f"ims_pwr_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name} TEMPLATE template0")
        for r in ("ims_api", "knowit_ims_api"):
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,)).fetchone():
                c.execute(f"CREATE ROLE {r} NOLOGIN NOINHERIT")
    target = make_url(admin_url).set(database=name).render_as_string(hide_password=False)
    db_target.require_target(target, "password reset migration test")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}

    def run(*a):
        return subprocess.run([str(psql), "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", target, *map(str, a)], env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=180)

    def apply(*files):
        for f in files:
            r = run("-f", f)
            assert r.returncode == 0, f"{f.name}: {r.stderr[-800:]}"

    security_sql = SQL / "2026-11-23_lock_down_data_api.sql" if role == "ims_api" else SQL / "fresh-init" / "20_security.sql"
    mine, back = SQL / "2026-12-21_password_reset_email.sql", SQL / "2026-12-21_password_reset_email_ROLLBACK.sql"
    modules = [SQL / n for n in ("2026-12-14_enquiry_module_01.sql", "2026-12-15_enquiry_module_02.sql", "2026-12-16_admission_module_03.sql",
                                 "2026-12-17_academics_module_04.sql", "2026-12-22_student_lifecycle_module_06.sql",
                                 "2026-12-23_finance_module_07.sql")]  # Module 09 sits on Module 07
    try:
        apply(SQL / "fresh-init" / "10_schema.sql", security_sql, *modules)
        assert run("-c", "INSERT INTO users (username, full_name, role, password_hash, recovery_key_hash) VALUES "
                         "('admin', 'Old Admin', 'ADMIN', 'scrypt$x', 'scrypt$oldkey')").returncode == 0
        apply(mine, mine)  # safe to run twice
        if role == "ims_api":
            apply(security_sql)  # the lock-down can run again later and keeps the new rights
        eng = create_engine(target.replace("postgresql://", "postgresql+psycopg://", 1))
        try:
            assert without(drift(eng), LATER_M08) == []  # Module 08 is a separate migration
        finally:
            eng.dispose()
        with psycopg.connect(target) as c:
            assert c.execute("SELECT username, password_hash, recovery_key_hash, email FROM users").fetchall() == [("admin", "scrypt$x", "scrypt$oldkey", None)]
            c.execute(f"SET ROLE {role}")
            c.execute("UPDATE users SET email = 'a@example.test' WHERE username = 'admin'")
            c.execute("INSERT INTO password_reset_tokens (user_id, token_hash, expires_at) SELECT id, repeat('a', 64), now() + interval '20 minutes' FROM users")
            c.execute("UPDATE password_reset_tokens SET used_at = now()")
            c.execute("RESET ROLE")
            c.commit()
            for bad, why in (("DELETE FROM password_reset_tokens", psycopg.errors.InsufficientPrivilege),
                             ("UPDATE password_reset_tokens SET token_hash = repeat('b', 64)", psycopg.errors.InsufficientPrivilege),
                             ("UPDATE password_reset_tokens SET expires_at = now() + interval '9 days'", psycopg.errors.InsufficientPrivilege),
                             ("INSERT INTO password_reset_tokens (user_id, token_hash, expires_at) SELECT id, 'plain-token', now() + interval '1 hour' FROM users",
                              psycopg.errors.CheckViolation)):
                c.execute(f"SET ROLE {role}")
                with pytest.raises(why):
                    c.execute(bad)
                c.rollback()
            with pytest.raises(psycopg.errors.UniqueViolation):
                c.execute("INSERT INTO users (username, full_name, role, email) VALUES ('s1', 'S', 'STAFF', 'A@EXAMPLE.TEST')")
            c.rollback()
        assert "IMS_PWRESET_ROLLBACK_NOT_APPROVED" in run("-f", back).stderr
        r = run("-c", "SET ims.password_reset_email_rollback_approval = 'LOCAL-TEST'", "-f", back)
        assert r.returncode == 0, r.stderr
        with psycopg.connect(target) as c:
            assert c.execute("SELECT to_regclass('public.password_reset_tokens')").fetchone() == (None,)
            assert c.execute("SELECT count(*) FROM users").fetchone() == (1,)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def test_tokens_are_never_logged_in_request_lines(client, admin_email, outbox, caplog):
    caplog.set_level(logging.DEBUG)
    ask(client, "admin")
    token = token_of(outbox[0])
    client.post(CHECK, json={"token": token})
    confirm(client, token, NEW + "!", NEW + "?")
    confirm(client, token)
    assert token not in caplog.text and NEW not in caplog.text and "password-reset/confirm" in caplog.text
