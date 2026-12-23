"""Gate 2 (25 Nov 2026), revised 21 Dec 2026 for the emailed password reset (the recovery key was removed): the public
password endpoints are throttled before any expensive work, the limits are shared by every worker and survive a restart,
counters hold no readable identity, and a missing counter table fails closed."""
from datetime import timedelta

import pytest
from sqlalchemy import select, text, update

from app import mailer, security, throttle
from app.common import now
from app.db import SessionLocal, engine
from app.models import SecurityRateLimit
from conftest import PASSWORD, login

LOGIN, REQUEST, CONFIRM = "/api/v1/auth/login", "/api/v1/auth/password-reset/request", "/api/v1/auth/password-reset/confirm"
NEW = "Brand-new-chief-77"


def ask(client, identifier="admin"):
    return client.post(REQUEST, json={"identifier": identifier})


def confirm(client, token="not-a-token", new=NEW):
    return client.post(CONFIRM, json={"token": token, "new_password": new, "confirm_password": new})


def sign_in(client, password=PASSWORD, username="admin"):
    return client.post(LOGIN, json={"username": username, "password": password})


def new_window():
    with SessionLocal() as db:
        db.execute(update(SecurityRateLimit).values(window_start=now() - timedelta(hours=1)))
        db.commit()


@pytest.fixture
def hashes(monkeypatch):
    """Counts real scrypt computations."""
    calls, real = [], security._scrypt

    def counted(*a):
        calls.append(1)
        return real(*a)
    monkeypatch.setattr(security, "_scrypt", counted)
    return calls


@pytest.fixture(autouse=True)
def no_mail(monkeypatch):
    monkeypatch.setattr(mailer, "send", lambda *a, **k: True)


def test_reset_checks_are_limited_before_any_hash(client, hashes):
    hashes.clear()
    codes = [confirm(client).status_code for _ in range(21)]
    assert codes[:20] == [400] * 20 and codes[20] == 429 and hashes == []
    new_window()
    assert confirm(client).status_code == 400


def test_sign_in_hashing_is_limited_per_address_for_any_name(client, hashes):
    hashes.clear()
    codes = [sign_in(client, "x", f"nobody{i}").status_code for i in range(70)]
    assert codes[:60] == [401] * 60 and codes[60:] == [429] * 10 and len(hashes) == 60
    new_window()
    assert sign_in(client).status_code == 200


def test_signed_in_password_confirmation_is_limited(admin, hashes):
    for _ in range(10):
        assert admin.post("/auth/change-password", json={"current_password": "guess", "new_password": NEW}).status_code == 400
    n = len(hashes)
    assert admin.post("/auth/change-password", json={"current_password": PASSWORD, "new_password": NEW}).status_code == 429 and len(hashes) == n
    new_window()
    assert admin.post("/auth/change-password", json={"current_password": PASSWORD, "new_password": NEW}).status_code == 204


def test_reset_limits_never_make_the_owner_wait_at_sign_in(client):
    for _ in range(5):
        ask(client)
        confirm(client)
    assert ask(client).status_code == 429
    assert sign_in(client).status_code == 200  # separate counters from users.failed_attempts / login_attempts


def test_counters_are_in_the_database_and_hold_no_readable_identity(client, admin):
    ask(client, "admin")
    confirm(client)
    with SessionLocal() as db:
        rows = db.execute(select(SecurityRateLimit.bucket, SecurityRateLimit.key_hash)).all()
    assert {"reset_request_ip", "reset_request_account", "reset_token_ip", "login_ip"} <= {b for b, _ in rows}
    assert all(len(h) == 64 and set(h) <= set("0123456789abcdef") for _, h in rows)
    assert not ({"recover_ip", "recover_ip_user"} & set(throttle.LIMITS))


def test_a_rolled_back_request_still_counts(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("stopped after counting")
    monkeypatch.setattr(security, "_usable_link", boom)
    for _ in range(20):
        assert confirm(client).status_code == 500
    monkeypatch.undo()
    assert confirm(client).status_code == 429


def test_missing_table_fails_closed(client, hashes):
    hashes.clear()
    with engine.begin() as c:
        c.execute(text("ALTER TABLE security_rate_limits RENAME TO security_rate_limits_away"))
    try:
        assert ask(client).status_code == 500 and confirm(client).status_code == 500 and sign_in(client).status_code == 500 and hashes == []
    finally:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE security_rate_limits_away RENAME TO security_rate_limits"))
    assert ask(client).status_code == 202


@pytest.mark.parametrize("ip, expected", [
    ("203.0.113.9", "203.0.113.9"), ("::ffff:203.0.113.9", "203.0.113.9"), ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"), (None, "unknown"), ("testclient", "testclient"),
])
def test_address_identity(ip, expected):
    assert throttle.client_network(ip) == expected


def test_old_counters_are_removed(client, monkeypatch):
    ask(client)
    with SessionLocal() as db:
        db.execute(update(SecurityRateLimit).values(window_start=now() - timedelta(days=2)))
        db.commit()
    monkeypatch.setattr(throttle.secrets, "randbelow", lambda n: 0)
    sign_in(client)
    with SessionLocal() as db:
        assert db.scalars(select(SecurityRateLimit.bucket)).all() == ["login_ip"]


def test_login_helper_still_works(client):
    assert login(client, "admin").get("/auth/me").status_code == 200
