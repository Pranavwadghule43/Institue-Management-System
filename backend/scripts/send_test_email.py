"""Check the Gmail SMTP settings by sending one test message (2 Dec 2026).

    .venv\\Scripts\\python scripts\\send_test_email.py --env-file C:\\Projects\\ims-local\\local.env --to you@example.com

Reads SMTP_HOST / SMTP_PORT / SMTP_USERNAME / SMTP_PASSWORD / SMTP_FROM_NAME from the env file (or the environment).
Connects with STARTTLS (required) and logs in with the Gmail App Password. Prints only the outcome: never the password.
Use a development Gmail account for testing, not the production one.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def load_env_file(path: str | None) -> None:
    if not path:
        return
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> int:
    ap = argparse.ArgumentParser(description="Send one IMS test email through the configured SMTP server")
    ap.add_argument("--env-file")
    ap.add_argument("--to", required=True)
    a = ap.parse_args()
    load_env_file(a.env_file)
    os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://unused@localhost/unused")  # not used here
    from app import mailer
    from app.config import settings
    print(f"SMTP: {settings.smtp_host}:{settings.smtp_port} as {mailer.mask(settings.smtp_username)} "
          f"(password {'set' if settings.smtp_password.get_secret_value() else 'MISSING'}), sender name "
          f"\"{settings.smtp_from_name}\"")
    try:
        mailer.send(a.to, "IMS test email", "This is a test from Updaate Computers IMS.\n\n"
                    "If you can read this, password reset emails will be delivered.", kind="test email")
    except mailer.MailError as e:
        print(f"NOT SENT: {e}.")
        return 1
    print(f"Sent to {a.to}. Check the inbox (and the spam folder).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
