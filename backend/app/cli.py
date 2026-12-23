"""Bootstrap commands. Idempotent; inserts only what is missing.

  python -m app.cli seed                      # permission catalog + initial expense categories
  python -m app.cli create-admin USER "Name"  # the single Admin account (password prompted, never echoed)
  python -m app.cli reset-password USER       # last resort for a forgotten password (prompted, never echoed)
  python -m app.cli set-email USER EMAIL      # where USER's "Forgot password?" link is emailed ("-" removes it)
  python -m app.cli check-production          # lists settings that would stop a production start (SEC-08)
  python -m app.cli check-database-identity   # connects once; refuses unless the login is the restricted ims_api role
"""
import getpass
import sys

from sqlalchemy import func, select

from .db import SessionLocal
from .models import ExpenseCategory, InstituteSettings, User
from .routers.admin import ensure_permission_catalog, set_account_email
from .security import MIN_PASSWORD_LENGTH, hash_password, password_problem, reset_password_console

EXPENSE_CATEGORIES = ["Rent", "Salary", "Electricity", "Internet & Phone", "Stationery", "Printer & Toner", "Maintenance", "Marketing",
                      "Refreshments", "Miscellaneous", "Other"]


# Institute identity from the receipt / bill paper templates; editable later in Settings.
INSTITUTE_DEFAULTS = {
    "name": "Updaate Computers", "tagline": "Computer Education & Digital Services", "receipt_heading": "Fee Receipt",
    "address": "Near Mhasoba Mandir, Mhasoba Chowk, Dattawadi Pune - 30", "phone": "7888280807 / 8690328080",
    "receipt_footer": "Fees once paid are non-refundable and non-transferable. Please keep this receipt for your records.",
    "service_bill_footer": "Government fees, if any, are charged at actuals. GST not applicable on these services.",
    "service_bill_account_note": "Login ID: provided separately. Password: use the secure setup or reset process; it is never printed.",
}


def seed(db) -> None:
    ensure_permission_catalog(db)
    have = {n.lower() for n in db.scalars(select(ExpenseCategory.name))}
    for name in EXPENSE_CATEGORIES:
        if name.lower() not in have:
            db.add(ExpenseCategory(name=name, is_active=True))
    s = db.get(InstituteSettings, 1) or InstituteSettings(id=1, fee_receipt_prefix="RCP", service_bill_prefix="SB")
    for k, v in INSTITUTE_DEFAULTS.items():
        if not getattr(s, k):
            setattr(s, k, v)
    db.merge(s)
    db.commit()


def create_admin(db, username: str, full_name: str, password: str) -> User:
    if db.scalar(select(func.count()).where(User.role == "ADMIN")):
        raise SystemExit("An Admin account already exists (limit is 1).")
    u = User(username=username.lower(), full_name=full_name, role="ADMIN", password_hash=hash_password(password), is_active=True, designation="Director")
    db.add(u)
    db.commit()
    return u


def main(argv: list[str]) -> None:
    with SessionLocal() as db:
        if argv[:1] == ["seed"]:
            seed(db)
            print("Seed complete.")
        elif argv[:1] == ["create-admin"] and len(argv) == 3:
            pw = getpass.getpass(f"Admin password (min {MIN_PASSWORD_LENGTH} chars): ")
            if problem := password_problem(pw, argv[1]):
                raise SystemExit(problem)
            if pw != getpass.getpass("Repeat password: "):
                raise SystemExit("Passwords must match.")
            print("Created Admin", create_admin(db, argv[1], argv[2], pw).username)
        elif argv[:1] == ["reset-password"] and len(argv) == 2:
            pw = getpass.getpass(f"New password for {argv[1]} (min {MIN_PASSWORD_LENGTH} chars): ")
            if pw != getpass.getpass("Repeat password: "):
                raise SystemExit("Passwords must match.")
            u = reset_password_console(db, argv[1], pw)
            print(f"Password changed for {u.username}. All its sessions were signed out.")
        elif argv[:1] == ["set-email"] and len(argv) == 3:
            import re
            email = None if argv[2] == "-" else argv[2].strip()
            if email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                raise SystemExit("Enter a valid email address.")
            u = db.scalars(select(User).where(User.username == argv[1].lower(), User.deleted_at.is_(None))).first()
            if u is None:
                raise SystemExit(f"No account named {argv[1]}.")
            set_account_email(db, u, email, None)
            db.commit()
            print(f"Email address of {u.username} {'set' if email else 'removed'}.")
        elif argv[:1] == ["check-production"]:
            from .config import production_problems, settings
            problems = production_problems(settings)
            print("Production settings OK." if not problems else "Fix before going live:\n- " + "\n- ".join(problems))
            raise SystemExit(1 if problems else 0)
        elif argv[:1] == ["check-database-identity"]:
            # Gate 5A T2: opens ONE connection with the API's settings and applies the production identity check to it.
            from .db import engine
            from .config import settings
            from .db_identity import DatabaseIdentityError, check_connection, connection_tls
            role = settings.db_runtime_role
            try:
                raw = engine.raw_connection()  # production: the engine's own connect check runs here
                try:
                    check_connection(raw.dbapi_connection, role)
                    remote = connection_tls(raw.dbapi_connection)["remote"]
                finally:
                    raw.close()
            except DatabaseIdentityError as e:
                print(f"REFUSED: {e}")
                raise SystemExit(1)
            except Exception as e:  # noqa: BLE001
                print(f"REFUSED: database identity check could not be completed ({type(e).__name__})")
                raise SystemExit(1)
            finally:
                engine.dispose()
            print(f"Database identity OK: restricted role {role}, no privileged attributes, memberships or ownership; "
                  + ("TLS verify-full in use (remote database)." if remote else "local database on this server (loopback / socket)."))
        else:
            print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
