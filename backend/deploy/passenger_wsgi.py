"""Passenger (cPanel "Setup Python App") entry point for the IMS API. Gate 4, 26 Nov 2026.

Copied at Gate 5 to the app root, /home/knowit/apps/ims-api/passenger_wsgi.py (mode 600). The code of one release lives in
<app root>/current (a symlink to releases/<git sha>), the secrets in <app root>/.env (mode 600). Nothing here is secret.

Chain: Apache -> Passenger (WSGI, one request at a time per process) -> a2wsgi.ASGIMiddleware -> FastAPI.
- The app has no startup/lifespan handlers, background tasks or WebSockets, so the plain middleware is enough.
- TLS: app/db.py passes sslmode=verify-full and the CA file to libpq itself, and APP_ENV=production refuses to start
  without them. The PGSSL* defaults below are a second, independent layer for any libpq use outside the engine.
- Each Passenger process has its own small pool (DB_POOL_SIZE + DB_MAX_OVERFLOW); it is closed when the process exits.
"""
import atexit
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.join(ROOT, "current")
DATA = os.environ.get("IMS_DATA_ROOT", "/home/knowit/ims_data")

os.environ.setdefault("TMPDIR", os.path.join(DATA, "tmp"))  # multipart spools uploads > 1 MB here, never in /tmp

os.chdir(ROOT)  # pydantic-settings reads ./.env from here
if CODE not in sys.path:
    sys.path.insert(0, CODE)

from app.config import settings  # noqa: E402  (production refuses to start here on weak TLS settings)

if not settings.database_is_local:  # the second TLS layer, for any libpq connection made outside the engine
    os.environ.setdefault("PGSSLMODE", "verify-full")
    os.environ.setdefault("PGSSLROOTCERT", settings.database_tls().get("sslrootcert") or os.path.join(DATA, "certs", "supabase-ca.crt"))

from a2wsgi import ASGIMiddleware  # noqa: E402

from app.db import engine  # noqa: E402
from app.main import app  # noqa: E402

atexit.register(engine.dispose)
application = ASGIMiddleware(app)
