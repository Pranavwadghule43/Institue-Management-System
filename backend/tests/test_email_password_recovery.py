"""2 Dec 2026: Admin password recovery by emailed link (Gmail SMTP) replaces the recovery keys; Admin resets Staff
passwords with their own password confirmed. All email goes to a fake SMTP server (no real messages are sent)."""
import logging
import re
import smtplib
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app import mailer
from app.common import now
from app.config import settings
from app.db import SessionLocal
from app.models import AuditLog, PasswordResetRequest, User
from conftest import PASSWORD, login, ok

FORGOT, RESET, CHECK = "/api/v1/auth/forgot-password", "/api/v1/auth/reset-password", "/api/v1/auth/reset-password/check"
ADMIN_EMAIL = "rakesh.admin@example.com"
NEW_PASS = "Fresh-chief-pass-2026"
GENERIC = ("If that email is registered to the IMS Admin, a password reset link has been sent to it. "
           "The link works once and expires in 15 minutes.")


@pytest.fixture
def outbox(monkeypatch):
    """SMTP configured, delivery captured."""
    sent = []
    monkeypatch.setattr(settings, "smtp_username", "ims.sender@example.com")
    monkeypatch.setattr(settings, "smtp_password", type(settings.smtp_password)("app-password-secret"))
    monkeypatch.setattr(mailer, "_deliver", lambda msg: sent.append(msg))
    return sent


@pytest.fixture
def registered(client):
    with SessionLocal() as db:
        db.execute(update(User).where(User.username == "admin").values(email=ADMIN_EMAIL))
        db.commit()


def body_of(msg) -> str:
    return msg.get_body(preferencelist=("plain",)).get_content()


def link_token(msg) -> str:
    m = re.search(r"/#/reset-password\?token=([A-Za-z0-9_\-]+)", body_of(msg))
    assert m, body_of(msg)
    return m.group(1)


def forgot(client, email=ADMIN_EMAIL):
    return client.post(FORGOT, json={"email": email})


# ----------------------------------------------------------------- request a link


def test_reset_link_is_emailed_only_to_the_registered_admin_address(client, outbox, registered):
    r = forgot(client, "  Rakesh.ADMIN@Example.com ")
    assert r.status_code == 202 and r.json() == {"message": GENERIC}
    assert len(outbox) == 1
    msg = outbox[0]
    assert msg["To"] == ADMIN_EMAIL and msg["Subject"] == "Reset your IMS password"
    assert msg["From"] == "Updaate Computers IMS <ims.sender@example.com>"
    token = link_token(msg)
    assert len(token) >= 43  # 256 random bits
    assert f"{settings.public_url}/#/reset-password?token={token}" in body_of(msg)
    with SessionLocal() as db:
        row = db.scalar(select(PasswordResetRequest).where(PasswordResetRequest.user_id.is_not(None)))
        assert row.token_hash != token and len(row.token_hash) == 64  # only the SHA-256 is stored
        assert timedelta(minutes=14) < row.expires_at - row.requested_at <= timedelta(minutes=15)
        entry = db.scalar(select(AuditLog).where(AuditLog.action == "PASSWORD_RESET_REQUESTED"))
        assert "r***@example.com" in entry.summary and token not in entry.summary


@pytest.mark.parametrize("email", ["someone@example.com", "admin@example.com", "RAKESH.admin@example.org"])
def test_unknown_addresses_get_the_same_answer_and_no_email(client, outbox, registered, email):
    r = forgot(client, email)
    assert r.status_code == 202 and r.json() == {"message": GENERIC}
    assert outbox == []
    with SessionLocal() as db:  # nothing about the typed address is kept
        row = db.scalar(select(PasswordResetRequest))
        assert row.user_id is None and row.token_hash is None


def test_staff_and_disabled_admin_never_get_links(client, outbox, registered, make_staff):
    make_staff(username="ravi.k")
    with SessionLocal() as db:
        db.execute(update(User).where(User.username == "ravi.k").values(email="ravi@example.com"))
        db.commit()
    assert forgot(client, "ravi@example.com").json() == {"message": GENERIC} and outbox == []
    with SessionLocal() as db:
        db.execute(update(User).where(User.username == "admin").values(is_active=False))
        db.commit()
    assert forgot(client).json() == {"message": GENERIC} and outbox == []


def test_bad_email_format_is_a_validation_error_not_a_lookup(client, outbox):
    r = forgot(client, "not-an-email")
    assert r.status_code == 422 and outbox == []


# ----------------------------------------------------------------- use the link


def test_link_sets_a_new_password_once_and_signs_out_everywhere(client, outbox, registered):
    other_device = login(client, "admin")
    forgot(client)
    token = link_token(outbox[0])
    assert ok(client.post(CHECK, json={"token": token}))["username"] == "admin"
    weak = client.post(RESET, json={"token": token, "new_password": "password123"})
    assert weak.status_code == 400 and weak.json()["error"]["code"] == "PASSWORD_TOO_WEAK"
    assert client.post(RESET, json={"token": token, "new_password": NEW_PASS}).status_code == 204  # still usable after a weak try
    assert other_device.get("/auth/me").status_code == 401  # every session ended
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": NEW_PASS}).status_code == 200
    again = client.post(RESET, json={"token": token, "new_password": "Another-chief-pass-77"})
    assert again.status_code == 400 and again.json()["error"]["code"] == "RESET_LINK_INVALID"  # single use
    assert client.post(CHECK, json={"token": token}).status_code == 400
    assert outbox[-1]["Subject"] == "Your IMS password was changed" and outbox[-1]["To"] == ADMIN_EMAIL
    with SessionLocal() as db:
        actions = list(db.scalars(select(AuditLog.action).order_by(AuditLog.id)))
        assert "PASSWORD_RESET_BY_EMAIL" in actions


def test_expired_and_superseded_links_do_not_work(client, outbox, registered):
    forgot(client)
    first = link_token(outbox[0])
    forgot(client)
    second = link_token(outbox[1])
    assert client.post(RESET, json={"token": first, "new_password": NEW_PASS}).status_code == 400  # only the newest link works
    with SessionLocal() as db:
        db.execute(update(PasswordResetRequest).values(expires_at=now() - timedelta(seconds=1)))
        db.commit()
    r = client.post(RESET, json={"token": second, "new_password": NEW_PASS})
    assert r.status_code == 400 and r.json()["error"]["code"] == "RESET_LINK_INVALID"
    assert client.post(RESET, json={"token": "x" * 43, "new_password": NEW_PASS}).status_code == 400


def test_reset_lifts_the_wait_and_the_address_block(client, outbox, registered):
    for i in range(20):  # an attacker on the same network as the Admin
        client.post("/api/v1/auth/login", json={"username": "admin", "password": f"attacker-{i}"})
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD}).json()["error"]["code"] == "TOO_MANY_ATTEMPTS"
    forgot(client)
    assert client.post(RESET, json={"token": link_token(outbox[0]), "new_password": NEW_PASS}).status_code == 204
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": NEW_PASS}).status_code == 200


# ----------------------------------------------------------------- limits


def test_requests_are_limited_per_address_without_revealing_anything(client, outbox, registered):
    answers = [forgot(client, e).status_code for e in ["x1@example.com", "x2@example.com", "x3@example.com", "x4@example.com", "x5@example.com"]]
    assert answers == [202] * 5
    for email in (ADMIN_EMAIL, "nobody@example.com"):  # known and unknown addresses: same 429
        r = forgot(client, email)
        assert r.status_code == 429 and r.json()["error"]["code"] == "TOO_MANY_RESET_REQUESTS" and r.headers["Retry-After"]
    assert outbox == []


def test_at_most_three_emails_per_hour_per_account(client, outbox, registered):
    with SessionLocal() as db:  # three earlier requests from other addresses
        for ip in ("10.0.0.1", "10.0.0.2", "10.0.0.3"):
            db.add(PasswordResetRequest(user_id=1, token_hash=ip.ljust(64, "0"), ip_address=ip, expires_at=now()))
        db.commit()
    r = forgot(client)
    assert r.status_code == 202 and r.json() == {"message": GENERIC} and outbox == []
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog.action).order_by(AuditLog.id.desc())) == "PASSWORD_RESET_THROTTLED"


def test_old_requests_are_cleared_after_30_days(client, outbox):
    with SessionLocal() as db:
        db.add(PasswordResetRequest(ip_address="10.9.9.9", requested_at=now() - timedelta(days=31)))
        db.commit()
    forgot(client, "nobody@example.com")
    with SessionLocal() as db:
        assert db.scalar(select(PasswordResetRequest.ip_address)) != "10.9.9.9"


# ----------------------------------------------------------------- the Admin's registered email


def test_admin_sets_the_recovery_email_with_the_current_password(client, admin, outbox, make_staff):
    assert ok(admin.get("/auth/me"))["recovery_email_set"] is False
    wrong = admin.put("/auth/recovery-email", json={"email": ADMIN_EMAIL, "current_password": "wrong"})
    assert wrong.status_code == 400 and wrong.json()["error"]["code"] == "INVALID_CURRENT_PASSWORD"
    assert ok(admin.put("/auth/recovery-email", json={"email": ADMIN_EMAIL.upper(), "current_password": PASSWORD}))["email"] == ADMIN_EMAIL
    assert ok(admin.get("/auth/me"))["recovery_email_set"] is True
    assert ok(admin.get("/auth/recovery-email"))["email"] == ADMIN_EMAIL
    assert outbox[-1]["To"] == ADMIN_EMAIL and outbox[-1]["Subject"] == "IMS recovery email set"
    client.post(FORGOT, json={"email": ADMIN_EMAIL})
    old_link = link_token(outbox[-1])
    ok(admin.put("/auth/recovery-email", json={"email": "new.admin@example.com", "current_password": PASSWORD}))
    assert {m["To"] for m in outbox[-2:]} == {"new.admin@example.com", ADMIN_EMAIL}  # both addresses are told
    assert client.post(RESET, json={"token": old_link, "new_password": NEW_PASS}).status_code == 400  # old links stop
    staff = make_staff()
    assert staff.put("/auth/recovery-email", json={"email": "s@example.com", "current_password": PASSWORD}).status_code == 403


def test_test_email_reports_success_and_failure(client, admin, registered, outbox, monkeypatch):
    assert ok(admin.post("/auth/recovery-email/test"))["sent_to"] == ADMIN_EMAIL
    assert outbox[-1]["Subject"] == "IMS test email"

    def refuse(msg):
        raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
    monkeypatch.setattr(mailer, "_deliver", refuse)
    r = admin.post("/auth/recovery-email/test")
    assert r.status_code == 502 and "Gmail App Password" in r.json()["error"]["message"]
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog.action).where(AuditLog.action == "RECOVERY_EMAIL_TESTED")) == "RECOVERY_EMAIL_TESTED"


# ----------------------------------------------------------------- recovery keys are gone


def test_recovery_key_endpoints_and_fields_are_removed(client, admin):
    assert admin.post("/auth/recovery-key", json={"current_password": PASSWORD}).status_code == 404
    assert client.post("/api/v1/auth/recover", json={"username": "admin", "recovery_key": "A" * 29, "new_password": NEW_PASS}).status_code == 404
    me = ok(admin.get("/auth/me"))
    assert not any("recovery_key" in k for k in me)
    assert not hasattr(User, "recovery_key_hash")
    staff = ok(admin.get("/staff"))["items"]
    assert not any("recovery_key_set" in s for s in staff)


# ----------------------------------------------------------------- Staff passwords: the Admin resets them


def test_admin_resets_a_staff_password_after_confirming_their_own(client, admin):
    created = ok(admin.post("/staff", json={"username": "ravi.k", "full_name": "Ravi K", "mobile": "9876500001"}), 201)
    uid = created["staff"]["id"]
    staff = login(client, "ravi.k", created["temporary_password"])
    assert staff.post("/auth/change-password", json={"current_password": created["temporary_password"], "new_password": "Ravi-own-pass-42"}).status_code == 204
    missing = admin.post(f"/staff/{uid}/reset-password", json={})
    assert missing.status_code == 422
    wrong = admin.post(f"/staff/{uid}/reset-password", json={"admin_password": "not-mine"})
    assert wrong.status_code == 400 and wrong.json()["error"]["code"] == "ADMIN_PASSWORD_INCORRECT"
    assert staff.get("/auth/me").status_code == 200  # nothing changed
    temp = ok(admin.post(f"/staff/{uid}/reset-password", json={"admin_password": PASSWORD}))["temporary_password"]
    assert temp and staff.get("/auth/me").status_code == 401  # their sessions ended
    fresh = login(client, "ravi.k", temp)
    assert fresh.get("/students").json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"
    # The Admin may choose the temporary password; it must pass the password rules and is not sent back.
    weak = admin.post(f"/staff/{uid}/reset-password", json={"admin_password": PASSWORD, "temporary_password": "password123"})
    assert weak.status_code == 400 and weak.json()["error"]["code"] == "PASSWORD_TOO_WEAK"
    chosen = ok(admin.post(f"/staff/{uid}/reset-password", json={"admin_password": PASSWORD, "temporary_password": "Counter-desk-temp-9"}))
    assert chosen["temporary_password"] is None and chosen["staff"]["must_change_password"] is True
    assert login(client, "ravi.k", "Counter-desk-temp-9").get("/auth/me").json()["must_change_password"] is True
    with SessionLocal() as db:
        entries = list(db.scalars(select(AuditLog).where(AuditLog.action.like("STAFF_PASSWORD_RESET%")).order_by(AuditLog.id)))
    assert [e.action for e in entries] == ["STAFF_PASSWORD_RESET_DENIED", "STAFF_PASSWORD_RESET", "STAFF_PASSWORD_RESET"]
    for e in entries:
        text = f"{e.summary} {e.before_data} {e.after_data}"
        assert temp not in text and "Counter-desk-temp-9" not in text and PASSWORD not in text


def test_only_the_admin_resets_staff_and_never_the_admin_account(client, admin, make_staff):
    staff = make_staff(perms=("staff.manage",))  # admin-only permission: cannot be delegated
    assert staff.post("/staff/1/reset-password", json={"admin_password": PASSWORD}).status_code == 403
    r = admin.post("/staff/1/reset-password", json={"admin_password": PASSWORD})
    assert r.status_code == 400 and r.json()["error"]["code"] == "CANNOT_CHANGE_ADMIN"


def test_admin_password_confirmations_are_rate_limited(client, admin, make_staff):
    make_staff(username="ravi.k")
    codes = [admin.post("/staff/2/reset-password", json={"admin_password": "guess"}).status_code for _ in range(6)]
    assert codes == [400] * 5 + [429]


# ----------------------------------------------------------------- secrets never reach the logs


def test_no_token_password_or_smtp_secret_in_logs(client, outbox, registered, caplog):
    caplog.set_level(logging.DEBUG)
    forgot(client)
    token = link_token(outbox[0])
    client.post(RESET, json={"token": token, "new_password": NEW_PASS})
    logs = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (token, NEW_PASS, "app-password-secret", ADMIN_EMAIL):
        assert secret not in logs
    assert "r***@example.com" in logs  # outcome is logged, masked


# ----------------------------------------------------------------- the SMTP conversation itself


class FakeSMTP:
    calls: list = []
    starttls_offered = True
    instances: list = []

    def __init__(self, host, port, timeout):
        FakeSMTP.calls = [("connect", host, port, timeout)]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        FakeSMTP.calls.append(("quit",))

    def ehlo(self):
        FakeSMTP.calls.append(("ehlo",))

    def has_extn(self, name):
        return name == "starttls" and FakeSMTP.starttls_offered

    def starttls(self, context):
        FakeSMTP.calls.append(("starttls", context.verify_mode.name, context.check_hostname))

    def login(self, user, password):
        FakeSMTP.calls.append(("login", user, password))

    def send_message(self, msg):
        FakeSMTP.calls.append(("send", msg["To"]))


def test_smtp_uses_starttls_before_login_and_refuses_without_it(monkeypatch):
    monkeypatch.setattr(settings, "smtp_username", "ims.sender@gmail.com")
    monkeypatch.setattr(settings, "smtp_password", type(settings.smtp_password)("abcd efgh ijkl mnop"))
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    mailer.send("someone@example.com", "Hi", "Body")
    names = [c[0] for c in FakeSMTP.calls]
    assert FakeSMTP.calls[0] == ("connect", "smtp.gmail.com", 587, 20)
    assert names == ["connect", "ehlo", "starttls", "ehlo", "login", "send", "quit"]
    assert FakeSMTP.calls[2] == ("starttls", "CERT_REQUIRED", True)  # certificate and host name checked
    FakeSMTP.starttls_offered = False
    try:
        with pytest.raises(mailer.MailError, match="STARTTLS"):
            mailer.send("someone@example.com", "Hi", "Body")
        assert "login" not in [c[0] for c in FakeSMTP.calls]  # the password was never sent
    finally:
        FakeSMTP.starttls_offered = True


def test_not_configured_means_no_send(monkeypatch):
    with pytest.raises(mailer.MailError, match="not set up"):
        mailer.send("someone@example.com", "Hi", "Body")
    assert mailer.mask("rakesh@example.com") == "r***@example.com"
