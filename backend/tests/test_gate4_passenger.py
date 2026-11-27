"""Gate 4: the API through the real Passenger chain shape - WSGI server -> deploy/passenger_wsgi.py -> a2wsgi -> FastAPI.

A throwaway app root under _local/tmp mirrors the cPanel layout (passenger_wsgi.py + current -> backend). The WSGI server
is single-threaded like one Passenger process. Synthetic data only; no network beyond 127.0.0.1."""
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from wsgiref.simple_server import WSGIRequestHandler, make_server

import httpx
import openpyxl
import pytest

from app.db import engine
from conftest import PASSWORD

pytest.importorskip("a2wsgi")
BACKEND = Path(__file__).resolve().parents[1]


class Quiet(WSGIRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def passenger():
    root = Path(tempfile.mkdtemp(prefix="ims-passenger-"))
    shutil.copy(BACKEND / "deploy" / "passenger_wsgi.py", root / "passenger_wsgi.py")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "current"), str(BACKEND)], check=True, capture_output=True)
    else:
        (root / "current").symlink_to(BACKEND, target_is_directory=True)
    keep = {k: os.environ.get(k) for k in ("IMS_DATA_ROOT", "PGSSLMODE", "PGSSLROOTCERT", "TMPDIR", "IMS_ENV_FILE")}
    os.environ["IMS_DATA_ROOT"] = str(root / "data")
    cwd = os.getcwd()
    spec = importlib.util.spec_from_file_location("passenger_wsgi_under_test", root / "passenger_wsgi.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    os.chdir(cwd)
    server = make_server("127.0.0.1", 0, mod.application, handler_class=Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{server.server_port}/api/v1", "module": mod}
    server.shutdown()
    for k, v in keep.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    os.rmdir(root / "current") if os.name == "nt" else (root / "current").unlink()
    shutil.rmtree(root, ignore_errors=True)


def test_startup_file_sets_safe_defaults(passenger):
    mod = passenger["module"]
    assert type(mod.application).__name__ == "ASGIMiddleware" and mod.CODE.endswith("current")
    assert "PGSSLMODE" not in os.environ  # local test database: no TLS layer forced (production: see the next test)
    engine.dispose()                      # the requests below open brand-new connections under the startup file's settings


def test_startup_file_adds_the_tls_layer_for_a_remote_database(tmp_path):
    """Run the startup file in a separate process against a remote-looking production URL: it must refuse weak TLS, and
    with verify-full + a CA file it must export PGSSLMODE=verify-full (no connection is made)."""
    ca = tmp_path / "supabase-ca.crt"
    ca.write_text("synthetic")
    root = tmp_path / "app"
    root.mkdir()
    shutil.copy(BACKEND / "deploy" / "passenger_wsgi.py", root / "passenger_wsgi.py")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "current"), str(BACKEND)], check=True, capture_output=True)
    else:
        (root / "current").symlink_to(BACKEND, target_is_directory=True)
    # The settings come from <app root>/.env only (Gate 5A T1): nothing database- or app-related in the environment.
    base = {k: v for k, v in os.environ.items()
            if not k.upper().startswith(("PG", "DATABASE", "APP_ENV", "IMS_ENV_FILE", "FRONTEND", "DATA_ENC", "PASSWORD_HASH"))
            } | {"IMS_DATA_ROOT": str(tmp_path)}
    common = ("APP_ENV=production\nFRONTEND_ORIGIN=https://ims.know-it.in\nEXPOSE_DOCS=false\nPASSWORD_HASH_N=131072\n"
              "DATA_ENC_KEY=synthetic-key\n")
    remote = "postgresql+psycopg://ims_api.example:x@db.example.invalid:5432/postgres"
    code = "import os,sys; sys.path.insert(0, sys.argv[1]); import passenger_wsgi; print(os.environ['PGSSLMODE'], os.environ['PGSSLROOTCERT'])"
    env_file = root / ".env"
    try:
        missing = subprocess.run([sys.executable, "-c", code, str(root)], env=base | {"APP_ENV": "production"},
                                 capture_output=True, text=True, timeout=120)
        assert missing.returncode != 0 and "IMS_ENV_FILE names a settings file that does not exist" in missing.stderr
        env_file.write_text(common + f"DATABASE_URL={remote}?sslmode=require\n")
        weak = subprocess.run([sys.executable, "-c", code, str(root)], env=base, capture_output=True, text=True, timeout=120)
        assert weak.returncode != 0 and "Production start refused" in weak.stderr and "verify-full" in weak.stderr
        assert ":x@" not in weak.stderr  # never the password or the full address
        env_file.write_text(common + f"DATABASE_URL={remote}?sslmode=verify-full&sslrootcert={ca}\n")
        good = subprocess.run([sys.executable, "-c", code, str(root)], capture_output=True, text=True, timeout=120, env=base)
        assert good.returncode == 0 and good.stdout.split() == ["verify-full", str(ca)], good.stderr[-800:]
    finally:
        os.rmdir(root / "current") if os.name == "nt" else (root / "current").unlink()


def test_full_request_cycle_through_a2wsgi(passenger, admin, job):
    url = passenger["url"]
    with httpx.Client(base_url=url, timeout=30) as c:
        assert c.get("/health").json()["status"] == "ok"
        assert c.get("/health/db").status_code == 200
        bad = c.post("/auth/login", json={"username": "admin", "password": "wrong-password-1"})
        assert bad.status_code == 401
        tok = c.post("/auth/login", json={"username": "admin", "password": PASSWORD}).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        assert c.get("/students", headers=h).status_code == 200
        r = c.post("/enquiries", headers=h, json={"student_name": "S", "mobile": "12"})          # validation error survives the adapter
        assert r.status_code == 422 and r.json()["error"]["field_errors"]
        assert c.get("/students/UC-NOPE", headers=h).status_code == 404
        pdf = b"%PDF-1.4 synthetic " + b"0" * 2_000_000                                          # > 1 MB: multipart spools to TMPDIR
        up = c.post(f"/service-jobs/{job['code']}/documents", headers=h, files={"file": ("pan.pdf", pdf, "application/pdf")},
                    data={"document_type": "PAN Card"})
        assert up.status_code == 201, up.text
        down = c.get(f"/service-jobs/{job['code']}/documents/{up.json()['id']}", headers=h)
        assert down.status_code == 200 and down.content == pdf                                     # FileResponse / decrypted download
        x = c.get("/reports/student-list/export.xlsx", headers=h)
        assert x.status_code == 200 and openpyxl.load_workbook(io.BytesIO(x.content))             # streamed Excel
        refused = c.post(f"/service-jobs/{job['code']}/documents", headers=h, files={"file": ("aadhaar.pdf", b"%PDF-1.4", "application/pdf")})
        assert refused.status_code == 400 and "AADHAAR" in refused.text
        assert c.post("/auth/logout", headers=h).status_code in (200, 204)
        assert c.get("/students", headers=h).status_code == 401
    assert engine.pool.checkedout() == 0  # every request gave its connection back


def test_a_server_error_does_not_leak_a_connection(passenger, admin, monkeypatch):
    from app.routers import dashboard
    monkeypatch.setattr(dashboard, "today", lambda: 1 / 0)
    with httpx.Client(base_url=passenger["url"], timeout=30) as c:
        tok = c.post("/auth/login", json={"username": "admin", "password": PASSWORD}).json()["token"]
        r = c.get("/dashboard/admin", headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 500 and "ZeroDivision" not in r.text and "Traceback" not in r.text
    assert engine.pool.checkedout() == 0
