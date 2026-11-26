"""Gate 2 (25 Nov 2026): backups never touch the disk in plain text, can't be overwritten or silently damaged, and a restore
only ever goes into an empty database that was explicitly marked as disposable, on a separate local server.
"live" = the suite's throwaway server; "spare" = a second throwaway server."""
import base64
import gzip
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import tracemalloc
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pgserver
import psycopg
import pytest
from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

from conftest import LOCAL_TMP, TEST_DATABASE_URL, ok

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backup_db as B  # noqa: E402

LIVE = make_url(TEST_DATABASE_URL).set(drivername="postgresql")
WINDOWS = os.name == "nt"
NAME = "ims_restore_test_gate2"


def url(u, **kw):
    return u.set(**kw).render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def spare():
    srv = pgserver.get_server(tempfile.mkdtemp(prefix="ims-spare-"), cleanup_mode="delete")
    u = make_url(srv.get_uri())
    with psycopg.connect(url(u), autocommit=True) as c:
        c.execute("CREATE ROLE other_user LOGIN SUPERUSER")
        c.execute("CREATE ROLE weak_user LOGIN CREATEROLE")
    yield u
    srv.cleanup()


@pytest.fixture(autouse=True)
def settings(monkeypatch, tmp_path):
    storage = tmp_path / "live-storage"
    storage.mkdir()
    for k in [k for k in os.environ if k.upper().startswith("PG")] + ["APP_ENV", "BACKUP_DATABASE_URL"]:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("BACKUP_ENC_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("FILE_STORAGE_ROOT", str(storage))
    return storage


@pytest.fixture
def out(tmp_path):
    return tmp_path / "backups"


@pytest.fixture
def data(admin, student, job, settings):
    """Synthetic admission, payment, job and two stored documents."""
    (settings / "2026" / "11").mkdir(parents=True)
    (settings / "2026" / "11" / "a1b2.bin").write_bytes(b"gAAAA-synthetic" * 1000)
    (settings / "plain.pdf").write_bytes(b"%PDF-1.4 synthetic")
    return settings


@pytest.fixture
def target(spare):
    """An empty database on the spare server, explicitly marked as disposable."""
    B.prepare_restore(url(spare), NAME)
    yield url(spare, database=NAME)
    with psycopg.connect(url(spare), autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {NAME} WITH (FORCE)")


def relations(u):
    with psycopg.connect(u) as c:
        return c.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'").fetchone()[0]


def refused(match, *a, **kw):
    with pytest.raises(SystemExit, match=match):
        B.restore(*a, **kw)


# ----------------------------------------------------------------- backup


def test_backup_verify_restore_round_trip(data, out, target, tmp_path, capsys):
    f = B.backup(out)
    assert B.NAME.fullmatch(f.name) and [p.name for p in out.iterdir()] == [f.name]
    B.verify(f)
    assert "2 documents" in capsys.readouterr().out
    files_to = tmp_path / "restored-files"
    B.restore(f, target, files_to, NAME)
    assert "row counts match" in capsys.readouterr().out
    assert (files_to / "2026" / "11" / "a1b2.bin").read_bytes() == b"gAAAA-synthetic" * 1000
    assert (files_to / "plain.pdf").read_bytes() == b"%PDF-1.4 synthetic"
    with psycopg.connect(url(LIVE)) as a, psycopg.connect(target) as b:
        for (t,) in a.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall():
            q = f"SELECT count(*), md5(string_agg(x::text, '|' ORDER BY x::text)) FROM public.{t} x"
            assert a.execute(q).fetchone() == b.execute(q).fetchone(), t
        for q in ("SELECT count(*) FROM pg_constraint WHERE connamespace = 'public'::regnamespace", "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public'",
                  "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal", "SELECT count(*) FROM pg_policies",
                  "SELECT count(*) FROM pg_class WHERE relrowsecurity"):
            assert a.execute(q).fetchone() == b.execute(q).fetchone(), q
        b.execute("INSERT INTO customers (customer_code, full_name, mobile) VALUES ('CU-X', 'S', '9')")  # identity sequences carried over


def test_policies_and_roles_come_back_without_login(data, out, target, spare):
    with psycopg.connect(url(LIVE), autocommit=True) as c:
        c.execute("DROP ROLE IF EXISTS gate2_policy_role")
        c.execute("CREATE ROLE gate2_policy_role LOGIN")
        c.execute("CREATE POLICY gate2_p ON customers FOR SELECT TO gate2_policy_role USING (true)")
    try:
        B.restore(B.backup(out), target, None, NAME)
        with psycopg.connect(target) as c:
            assert c.execute("SELECT count(*) FROM pg_policies WHERE policyname = 'gate2_p'").fetchone()[0] == 1
            assert c.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname = 'gate2_policy_role'").fetchone()[0] is False
    finally:
        with psycopg.connect(url(LIVE), autocommit=True) as c:
            c.execute("DROP POLICY gate2_p ON customers; DROP ROLE gate2_policy_role")


def test_no_plain_text_and_no_temporary_files(data, out, target, monkeypatch):
    def never(*a, **k):
        raise AssertionError("temporary file used")
    for n in ("TemporaryDirectory", "NamedTemporaryFile", "TemporaryFile", "mkdtemp", "mkstemp", "SpooledTemporaryFile"):
        monkeypatch.setattr(tempfile, n, never)
    opened, real = [], open

    def spy(path, mode="r", *a, **k):
        if any(x in mode for x in "wxa+"):
            opened.append(str(path))
        return real(path, mode, *a, **k)
    monkeypatch.setattr("builtins.open", spy)
    f = B.backup(out)
    B.verify(f)
    B.restore(f, target, None, NAME)
    assert opened == []  # the backup itself goes through os.open(O_EXCL)
    raw = f.read_bytes()
    assert b"PGDMP" not in raw and b"Aarav" not in raw and b"%PDF" not in raw and raw.startswith(B.MAGIC)


def test_source_has_no_temporary_file_use():
    src = Path(B.__file__).read_text(encoding="utf-8")
    assert "import tempfile" not in src and "--file" not in src.replace("--files-to", "")


def test_default_folder_is_inside_the_project():
    assert B.LOCAL_DIR.name == "_local" and B.LOCAL_DIR == LOCAL_TMP.parent
    root = B.LOCAL_DIR.parent
    inside = subprocess.run(["git", "check-ignore", "-q", "--no-index", "_local/backups/x.imsbak"], cwd=root, capture_output=True)
    assert inside.returncode in (0, 128)  # ignored (128: not a git checkout)


def test_many_backups_at_once_never_collide(data, out):
    with ThreadPoolExecutor(3) as pool:
        files = list(pool.map(lambda _: B.backup(out), range(3)))
    assert len({f.name for f in files}) == 3 == len(list(out.glob("*.imsbak"))) and not list(out.glob(".*"))


def test_an_existing_backup_is_never_overwritten(data, out, monkeypatch):
    monkeypatch.setattr(B.secrets, "token_hex", lambda n: "deadbeef")

    class Frozen(B.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 25, 10, 0, 0, tzinfo=tz)
    monkeypatch.setattr(B, "datetime", Frozen)
    first = B.backup(out)
    before = first.read_bytes()
    with pytest.raises(SystemExit, match="Refusing to overwrite"):
        B.backup(out)
    assert first.read_bytes() == before and [p.name for p in out.iterdir()] == [first.name]


@pytest.mark.parametrize("breakage", ["dump", "verify", "document", "interrupt"])
def test_a_failed_backup_leaves_nothing(data, out, monkeypatch, breakage):
    if breakage == "dump":
        monkeypatch.setattr(B.Tool, "finish", lambda self: sys.exit("pg_dump failed"))
    elif breakage == "verify":
        monkeypatch.setattr(B, "check_content", lambda p: sys.exit("damaged"))
    elif breakage == "document":
        def gone(path):
            raise FileNotFoundError(path)
        monkeypatch.setattr(B, "_file_chunks", gone)
    else:
        def ctrl_c(path):
            raise KeyboardInterrupt
            yield
        monkeypatch.setattr(B, "_file_chunks", ctrl_c)
    with pytest.raises((SystemExit, FileNotFoundError, KeyboardInterrupt)):
        B.backup(out)
    assert list(out.iterdir()) == []


def test_pg_dump_failure_is_reported_without_the_password(data, out, monkeypatch):
    real = B.Tool

    def bad(cmd, password):
        return real(cmd[:1] + ["--no-such-option"] + cmd[1:], password)
    monkeypatch.setattr(B, "Tool", bad)
    with pytest.raises(SystemExit, match="pg_dump failed"):
        B.backup(out)
    assert list(out.iterdir()) == []


def test_a_role_that_would_miss_rows_is_refused(data, out, monkeypatch):
    with psycopg.connect(url(LIVE), autocommit=True) as c:
        c.execute("DROP ROLE IF EXISTS gate2_limited")
        c.execute("CREATE ROLE gate2_limited LOGIN")
        c.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO gate2_limited")
        c.execute("ALTER TABLE customers ENABLE ROW LEVEL SECURITY")
    try:
        monkeypatch.setenv("BACKUP_DATABASE_URL", url(LIVE, username="gate2_limited"))
        with pytest.raises(SystemExit, match="can't read every row"):
            B.backup(out)
        assert list(out.iterdir()) == []
    finally:
        with psycopg.connect(url(LIVE), autocommit=True) as c:
            c.execute("DROP OWNED BY gate2_limited; DROP ROLE gate2_limited")
            if not os.environ.get("IMS_TEST_API_ROLE"):
                c.execute("ALTER TABLE customers DISABLE ROW LEVEL SECURITY")


def test_documents_folder_rules(data, out, monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="documents folder"):
        B.backup(data / "inside")
    with pytest.raises(SystemExit, match="documents folder"):
        B.backup(data.parent)
    monkeypatch.setenv("FILE_STORAGE_ROOT", str(tmp_path / "nowhere"))
    with pytest.raises(SystemExit, match="--no-documents"):
        B.backup(out)
    monkeypatch.delenv("FILE_STORAGE_ROOT")
    assert B.backup(out, with_documents=False).exists()


@pytest.mark.parametrize("key, message", [(None, "Set BACKUP_ENC_KEY"), ("short", "not a valid key")])
def test_keys_are_checked_first(out, monkeypatch, key, message):
    monkeypatch.delenv("BACKUP_ENC_KEY") if key is None else monkeypatch.setenv("BACKUP_ENC_KEY", key)
    with pytest.raises(SystemExit, match=message):
        B.backup(out)
    monkeypatch.setenv("BACKUP_ENC_KEY", os.environ["DATA_ENC_KEY"])
    with pytest.raises(SystemExit, match="different from DATA_ENC_KEY"):
        B.backup(out)
    assert not out.exists()


def test_child_programs_never_see_keys_or_redirections(monkeypatch):
    seen = {}

    class Fake:
        stdin, stdout, stderr = None, io.BytesIO(), io.BytesIO()

        def __init__(self, cmd, env=None, **k):
            seen.update(env)
    monkeypatch.setattr(B.subprocess, "Popen", Fake)
    for k in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS", "WHATSAPP_APP_SECRET", "WHATSAPP_ACCESS_TOKEN", "BACKUP_DATABASE_URL"):
        monkeypatch.setenv(k, "x")
    B.Tool(["pg_dump"], "pw")
    assert seen["PGPASSWORD"] == "pw"
    assert not [k for k in seen if k != "PGPASSWORD" and (k.startswith("PG") or k.endswith(("_KEY", "DATABASE_URL", "_SECRET", "_TOKEN")))]


def test_passwords_stay_off_the_command_line():
    for u in ("postgresql+psycopg://u:s3cret@h:5432/d?sslmode=require", "postgresql://u@h:5432/d?password=s3cret&sslmode=require"):
        clean, password = B.libpq_url(u)
        assert password == "s3cret" and "s3cret" not in clean and "sslmode=require" in clean


def test_memory_stays_bounded(out, data, monkeypatch, tmp_path):
    (data / "big.bin").write_bytes(os.urandom(1024 * 1024) * 96)
    tracemalloc.start()
    f = B.backup(out)
    B.verify(f)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert f.stat().st_size > 96 * 1024 * 1024 and peak < 24 * 1024 * 1024, peak


@pytest.mark.skipif(not WINDOWS, reason="Windows permissions")
def test_windows_permissions_are_restricted(data, out):
    f = B.backup(out)
    for p in (out, f):
        listing = subprocess.run(["icacls", str(p)], capture_output=True, text=True).stdout
        assert "Everyone" not in listing and "BUILTIN\\Users" not in listing and "Authenticated Users" not in listing and "(I)" not in listing, listing


# ----------------------------------------------------------------- integrity


def frames(raw):
    head, rest, out = raw[:24], raw[24:], []
    while rest:
        n = int.from_bytes(rest[1:5], "big") + 5
        out.append(rest[:n])
        rest = rest[n:]
    return head, out


DAMAGE = {
    "flipped byte": lambda r: r[:len(r) // 2] + bytes([r[len(r) // 2] ^ 1]) + r[len(r) // 2 + 1:],
    "flipped salt": lambda r: r[:10] + bytes([r[10] ^ 1]) + r[11:],
    "cut off": lambda r: r[:-100],
    "cut off at a frame": lambda r: frames(r)[0] + b"".join(frames(r)[1][:-1]),
    "only a header": lambda r: r[:24],
    "frames swapped": lambda r: frames(r)[0] + b"".join([frames(r)[1][1], frames(r)[1][0]] + frames(r)[1][2:]),
    "frame repeated": lambda r: frames(r)[0] + b"".join(frames(r)[1][:1] + frames(r)[1]),
    "frame removed": lambda r: frames(r)[0] + b"".join(frames(r)[1][1:]),
    "early end": lambda r: frames(r)[0] + b"\x01" + frames(r)[1][0][1:],
    "extra bytes": lambda r: r + b"x",
    "not a backup": lambda r: b"PGDMP" + r,
    "empty": lambda r: b"",
}


@pytest.fixture(scope="module")
def sealed(tmp_path_factory):
    """A multi-frame container, built without a database."""
    key = Fernet.generate_key().decode()
    f = tmp_path_factory.mktemp("sealed") / "ims-backup-20261125-100000Z-00000000.imsbak"
    with pytest.MonkeyPatch.context() as m:
        m.setenv("BACKUP_ENC_KEY", key)
        with open(f, "wb") as fh:
            w = B.BackupWriter(fh)
            w.entry(B.DATABASE, [os.urandom(B.FRAME)] * 3)
            w.entry("files/a.bin", [b"abc"])
            w.close({"version": 2, "source": None, "tables": {}, "roles": []})
    return f.read_bytes(), key


@pytest.mark.parametrize("kind", DAMAGE)
def test_damage_is_always_found(sealed, tmp_path, monkeypatch, kind):
    raw, key = sealed
    monkeypatch.setenv("BACKUP_ENC_KEY", key)
    good = tmp_path / "good"
    good.write_bytes(raw)
    assert len(B.read_backup(good)["entries"]) == 2 and len(frames(raw)[1]) >= 4
    bad = tmp_path / "bad"
    bad.write_bytes(DAMAGE[kind](raw))
    with pytest.raises(B.DamagedBackup):
        B.read_backup(bad)


def test_wrong_key(sealed, tmp_path):
    (tmp_path / "f").write_bytes(sealed[0])
    with pytest.raises(SystemExit, match="wrong BACKUP_ENC_KEY"):
        B.verify(tmp_path / "f")


def test_a_damaged_backup_changes_no_database_and_no_files(data, out, target, tmp_path):
    f = B.backup(out)
    raw = f.read_bytes()
    f.write_bytes(raw[:-2000] + bytes([raw[-2000] ^ 1]) + raw[-1999:])  # damage AFTER the dump, in the documents / manifest
    refused("can't be used", f, target, tmp_path / "files", NAME)
    assert relations(target) == 0 and not (tmp_path / "files").exists()


def rewrite(f, change):
    """The same backup with another manifest or dump, sealed again with the right key."""
    parts = []
    manifest = B.read_backup(f, lambda n: parts.append if n == B.DATABASE else None)
    dump, manifest = change(gzip.decompress(b"".join(parts)), manifest)
    with open(f.with_name("changed.imsbak"), "wb") as fh:
        w = B.BackupWriter(fh)
        w.entry(B.DATABASE, B.compressed([dump]))
        w.close({k: v for k, v in manifest.items() if k != "entries"})
    return f.with_name("changed.imsbak")


@pytest.mark.parametrize("change, message", [
    (lambda d, m: (d[:len(d) // 2], m), "not complete"),
    (lambda d, m: (d.replace(b"-- PostgreSQL database dump complete", b""), m), "not complete"),
    (lambda d, m: (d, m | {"tables": m["tables"] | {"students": 99}}), "expected rows .students"),
    (lambda d, m: (d, m | {"tables": {k: v for k, v in m["tables"].items() if k != "students"}}), "expected rows .students"),
], ids=["cut", "no end", "rows", "table"])
def test_an_incomplete_dump_is_found_even_when_sealed_correctly(data, out, change, message):
    f = rewrite(B.backup(out), change)
    with pytest.raises(SystemExit, match=message):
        B.verify(f)


def test_special_characters_survive(data, out, target, admin):
    nasty = "Tab\there, newline\nCR\r\nCtrl-Z\x1a backslash\\. quote' \"x\" \\N देवनागरी ₹ %s {}\n\\.\nCOPY public.students (id) FROM stdin;"
    with psycopg.connect(url(LIVE), autocommit=True) as c:
        c.execute("INSERT INTO customers (customer_code, full_name, mobile, address) VALUES ('CU-N', 'N', '9', %s), ('CU-M', 'M', '9', NULL), ('CU-E', 'E', '9', '')", (nasty,))
        c.execute("CREATE FUNCTION gate2_crlf() RETURNS text LANGUAGE sql AS E'SELECT 1::text;\\r\\n -- second\\n'")
        src = c.execute("SELECT prosrc FROM pg_proc WHERE proname = 'gate2_crlf'").fetchone()
    try:
        B.restore(B.backup(out), target, None, NAME)
        with psycopg.connect(target) as c:
            got = dict(c.execute("SELECT customer_code, address FROM customers WHERE customer_code IN ('CU-N', 'CU-M', 'CU-E')").fetchall())
            assert got == {"CU-N": nasty, "CU-M": None, "CU-E": ""}
            assert c.execute("SELECT prosrc FROM pg_proc WHERE proname = 'gate2_crlf'").fetchone() == src
    finally:
        with psycopg.connect(url(LIVE), autocommit=True) as c:
            c.execute("DROP FUNCTION gate2_crlf()")


@pytest.mark.parametrize("extra", [-1, 0, 1, 2 * 1024 * 1024, 9 * 1024 * 1024 + 5])
@pytest.mark.parametrize("step", [1, 4096, 10**9])
def test_very_compressible_dumps_are_read_to_the_end(extra, step):
    head, row, tail = b"SELECT 1;\nCOPY public.t (a) FROM stdin;\n", b"a" * (B.FRAME + extra), b"\n\\.\n-- PostgreSQL database dump complete\n"
    z, got = b"".join(B.compressed([head + row + tail])), []
    r = B.SqlReader(rows=got.append)
    for i in range(0, len(z), step):
        r.feed(z[i:i + step])
    r.close()
    assert r.counts == {"t": 1} and b"".join(got) == row + b"\n"


@pytest.mark.parametrize("size", [1, 2, 3, 7, 1000])
def test_newlines_are_undone_exactly_at_every_boundary(size):
    text = b"--\n-- dump\nbody\r\nx\ry\n\n\r\r\n"
    windows = text.replace(b"\n", b"\r\n")
    for raw in (windows, text):
        assert b"".join(B.unix_newlines(raw[i:i + size] for i in range(0, len(raw), size))) == text


def make_v1(path, data_bytes, files=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("database.dump", data_bytes)
        for n, b in files:
            z.writestr(n, b)
    path.write_bytes(B.MAGIC_V1 + Fernet(os.environ["BACKUP_ENC_KEY"]).encrypt(buf.getvalue()))
    return path


def dump_bytes():
    return subprocess.run([B.tool("pg_dump"), "--format=custom", url(LIVE)], capture_output=True, check=True).stdout


def test_old_format_backups_can_still_be_verified_and_restored(data, target, tmp_path, capsys):
    f = make_v1(tmp_path / "ims-backup-20261101-010101.imsbak", dump_bytes(), [("files/x/y.bin", b"old")])
    B.verify(f)
    B.restore(f, target, tmp_path / "files", NAME)
    assert (tmp_path / "files" / "x" / "y.bin").read_bytes() == b"old" and "old backup format" in capsys.readouterr().out
    assert relations(target) > 100
    assert not list((B.LOCAL_DIR / "tmp").glob("ims-restore-*"))  # the old format's temporary file is gone


@pytest.mark.parametrize("where", ["ok", "pg_restore", "interrupt"])
def test_the_old_formats_temporary_file_is_private_and_always_removed(data, target, tmp_path, monkeypatch, where):
    f = make_v1(tmp_path / "ims-backup-20261101-010101.imsbak", dump_bytes())
    seen = []

    def watch(self):
        folder, = (B.LOCAL_DIR / "tmp").glob("ims-restore-*")
        assert (folder / "database.dump").read_bytes().startswith(b"PGDMP")
        if WINDOWS:
            for p in (folder, folder / "database.dump"):
                listing = subprocess.run(["icacls", str(p)], capture_output=True, text=True).stdout
                assert "Everyone" not in listing and "BUILTIN\\Users" not in listing and "Authenticated Users" not in listing, listing
        seen.append(folder)
        if where == "pg_restore":
            sys.exit("pg_restore failed")
        if where == "interrupt":
            raise KeyboardInterrupt
        self._p.wait()
    monkeypatch.setattr(B.Tool, "finish", watch)
    if where == "ok":
        B.restore(f, target, None, NAME)
    else:
        with pytest.raises((SystemExit, KeyboardInterrupt)):
            B.restore(f, target, None, NAME)
    assert seen and not seen[0].exists()


# ----------------------------------------------------------------- restore: refused destinations


@pytest.fixture
def fake_backup(sealed, tmp_path, monkeypatch):
    monkeypatch.setenv("BACKUP_ENC_KEY", sealed[1])
    f = tmp_path / "ims-backup-20261125-100000Z-00000000.imsbak"
    f.write_bytes(sealed[0])
    return f


@pytest.fixture
def no_connection(monkeypatch):
    def never(*a, **k):
        raise AssertionError("connected to a refused destination")
    monkeypatch.setattr(psycopg, "connect", never)


OK_DB = "ims_restore_test_x"


@pytest.mark.parametrize("bad", [
    # other host names for a remote / hosted server
    f"postgresql://postgres@db.example.supabase.co:5432/{OK_DB}", f"postgresql://postgres.ref@aws-0-ap-south-1.pooler.supabase.com:5432/{OK_DB}",
    f"postgresql://postgres.ref@aws-0-ap-south-1.pooler.supabase.com:6543/{OK_DB}", f"postgresql+psycopg://ims_api.ref@x.pooler.supabase.com:5432/{OK_DB}",
    f"postgresql://postgres@192.168.1.10:5432/{OK_DB}", f"postgresql://postgres@0.0.0.0:5432/{OK_DB}", f"postgresql://postgres@[2001:db8::1]:5432/{OK_DB}",
    f"postgresql://postgres@127.0.0.1.nip.io:5432/{OK_DB}", f"postgresql://postgres@localhost.example.com:5432/{OK_DB}", f"postgresql://postgres@localhost.:5432/{OK_DB}",
    f"postgresql://postgres@127.0.0.2:5432/{OK_DB}", f"postgresql://postgres@2130706433:5432/{OK_DB}", f"postgresql://127.0.0.1@db.example.com:5432/{OK_DB}",
    f"postgresql://postgres@%64b.example.com:5432/{OK_DB}", f"postgresql://postgres@{socket.gethostname()}:5432/{OK_DB}",
    # connection modes: options, services, sockets, host lists, keyword strings, defaults
    f"postgresql://postgres@127.0.0.1:5432/{OK_DB}?host=db.example.supabase.co", f"postgresql://postgres@127.0.0.1:5432/{OK_DB}?hostaddr=203.0.113.5",
    f"postgresql://postgres@127.0.0.1:5432/{OK_DB}?service=live", f"postgresql://postgres@127.0.0.1:5432/{OK_DB}?dbname=postgres",
    f"postgresql://postgres@127.0.0.1:5432/{OK_DB}?options=-csearch_path%3Dx", f"postgresql://postgres@127.0.0.1:5432/{OK_DB}?sslmode=require",
    f"postgresql://postgres@127.0.0.1:5432/{OK_DB}?", f"postgresql://postgres@127.0.0.1:5432/{OK_DB}#x",
    f"postgresql://postgres@127.0.0.1:5432,db.example.com:5432/{OK_DB}", f"postgresql://postgres@127.0.0.1,db.example.com:5432/{OK_DB}",
    f"postgresql://postgres@/{OK_DB}?host=/var/run/postgresql", f"postgresql:///{OK_DB}", f"postgresql://%2Fvar%2Frun/{OK_DB}",
    f"host=127.0.0.1 port=5432 user=postgres dbname={OK_DB}", "service=live", "", "ims_restore_test_x",
    f"mysql+pymysql://root@127.0.0.1:3306/{OK_DB}", f"postgresql://127.0.0.1:5432/{OK_DB}", f"postgresql://postgres@127.0.0.1/{OK_DB}",
    # database names that are not disposable test databases
    "postgresql://postgres@127.0.0.1:5432/postgres", "postgresql://postgres@127.0.0.1:5432/ims", "postgresql://postgres@127.0.0.1:5432/",
    "postgresql://postgres@127.0.0.1:5432/ims_restore_test_", "postgresql://postgres@127.0.0.1:5432/ims_restore_test_X", "postgresql://postgres@127.0.0.1:5432/my_ims_restore_test_x",
    "postgresql://postgres@127.0.0.1:5432/ims_restore_test_x%20", "postgresql://postgres@127.0.0.1:5432/ims_restore_test_x/../postgres",
])
def test_unsafe_addresses_are_refused_before_any_connection(fake_backup, no_connection, bad):
    for confirm in (OK_DB, "postgres", ""):
        refused("Restore refused", fake_backup, bad, None, confirm)


@pytest.mark.parametrize("confirm", [None, "", "yes", "ims_restore_test_y", OK_DB.upper()])
def test_the_name_must_be_confirmed(fake_backup, no_connection, confirm):
    refused("--confirm-disposable", fake_backup, f"postgresql://postgres@127.0.0.1:5432/{OK_DB}", None, confirm)


@pytest.mark.parametrize("env", ["production", "PRODUCTION", " prod "])
def test_refused_in_production(fake_backup, no_connection, monkeypatch, env):
    monkeypatch.setenv("APP_ENV", env)
    refused("APP_ENV", fake_backup, f"postgresql://postgres@127.0.0.1:5432/{OK_DB}", None, OK_DB)
    with pytest.raises(SystemExit, match="APP_ENV"):
        B.prepare_restore("postgresql://postgres@127.0.0.1:5432/postgres", OK_DB)


def test_command_line_needs_the_confirmation(fake_backup):
    with pytest.raises(SystemExit):
        B.main(["restore", str(fake_backup), "--to-url", f"postgresql://postgres@127.0.0.1:5432/{OK_DB}"])


@pytest.fixture
def on_live_server():
    """The worst case: someone created a correctly named, marked and empty database on the LIVE server."""
    with psycopg.connect(url(LIVE), autocommit=True) as c:
        c.execute(f"CREATE DATABASE {NAME}")
        c.execute(f"COMMENT ON DATABASE {NAME} IS '{B.DISPOSABLE_MARK}'")
        c.execute("CREATE ROLE gate2_other LOGIN SUPERUSER")
    yield
    with psycopg.connect(url(LIVE), autocommit=True) as c:
        c.execute(f"DROP DATABASE {NAME} WITH (FORCE)")
        c.execute("DROP ROLE gate2_other")


def test_live_server_is_recognised_whatever_address_or_user_is_used(data, out, on_live_server, monkeypatch, tmp_path):
    f = B.backup(out)
    listener = socket.create_server(("127.0.0.1", 0))  # a tunnel / pooler: another port that leads to the live server
    threading.Thread(target=_forward, args=(listener, LIVE.host, LIVE.port), daemon=True).start()
    for setup in ("DATABASE_URL set", "DATABASE_URL unset", "DATABASE_URL other user"):
        if setup == "DATABASE_URL unset":
            monkeypatch.delenv("DATABASE_URL")  # the backup itself knows where it came from
        elif setup == "DATABASE_URL other user":
            monkeypatch.setenv("DATABASE_URL", url(LIVE, username="gate2_other"))
        for kw in ({}, {"host": "localhost"}, {"username": "gate2_other"}, {"port": listener.getsockname()[1]}, {"host": "localhost", "username": "gate2_other", "password": "x"}):
            refused("same PostgreSQL server", f, url(LIVE, database=NAME, **kw), None, NAME)
    listener.close()
    assert relations(url(LIVE, database=NAME)) == 0


def _forward(listener, host, port):
    def pump(a, b):
        try:
            while d := a.recv(65536):
                b.sendall(d)
        except OSError:
            pass
        finally:
            b.close()
    while True:
        try:
            a, _ = listener.accept()
        except OSError:
            return
        b = socket.create_connection((host, port))
        for x, y in ((a, b), (b, a)):
            threading.Thread(target=pump, args=(x, y), daemon=True).start()


def test_prepare_refuses_the_live_server_and_existing_databases(spare, target, monkeypatch):
    with pytest.raises(SystemExit, match="same PostgreSQL server"):
        B.prepare_restore(url(LIVE), "ims_restore_test_new")
    with pytest.raises(SystemExit, match="already exists"):
        B.prepare_restore(url(spare), NAME)
    for bad in ("postgres", "ims", "ims_restore_test_", "ims_restore_test_x; DROP DATABASE postgres"):
        with pytest.raises(SystemExit, match="name must be"):
            B.prepare_restore(url(spare), bad)
    with pytest.raises(SystemExit, match="on this computer"):
        B.prepare_restore("postgresql://postgres@db.example.com:5432/postgres", "ims_restore_test_new")


def test_an_unreachable_live_database_stops_the_restore(data, out, target, monkeypatch):
    f = B.backup(out)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        monkeypatch.setenv("DATABASE_URL", url(LIVE, port=s.getsockname()[1]))
        refused("can't be reached", f, target, None, NAME)
    assert relations(target) == 0


def test_an_unknown_source_is_refused(data, target, monkeypatch, tmp_path):
    f = make_v1(tmp_path / "ims-backup-20261101-010101.imsbak", dump_bytes())
    monkeypatch.delenv("DATABASE_URL")
    refused("unknown which server", f, target, None, NAME)
    assert relations(target) == 0


def test_hosted_platforms_are_refused(data, out, target, spare):
    f = B.backup(out)
    with psycopg.connect(url(spare), autocommit=True) as c:
        c.execute("CREATE ROLE supabase_admin NOLOGIN")
    try:
        refused("hosted or pooled platform", f, target, None, NAME)
    finally:
        with psycopg.connect(url(spare), autocommit=True) as c:
            c.execute("DROP ROLE supabase_admin")
    assert relations(target) == 0


def test_a_backup_from_a_server_that_hides_its_identity_is_made_but_not_restored(data, out, target, monkeypatch, capsys):
    with psycopg.connect(url(LIVE), autocommit=True) as c:
        c.execute("DROP ROLE IF EXISTS gate2_backup")
        c.execute("CREATE ROLE gate2_backup LOGIN BYPASSRLS; GRANT pg_read_all_data TO gate2_backup; REVOKE EXECUTE ON FUNCTION pg_control_system() FROM PUBLIC")
    try:
        monkeypatch.setenv("BACKUP_DATABASE_URL", url(LIVE, username="gate2_backup"))
        f = B.backup(out)
        assert "can't read the server's identity" in capsys.readouterr().out
        B.verify(f)
        for k in ("BACKUP_DATABASE_URL", "DATABASE_URL"):
            monkeypatch.delenv(k)
        refused("unknown which server", f, target, None, NAME)
        assert relations(target) == 0
    finally:
        with psycopg.connect(url(LIVE), autocommit=True) as c:
            c.execute("GRANT EXECUTE ON FUNCTION pg_control_system() TO PUBLIC; DROP ROLE gate2_backup")


@pytest.mark.parametrize("mark", ["NULL", "'disposable'", "'PRODUCTION'"])
def test_an_unmarked_database_is_refused(data, out, target, mark):
    f = B.backup(out)
    with psycopg.connect(target, autocommit=True) as c:
        c.execute(f"COMMENT ON DATABASE {NAME} IS {mark}")
    refused("not marked", f, target, None, NAME)
    assert relations(target) == 0


POPULATED = ["CREATE TABLE students (id int)", "CREATE VIEW v AS SELECT 1 AS x", "CREATE SEQUENCE s", "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
             "CREATE TYPE mood AS ENUM ('a')", "CREATE SCHEMA other", "CREATE SCHEMA auth; CREATE TABLE auth.users (id int)", "SELECT lo_create(0)", "CREATE EXTENSION hstore"]


def test_populated_databases_are_refused(data, out, target, spare):
    f = B.backup(out)
    for sql in POPULATED:
        with psycopg.connect(target, autocommit=True) as c:
            try:
                c.execute(sql)
            except psycopg.errors.FeatureNotSupported:  # extension not shipped with this PostgreSQL
                continue
            except psycopg.errors.UndefinedFile:
                continue
        refused("not empty", f, target, None, NAME)
        with psycopg.connect(url(spare), autocommit=True) as c:
            c.execute(f"DROP DATABASE {NAME} WITH (FORCE)")
        B.prepare_restore(url(spare), NAME)


def test_a_restored_database_can_not_be_restored_over(data, out, target):
    f = B.backup(out)
    B.restore(f, target, None, NAME)
    refused("not empty", f, target, None, NAME)


def test_other_local_users_follow_the_same_rules(data, out, target, spare):
    f = B.backup(out)
    with psycopg.connect(target, autocommit=True) as c:
        c.execute("CREATE TABLE t (id int)")
    refused("not empty", f, url(spare, database=NAME, username="other_user"), None, NAME)
    refused("connection|failed|refused", f, url(spare, database=NAME, username="no_such_user"), None, NAME)


def test_environment_can_not_redirect_a_restore(data, out, target, on_live_server, monkeypatch, tmp_path):
    f = B.backup(out)
    service = tmp_path / "pg_service.conf"
    service.write_text(f"[live]\nhost={LIVE.host}\nport={LIVE.port}\ndbname={LIVE.database}\nuser={LIVE.username}\n")
    for k, v in {"PGHOST": LIVE.host, "PGHOSTADDR": "127.0.0.1", "PGPORT": str(LIVE.port), "PGDATABASE": LIVE.database, "PGSERVICE": "live",
                 "PGSERVICEFILE": str(service), "PGUSER": "postgres", "PGOPTIONS": "-c default_transaction_read_only=on"}.items():
        monkeypatch.setenv(k, v)
    before = relations(url(LIVE))
    B.restore(f, target, None, NAME)
    assert relations(target) > 100 and relations(url(LIVE)) == before and relations(url(LIVE, database=NAME)) == 0


def test_a_failing_restore_is_rolled_back_and_its_files_removed(data, out, target, spare, tmp_path):
    f = B.backup(out)
    refused("rolled back", f, url(spare, database=NAME, username="weak_user"), tmp_path / "files", NAME)
    assert relations(target) == 0 and not (tmp_path / "files").exists()


def test_row_counts_are_compared_after_the_restore(data, out, target, tmp_path, monkeypatch):
    f = B.backup(out)
    real = B.check_content

    def lie(path):
        manifest, n = real(path)
        manifest["tables"]["students"] += 1
        return manifest, n
    monkeypatch.setattr(B, "check_content", lie)
    refused("Restore check failed: students", f, target, tmp_path / "files", NAME)
    assert not (tmp_path / "files").exists()


# ----------------------------------------------------------------- restore: document folders


def bad_folders(storage, tmp_path):
    root = B.project_root()
    yield from [storage, storage / "sub", storage.parent, tmp_path / "x" / ".." / "live-storage" / "new"]          # live storage, inside, around, traversal
    yield from [root, root / "backend" / "storage", root / "backend" / "storage" / "new", B.LOCAL_DIR, B.LOCAL_DIR / "tmp", B.LOCAL_DIR / "backups" / "x"]
    yield from [Path(B.__file__).resolve().parents[1] / "storage", Path.home() / "x", Path("x"), B.LOCAL_DIR / "tmp" / ".." / "x"]
    if WINDOWS:
        yield Path(str(storage).upper())
        yield from [Path(r"C:\Windows\Temp\ims"), Path(r"\\localhost\D$\ims"), Path(r"\\?\D:\ims"), Path("\\\\.\\D:\\ims"), Path("\\\\?\\" + str(storage))]


def test_live_and_outside_folders_are_refused(fake_backup, no_connection, settings, tmp_path):
    for bad in bad_folders(settings, tmp_path):
        refused("Restore refused", fake_backup, f"postgresql://postgres@127.0.0.1:5432/{OK_DB}", bad, OK_DB)


def test_links_to_live_storage_are_refused(fake_backup, no_connection, settings, tmp_path):
    link = tmp_path / "link"
    if WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(settings)], check=True, capture_output=True)
    else:
        link.symlink_to(settings)
    for bad in (link, link / "new"):
        refused("live documents folder|link, junction or other redirect", fake_backup, f"postgresql://postgres@127.0.0.1:5432/{OK_DB}", bad, OK_DB)


def test_storage_named_in_an_env_file_is_protected(monkeypatch, tmp_path, settings):
    project = tmp_path / "project"
    (project / "backend").mkdir(parents=True)
    (project / "backend" / ".env").write_text(f"X=1\nFILE_STORAGE_ROOT=\"{tmp_path / 'other-live'}\"\n")
    monkeypatch.setattr(B, "project_root", lambda: project)
    with pytest.raises(SystemExit, match="live documents folder"):
        B.check_files_target(tmp_path / "other-live" / "x")


def test_only_new_or_empty_folders(tmp_path):
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "a").write_text("x")
    (tmp_path / "file").write_text("x")
    (tmp_path / "empty").mkdir()
    for bad in ("full", "file"):
        with pytest.raises(SystemExit, match="not an empty folder"):
            B.check_files_target(tmp_path / bad)
    assert B.check_files_target(tmp_path / "empty") and B.check_files_target(tmp_path / "new")


@pytest.mark.parametrize("name", ["../x", "a/../../x", "/etc/x", "C:/x", "a\\..\\x", "a//x", "./x", "x:stream", "con", "NUL.txt", "a/lpt1", "x.", "x ", "a\x00b", ""])
def test_unsafe_names_inside_a_backup_are_refused(data, target, tmp_path, name):
    f = tmp_path / "evil.imsbak"
    with open(f, "wb") as fh:
        w = B.BackupWriter(fh)
        w.entry(B.DATABASE, B.compressed([b"CREATE SCHEMA public;\n-- PostgreSQL database dump complete\n"]))
        w.entry("files/" + name, [b"evil"])
        w.close({"version": 2, "source": {"system_identifier": "1"}, "tables": {}, "roles": []})
    refused("unsafe path", f, target, tmp_path / "files", NAME)
    assert relations(target) == 0 and not (tmp_path / "files").exists()


# ----------------------------------------------------------------- retention


@pytest.fixture
def many(sealed, tmp_path, monkeypatch):
    raw, key = sealed
    monkeypatch.setenv("BACKUP_ENC_KEY", key)
    folder = tmp_path / "many"
    folder.mkdir()
    for d in range(1, 13):
        (folder / f"ims-backup-202601{d:02d}-010101{'Z-0000000' + format(d, 'x') if d % 2 else ''}.imsbak").write_bytes(raw)
    (folder / "ims-backup-notes.imsbak").write_text("not ours")

    def check(p):  # these hold no real dump
        try:
            return B.read_backup(p)
        except B.DamagedBackup as e:
            sys.exit(f"Backup can't be used: {e}")
    monkeypatch.setattr(B, "check_content", check)
    return folder


def names(folder):
    return sorted(p.name for p in folder.glob("ims-backup-2026*.imsbak"))


def test_backup_never_removes_old_backups(data, out):
    out.mkdir()
    for i in range(B.KEEP + 5):
        (out / f"ims-backup-20250101-0000{i:02d}.imsbak").write_bytes(b"old")
    B.backup(out)
    assert len(list(out.glob("ims-backup-*.imsbak"))) == B.KEEP + 6


def test_retention_lists_first_and_deletes_only_the_reviewed_list(many, capsys):
    all_names = names(many)
    assert B.prune(many, 8, 35, None) == [] and names(many) == all_names
    text = capsys.readouterr().out
    code = text.split("--approve ")[1].strip()
    assert "4 outside the rule" in text
    with pytest.raises(SystemExit, match="list changed"):
        B.prune(many, 8, 35, "000000000000")
    with pytest.raises(SystemExit, match="list changed"):  # another rule = another list
        B.prune(many, 9, 35, code)
    assert names(many) == all_names
    assert len(B.prune(many, 8, 35, code)) == 4 and names(many) == all_names[4:]
    assert (many / "retention.log").read_text().count("removed") == 4 and (many / "ims-backup-notes.imsbak").exists()


def test_retention_keeps_young_and_a_minimum(many):
    with pytest.raises(SystemExit, match="at least 7"):
        B.prune(many, 3, 35, None)
    assert B.prune(many, 8, 100000, None) == []


def test_retention_refuses_while_the_newest_backups_are_damaged(many, capsys):
    newest = many / names(many)[-1]
    B.prune(many, 8, 35, None)
    code = capsys.readouterr().out.split("--approve ")[1].strip()
    newest.write_bytes(newest.read_bytes()[:-50])
    before = names(many)
    with pytest.raises(SystemExit, match="can't be used"):
        B.prune(many, 8, 35, code)
    assert names(many) == before


def test_new_key_is_a_valid_key(capsys):
    B.main(["new-key"])
    assert len(base64.urlsafe_b64decode(capsys.readouterr().out.strip())) == 32


# ----------------------------------------------------------------- project folder only (Gate 2 follow-up)


ROOT = B.project_root()


def link_to(link, target):
    if WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)
    return link


def test_the_project_root_is_ims_and_not_the_worktree_or_another_project():
    assert (ROOT / "backend" / "app" / "main.py").is_file() and ROOT.name == "ims-ui" and (ROOT / "_local").is_dir()
    assert B.LOCAL_DIR == ROOT / "_local" and "worktrees" not in ROOT.parts
    assert not B._is_ims(ROOT.parent) and not B._is_ims(ROOT / "_local")


def test_default_backup_and_prune_folder(monkeypatch):
    seen = {}
    monkeypatch.setattr(B, "backup", lambda out, with_documents=True: seen.setdefault("backup", out))
    monkeypatch.setattr(B, "prune", lambda out, keep, age, approve: seen.setdefault("prune", out))
    B.main(["backup"])
    B.main(["prune"])
    assert seen == {"backup": ROOT / "_local" / "backups", "prune": ROOT / "_local" / "backups"}
    assert B.project_output(seen["backup"], "--out") == B._resolved(ROOT / "_local" / "backups")


def test_nested_folders_inside_ims_are_accepted(tmp_path):
    for ok_path in (ROOT / "_local" / "backups", ROOT / "_local" / "backups" / "2026" / "nov", tmp_path / "a" / "b", ROOT / "_local" / "exports" / "x"):
        assert B.project_output(ok_path, "--out") == B._resolved(ok_path)


def outside_paths(tmp_path):
    home = Path.home()
    yield from [ROOT, ROOT.parent, ROOT.parent / "ALC Growth Portal" / "backups", ROOT.parent / "ims-ui-old" / "backups", ROOT.parent / "ims-ui2",
                Path(str(ROOT) + "-copy") / "b", ROOT / ".git" / "x", ROOT / "backend" / "app" / "x", ROOT / "frontend" / "src" / "x",
                home / "Desktop" / "ims", home / "Downloads" / "ims", Path(tempfile.gettempdir()).parent / "x" if False else Path(os.environ.get("LOCALAPPDATA", str(home))) / "Temp" / "ims",
                ROOT / "_local" / ".." / ".." / "x", tmp_path / ".." / "x", Path("..") / "x"]
    if WINDOWS:
        yield from [Path(r"C:\Windows\Temp\ims"), Path(r"C:\ims-backups"), Path(r"\\localhost\D$\ims"), Path("\\\\?\\" + str(ROOT / "_local" / "backups")),
                    Path(str(ROOT).upper().replace("IMS-UI", "IMS-UI2")) / "x"]
    else:
        yield from [Path("/tmp/ims"), Path("/var/tmp/ims")]


def test_outside_the_project_is_refused_for_backup_and_prune(tmp_path):
    for bad in outside_paths(tmp_path):
        with pytest.raises(SystemExit, match="--out"):
            B.project_output(bad, "--out")
        with pytest.raises(SystemExit, match="--out"):
            B.backup(bad)
        with pytest.raises(SystemExit, match="--out"):
            B.prune(bad, 30, 35, None)
        assert not bad.exists() or bad in (ROOT, ROOT.parent) or bad.is_relative_to(ROOT / ".git") is False


def test_nothing_is_created_for_a_refused_folder(tmp_path):
    sibling = ROOT.parent / "zz-gate2-never-created" / "backups"
    with pytest.raises(SystemExit):
        B.backup(sibling)
    assert not sibling.parent.exists()


@pytest.mark.parametrize("where", ["inside the project", "outside the project", "sibling project"])
def test_links_and_junctions_are_refused(tmp_path, where):
    target = {"inside the project": tmp_path / "real", "outside the project": Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "Temp",
              "sibling project": ROOT.parent}[where]
    if where == "inside the project":
        target.mkdir()
    link = link_to(tmp_path / "link", target)
    try:
        for bad in (link, link / "backups", link / "a" / "b"):
            with pytest.raises(SystemExit, match="redirect"):
                B.project_output(bad, "--out")
            with pytest.raises(SystemExit, match="redirect"):
                B.prune(bad, 30, 35, None)
        assert not (target / "backups").exists() or where != "inside the project"
    finally:
        os.rmdir(link) if WINDOWS else link.unlink()  # removes only the link, never its target


def test_valid_restore_folder_and_refused_ones(fake_backup, no_connection, tmp_path):
    assert B.check_files_target(tmp_path / "restore" / "files") == B._resolved(tmp_path / "restore" / "files")
    link = link_to(tmp_path / "jlink", tmp_path)
    try:
        for bad in (tmp_path / "a" / ".." / "b", link / "files", ROOT.parent / "ims-ui2" / "_local" / "tmp" / "x", ROOT / "_local" / "backups" / "x"):
            refused("Restore refused", fake_backup, f"postgresql://postgres@127.0.0.1:5432/{OK_DB}", bad, OK_DB)
    finally:
        os.rmdir(link) if WINDOWS else link.unlink()


def test_backup_into_a_nested_folder_stays_encrypted_and_inside(data, tmp_path, monkeypatch):
    written = []
    real_open, real_os_open = open, os.open

    def spy_open(path, mode="r", *a, **k):
        if any(x in mode for x in "wxa+"):
            written.append(Path(os.path.realpath(path)))
        return real_open(path, mode, *a, **k)

    def spy_os_open(path, flags, *a, **k):
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT):
            written.append(Path(os.path.realpath(path)))
        return real_os_open(path, flags, *a, **k)
    monkeypatch.setattr("builtins.open", spy_open)
    monkeypatch.setattr(os, "open", spy_os_open)
    out = tmp_path / "nested" / "deeper" / "backups"
    f = B.backup(out)
    B.verify(f)
    written = [w for w in written if os.path.normcase(str(w)).rstrip("\/") not in (os.path.normcase(os.path.realpath(os.devnull)), "\\.\nul")]
    assert written and all(B._resolved(ROOT) in w.parents for w in written), written
    raw = f.read_bytes()
    assert raw.startswith(B.MAGIC) and b"PostgreSQL database dump" not in raw and b"COPY public." not in raw
    before = f.read_bytes()
    with pytest.raises(SystemExit, match="--out"):
        B.backup(out / ".." / "deeper")
    assert f.read_bytes() == before and [p.name for p in out.iterdir()] == [f.name]


def test_prune_in_a_valid_folder_still_needs_the_reviewed_code(many, capsys):
    assert B.prune(many, 8, 35, None) == [] and len(list(many.glob("ims-backup-2026*.imsbak"))) == 12
    assert "--approve" in capsys.readouterr().out
