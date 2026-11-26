"""Gate 4: backup_db.py server mode (IMS_DATA_ROOT, Linux only) and path rules that must hold on both platforms.

The Linux cases need a POSIX system and are skipped on Windows (reported as a Gate 5 verification item). They never touch
a real server: every folder is a throwaway folder under the test's tmp_path."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backup_db.py"
POSIX = os.name != "nt"


def run(code: str, env: dict) -> subprocess.CompletedProcess:
    e = {k: v for k, v in os.environ.items() if k not in ("IMS_DATA_ROOT", "FILE_STORAGE_ROOT")} | env
    return subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(SCRIPT.parent)!r}); import backup_db as B; {code}"],
                          env=e, capture_output=True, text=True, timeout=120)


@pytest.mark.skipif(POSIX, reason="Windows rule")
def test_server_mode_is_refused_on_windows(tmp_path):
    r = run("print(B.LOCAL_DIR)", {"IMS_DATA_ROOT": str(tmp_path)})
    assert r.returncode != 0 and "Linux server only" in r.stderr


def test_checkout_mode_is_unchanged_without_ims_data_root():
    r = run("print(B.SERVER_ROOT, B.LOCAL_DIR.name, B.LOCAL_DIR.parent.name)", {})
    assert r.returncode == 0 and r.stdout.split() == ["None", "_local", "ims-ui"], r.stderr


@pytest.fixture
def data_root(tmp_path):
    root = tmp_path / "ims_data"
    for d in ("", "backups", "tmp", "uploads"):
        (root / d).mkdir(exist_ok=True)
    os.chmod(root, 0o700)
    return root


@pytest.mark.skipif(not POSIX, reason="Linux server mode; verify on Linux (Gate 5 item)")
def test_server_mode_accepts_only_the_private_data_folder(data_root):
    env = {"IMS_DATA_ROOT": str(data_root), "FILE_STORAGE_ROOT": str(data_root / "uploads")}
    r = run("print(B.LOCAL_DIR); print(B.project_output(B.LOCAL_DIR / 'backups', '--out'))", env)
    assert r.returncode == 0 and r.stdout.split() == [str(data_root), str(data_root / "backups")], r.stderr
    for bad in (data_root.parent / "elsewhere", data_root / "uploads" / "x", Path("/tmp/ims"), data_root / ".." / "x", SCRIPT.parent):
        r = run(f"B.project_output(B.Path({str(bad)!r}), '--out')", env)
        assert r.returncode != 0 and "--out" in r.stderr, bad
    r = run(f"print(B.check_files_target(B.Path({str(data_root / 'tmp' / 'restore-1')!r})))", env)
    assert r.returncode == 0


@pytest.mark.skipif(not POSIX, reason="Linux server mode; verify on Linux (Gate 5 item)")
@pytest.mark.parametrize("case", ["open-mode", "symlink", "wrong-name", "relative", "missing", "in-tmp"])
def test_server_mode_refuses_an_unsafe_data_root(data_root, tmp_path, case):
    target = str(data_root)
    if case == "open-mode":
        os.chmod(data_root, 0o755)
    elif case == "symlink":
        (tmp_path / "ims_link").symlink_to(data_root, target_is_directory=True)
        target = str(tmp_path / "ims_link")
    elif case == "wrong-name":
        other = tmp_path / "data"
        other.mkdir(mode=0o700)
        target = str(other)
    elif case == "relative":
        target = "ims_data"
    elif case == "missing":
        target = str(tmp_path / "ims_missing")
    elif case == "in-tmp":
        target = "/tmp"
    r = run("print(B.LOCAL_DIR)", {"IMS_DATA_ROOT": target})
    assert r.returncode != 0 and "IMS_DATA_ROOT" in r.stderr, (case, r.stdout, r.stderr)


@pytest.mark.skipif(not POSIX, reason="Linux server mode; verify on Linux (Gate 5 item)")
def test_server_mode_backup_file_permissions(data_root):
    r = run("p = B.LOCAL_DIR / 'backups' / 'probe.part'; p.write_bytes(b'x'); B.restrict(p); print(oct(p.stat().st_mode & 0o777))",
            {"IMS_DATA_ROOT": str(data_root)})
    assert r.stdout.strip() == "0o600", r.stderr
