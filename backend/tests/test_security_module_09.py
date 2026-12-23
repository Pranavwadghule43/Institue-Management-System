"""Module 09 - Security, on top of the email password reset (test_password_reset_email.py): sign-out is idempotent,
the reset link lasts 20 minutes, deactivated accounts get nothing, Staff email addresses stay with the Admin, and Staff
can't change roles, account limits or the Admin. Synthetic data, mail captured (never sent).
"""
from datetime import timedelta

from sqlalchemy import select, text

from app import security
from app.config import Settings, settings
from app.db import SessionLocal
from app.models import AuditLog, PasswordResetToken, UserSession
from conftest import PASSWORD, ok
from test_password_reset_email import NEW, admin_email, ask, confirm, outbox, set_email, sign_in, token_of  # noqa: F401  (fixtures)

LOGOUT, ME = "/api/v1/auth/logout", "/api/v1/auth/me"


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def audits(action):
    with SessionLocal() as db:
        return db.scalars(select(AuditLog).where(AuditLog.action == action)).all()


def test_reset_links_last_20_minutes_by_default():
    assert Settings.model_fields["password_reset_token_minutes"].default == 20
    assert settings.password_reset_token_minutes == 20


def test_sign_out_is_idempotent(client):
    token = ok(sign_in(client))["token"]
    assert client.post(LOGOUT, headers=bearer(token)).status_code == 204
    assert client.get(ME, headers=bearer(token)).status_code == 401  # the session is over on the server
    assert client.post(LOGOUT, headers=bearer(token)).status_code == 204  # again: same answer, nothing new
    assert client.post(LOGOUT).status_code == 204  # no token
    assert client.post(LOGOUT, headers=bearer("not-a-real-token")).status_code == 204  # unknown token: nothing revealed
    assert len(audits("LOGOUT")) == 1
    with SessionLocal() as db:
        assert db.scalar(select(UserSession.revoked_at).where(UserSession.id == db.scalar(select(UserSession.id).order_by(UserSession.id.desc())))) is not None


def test_sign_out_works_with_a_temporary_password_and_after_an_idle_timeout(client, admin, make_staff):
    make_staff([], username="temp.desk")
    with SessionLocal() as db:
        db.execute(text("UPDATE users SET must_change_password = true WHERE username = 'temp.desk'"))
        db.commit()
    t = ok(sign_in(client, PASSWORD, "temp.desk"))["token"]
    assert client.get("/api/v1/students", headers=bearer(t)).status_code == 403  # PASSWORD_CHANGE_REQUIRED
    assert client.post(LOGOUT, headers=bearer(t)).status_code == 204
    assert client.get(ME, headers=bearer(t)).status_code == 401
    t2 = ok(sign_in(client))["token"]
    with SessionLocal() as db:
        db.execute(text("UPDATE user_sessions SET last_activity_at = now() - interval '2 hours' WHERE revoked_at IS NULL"))
        db.commit()
    assert client.get(ME, headers=bearer(t2)).status_code == 401  # idle timeout ends it
    assert client.post(LOGOUT, headers=bearer(t2)).status_code == 204  # signing out afterwards still answers cleanly


def test_a_reset_ends_every_session_of_that_account_only(client, admin, make_staff, outbox):  # noqa: F811
    make_staff(["students.view"], username="desk.one")
    set_email("desk.one", "desk.one@example.test")
    phone, laptop = (ok(sign_in(client, PASSWORD, "desk.one"))["token"] for _ in range(2))
    admin_token = ok(sign_in(client))["token"]
    assert ask(client, "desk.one@example.test").status_code == 202
    assert confirm(client, token_of(outbox[-1])).status_code == 204
    assert client.get(ME, headers=bearer(phone)).status_code == 401 and client.get(ME, headers=bearer(laptop)).status_code == 401
    assert client.get(ME, headers=bearer(admin_token)).status_code == 200  # other accounts keep theirs
    assert sign_in(client, PASSWORD, "desk.one").status_code == 401  # the old password is gone
    assert sign_in(client, NEW, "desk.one").status_code == 200


def test_deactivated_staff_get_no_link_and_old_links_stop(client, admin, make_staff, outbox):  # noqa: F811
    make_staff(["students.view"], username="desk.two")
    set_email("desk.two", "desk.two@example.test")
    assert ask(client, "desk.two").status_code == 202 and len(outbox) == 1
    link = token_of(outbox[0])
    uid = ok(admin.get("/staff"))["items"]
    uid = next(u["id"] for u in uid if u["username"] == "desk.two")
    ok(admin.post(f"/staff/{uid}/deactivate", json={"reason": "Left the institute"}))
    r = ask(client, "desk.two")
    assert r.status_code == 202 and r.json() == security.RESET_SENT and len(outbox) == 1  # same answer, no mail
    assert confirm(client, link).json()["error"]["code"] == "RESET_LINK_INVALID"
    assert sign_in(client, PASSWORD, "desk.two").status_code in (401, 403)


def test_staff_email_addresses_stay_with_the_admin(client, admin, make_staff):
    clerk = make_staff(["students.view", "staff.manage", "permissions.manage"])  # Admin-only grants give nothing
    other = make_staff([], username="desk.three")
    uid = next(u["id"] for u in ok(admin.get("/staff"))["items"] if u["username"] == "desk.three")
    ok(admin.patch(f"/staff/{uid}", json={"email": "Desk.Three@Example.test"}))
    assert next(u for u in ok(admin.get("/staff"))["items"] if u["id"] == uid)["email"].lower() == "desk.three@example.test"
    assert clerk.get("/staff").status_code == 403
    assert clerk.get(f"/staff/{uid}").status_code == 403
    assert clerk.patch(f"/staff/{uid}", json={"email": "mine@example.test"}).status_code == 403
    assert "example.test" not in clerk.get("/directory/staff").text  # names only
    assert "example.test" not in clerk.get("/auth/me").text  # own profile only
    assert ok(other.get("/auth/me"))["username"] == "desk.three"
    assert ok(admin.patch(f"/staff/{uid}", json={"email": None}))  # the Admin can remove it again
    assert [a.after_data for a in audits("STAFF_EMAIL_CHANGED")] == [{"email": "Desk.Three@Example.test"}, {"email": None}]


def test_staff_cannot_change_roles_limits_or_the_admin(admin, make_staff):
    clerk = make_staff(["students.view"])
    me = ok(clerk.get("/auth/me"))
    admin_id = next(u["id"] for u in ok(admin.get("/staff"))["items"] if u["role"] == "Admin")
    assert clerk.put(f"/staff/{me['id']}/permissions", json={"codes": ["students.edit"]}).status_code == 403
    assert clerk.patch(f"/staff/{admin_id}", json={"full_name": "Someone else"}).status_code == 403
    assert clerk.post(f"/staff/{admin_id}/deactivate", json={"reason": "x"}).status_code == 403
    assert clerk.post(f"/staff/{admin_id}/reset-password").status_code == 403
    assert clerk.post("/staff", json={"full_name": "Extra Seat", "username": "extra.seat"}).status_code == 403


def test_old_recovery_key_routes_are_unreachable(client, admin):
    for path in ("/api/v1/auth/recovery-key", "/api/v1/auth/recover", "/api/v1/auth/recovery-key/status"):
        assert client.post(path, json={"username": "admin", "key": "AAAA", "new_password": NEW}).status_code in (404, 405)
        assert admin.post(path.removeprefix("/api/v1"), json={"current_password": PASSWORD}).status_code in (404, 405)
    from app.main import app
    paths = [getattr(r, "path", "") for r in app.routes] + [getattr(r, "path", "") for r in security.router.routes]
    assert not [p for p in paths if "recover" in p]


def test_reset_link_expires_after_its_time(client, admin_email, outbox):  # noqa: F811
    assert ask(client, "admin").status_code == 202
    token = token_of(outbox[0])
    with SessionLocal() as db:
        row = db.scalars(select(PasswordResetToken)).one()
        assert row.expires_at - row.created_at == timedelta(minutes=20)
        db.execute(text("UPDATE password_reset_tokens SET created_at = created_at - interval '21 minutes', expires_at = expires_at - interval '21 minutes'"))
        db.commit()
    assert confirm(client, token).json()["error"]["code"] == "RESET_LINK_INVALID"
    assert sign_in(client).status_code == 200  # nothing changed
