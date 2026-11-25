"""Gate 2 (25 Nov 2026): recovery is throttled before any password hash, and can't be used to lock the owner out of the
normal sign-in; recovery keys stay single use; the limits are shared by every worker and survive a restart."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app import security, throttle
from app.common import now
from app.db import SessionLocal, engine
from app.main import app
from app.models import AuditLog, LoginAttempt, SecurityRateLimit, User
from conftest import PASSWORD, login, ok

LOGIN, RECOVER = "/api/v1/auth/login", "/api/v1/auth/recover"
WRONG = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
NEW = "Brand-new-chief-77"


def recover(client, key=WRONG, username="admin", new=NEW):
    return client.post(RECOVER, json={"username": username, "recovery_key": key, "new_password": new})


def sign_in(client, password=PASSWORD, username="admin"):
    return client.post(LOGIN, json={"username": username, "password": password})


def make_key(api, password=PASSWORD):
    return ok(api.post("/auth/recovery-key", json={"current_password": password}))["recovery_key"]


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


def test_limit_is_applied_before_the_hash(client, admin, hashes):
    make_key(admin)
    hashes.clear()
    for _ in range(5):
        assert recover(client).json()["error"]["code"] == "RECOVERY_FAILED"
    assert len(hashes) == 5
    for _ in range(10):
        r = recover(client)
        assert r.status_code == 429 and r.json()["error"]["code"] == "RATE_LIMITED" and 1 <= int(r.headers["Retry-After"]) <= 900
    assert len(hashes) == 5  # refused calls cost no hash at all


def test_a_refused_call_reads_and_locks_no_account(client, admin):
    from test_performance import count_queries
    for _ in range(5):
        recover(client)
    with count_queries() as q:
        assert recover(client).status_code == 429
    assert len(q) <= 3 and not any("users" in s for s in q), q


def test_malformed_keys_and_weak_passwords_cost_no_hash(client, admin, hashes):
    make_key(admin)
    hashes.clear()
    assert recover(client, key="nope").json()["error"]["code"] == "RECOVERY_FAILED"
    for _ in range(30):  # a person trying weak passwords doesn't use up their tries either
        assert recover(client, new="password123").json()["error"]["code"] == "PASSWORD_TOO_WEAK"
    assert hashes == []


def test_trying_many_names_is_limited_per_address(client, admin, hashes):
    hashes.clear()
    codes = [recover(client, username=f"nobody{i}").status_code for i in range(30)]
    assert codes == [400] * 20 + [429] * 10 and len(hashes) == 20


def test_failed_recovery_never_touches_the_normal_sign_in(client, admin):
    make_key(admin)
    for _ in range(40):
        recover(client)
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.username == "admin"))
        assert u.failed_attempts == 0 and u.locked_until is None
        assert db.scalar(select(func.count()).where(LoginAttempt.succeeded.is_(False))) == 0
    assert sign_in(client).status_code == 200  # the owner signs in as if nothing had happened
    assert ok(admin.get("/auth/me"))["recovery_key_set"] is True  # existing sessions and the key are untouched
    # ... and a few wrong passwords afterwards are judged on their own.
    for _ in range(4):
        assert sign_in(client, "wrong").status_code == 401
    assert sign_in(client).status_code == 200


def test_failed_recovery_does_not_extend_an_existing_sign_in_wait(client, admin):
    make_key(admin)
    for _ in range(5):
        sign_in(client, "wrong")
    with SessionLocal() as db:
        before = db.execute(select(User.failed_attempts, User.locked_until).where(User.username == "admin")).one()
    for _ in range(5):
        recover(client)
    with SessionLocal() as db:
        assert db.execute(select(User.failed_attempts, User.locked_until).where(User.username == "admin")).one() == before


def test_wrong_keys_for_one_account_do_not_stop_another(client, admin, make_staff):
    staff = make_staff(username="ravi")
    key = make_key(staff)
    for _ in range(6):
        recover(client)
    assert recover(client).status_code == 429
    assert recover(client, key, "ravi", "Staff-own-pass-42").status_code == 200


def test_an_attacker_elsewhere_does_not_stop_the_owner(admin):
    key = make_key(admin)
    with TestClient(app, client=("203.0.113.9", 1)) as attacker:
        for _ in range(30):
            recover(attacker)
        assert recover(attacker, key).status_code == 429  # even the right key is not looked at from there
    with TestClient(app, client=("198.51.100.7", 1)) as owner:
        assert recover(owner, key).status_code == 200


def test_the_window_opens_again_and_a_refused_call_does_not_extend_it(client, admin):
    key = make_key(admin)
    for _ in range(5):
        recover(client)
    with SessionLocal() as db:
        start = db.scalar(select(SecurityRateLimit.window_start).where(SecurityRateLimit.bucket == "recover_ip_user"))
    recover(client)
    with SessionLocal() as db:
        assert db.scalar(select(SecurityRateLimit.window_start).where(SecurityRateLimit.bucket == "recover_ip_user")) == start
    new_window()
    assert recover(client, key).status_code == 200


def test_success_clears_the_owners_own_counter(client, admin):
    key = make_key(admin)
    for _ in range(4):
        recover(client)
    key = ok(recover(client, key))["recovery_key"]
    for _ in range(4):
        assert recover(client).status_code == 400
    assert recover(client, key, new="Another-chief-88").status_code == 200


def test_parallel_wrong_keys_cannot_slip_past_the_limit(client, admin, hashes):
    make_key(admin)
    hashes.clear()
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: recover(client).status_code, range(24)))
    assert codes.count(400) == 5 and codes.count(429) == 19 and len(hashes) == 5


def test_one_key_used_twice_at_the_same_time_works_once(client, admin, monkeypatch):
    key = make_key(admin)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda i: recover(client, key, new=f"Parallel-chief-{i}{i}"), range(4)))
    won = [i for i, r in enumerate(results) if r.status_code == 200]
    assert len(won) == 1 and all(r.json()["error"]["code"] == "RECOVERY_FAILED" for i, r in enumerate(results) if i not in won)
    assert [sign_in(client, f"Parallel-chief-{i}{i}").status_code == 200 for i in range(4)].count(True) == 1
    assert sign_in(client, f"Parallel-chief-{won[0]}{won[0]}").status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).where(AuditLog.action == "PASSWORD_RECOVERED")) == 1


def test_a_key_withdrawn_while_it_is_being_checked_is_refused(client, admin, monkeypatch):
    key = make_key(admin)
    real = security.verify_password

    def slow(password, stored):
        result = real(password, stored)
        with SessionLocal() as db:  # e.g. the Admin resets the account in the meantime
            db.execute(update(User).where(User.username == "admin").values(recovery_key_hash=None))
            db.commit()
        return result
    monkeypatch.setattr(security, "verify_password", slow)
    assert recover(client, key).json()["error"]["code"] == "RECOVERY_FAILED"
    monkeypatch.undo()
    assert sign_in(client).status_code == 200  # the password did not change


def test_no_row_lock_is_held_while_hashing(client, admin, monkeypatch):
    make_key(admin)
    real = security.verify_password

    def check(password, stored):
        with engine.connect() as c:  # would block (and time out) if recover still held the user's row
            c.execute(text("SET LOCAL lock_timeout = '2s'"))
            c.execute(text("SELECT id FROM users WHERE username = 'admin' FOR UPDATE"))
        return real(password, stored)
    monkeypatch.setattr(security, "verify_password", check)
    assert recover(client).json()["error"]["code"] == "RECOVERY_FAILED"


def test_wrong_keys_are_audited_for_real_accounts_without_the_key(client, admin):
    make_key(admin)
    recover(client)
    recover(client, username="nobody-here")
    with SessionLocal() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "PASSWORD_RECOVERY_FAILED")).all()
    assert [(r.entity_id, r.category) for r in rows] == [("admin", "Security")] and WRONG[:5] not in str(rows[0].summary)


def test_removed_and_disabled_accounts_cannot_recover(client, admin, make_staff):
    staff = make_staff(username="ravi")
    key = make_key(staff)
    with SessionLocal() as db:
        db.execute(update(User).where(User.username == "ravi").values(is_active=False))
        db.commit()
    assert recover(client, key, "ravi").json()["error"]["code"] == "RECOVERY_FAILED"


# ----------------------------------------------------------------- shared limits


def test_sign_in_hashing_is_limited_per_address_for_any_name(client, hashes):
    hashes.clear()
    codes = [sign_in(client, "x", f"nobody{i}").status_code for i in range(70)]
    assert codes[:60] == [401] * 60 and codes[60:] == [429] * 10 and len(hashes) == 60
    new_window()
    assert sign_in(client).status_code == 200


def test_signed_in_password_confirmation_is_limited(admin, hashes):
    for _ in range(10):
        assert admin.post("/auth/recovery-key", json={"current_password": "guess"}).status_code == 400
    n = len(hashes)
    assert admin.post("/auth/change-password", json={"current_password": PASSWORD, "new_password": NEW}).status_code == 429
    assert admin.post("/auth/recovery-key", json={"current_password": PASSWORD}).status_code == 429 and len(hashes) == n
    new_window()
    assert admin.post("/auth/change-password", json={"current_password": PASSWORD, "new_password": NEW}).status_code == 204


def test_counters_are_in_the_database_and_hold_no_readable_identity(client, admin):
    recover(client, username="admin")
    with SessionLocal() as db:
        rows = db.execute(select(SecurityRateLimit.bucket, SecurityRateLimit.key_hash)).all()
    assert {"recover_ip", "recover_ip_user", "login_ip"} <= {b for b, _ in rows}
    assert all(len(h) == 64 and set(h) <= set("0123456789abcdef") for _, h in rows)


def test_a_rolled_back_request_still_counts(client, admin, monkeypatch):
    def boom(*a):
        raise RuntimeError("stopped after counting")
    monkeypatch.setattr(security, "verify_password", boom)
    for _ in range(5):
        assert recover(client).status_code == 500
    monkeypatch.undo()
    assert recover(client).status_code == 429


def test_missing_table_fails_closed(client, admin, hashes):
    key = make_key(admin)
    hashes.clear()
    with engine.begin() as c:
        c.execute(text("ALTER TABLE security_rate_limits RENAME TO security_rate_limits_away"))
    try:
        assert recover(client, key).status_code == 500 and sign_in(client).status_code == 500 and hashes == []
    finally:
        with engine.begin() as c:
            c.execute(text("ALTER TABLE security_rate_limits_away RENAME TO security_rate_limits"))
    assert recover(client, key).status_code == 200


@pytest.mark.parametrize("ip, expected", [
    ("203.0.113.9", "203.0.113.9"), ("::ffff:203.0.113.9", "203.0.113.9"), ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"), (None, "unknown"), ("testclient", "testclient"),
])
def test_address_identity(ip, expected):
    assert throttle.client_network(ip) == expected


def test_old_counters_are_removed(client, admin, monkeypatch):
    recover(client)
    with SessionLocal() as db:
        db.execute(update(SecurityRateLimit).values(window_start=now() - timedelta(days=2)))
        db.commit()
    monkeypatch.setattr(throttle.secrets, "randbelow", lambda n: 0)
    sign_in(client)
    with SessionLocal() as db:
        assert db.scalars(select(SecurityRateLimit.bucket)).all() == ["login_ip"]


def test_login_helper_still_works(client):
    assert login(client, "admin").get("/auth/me").status_code == 200
