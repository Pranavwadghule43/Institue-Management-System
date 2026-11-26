"""Encrypted IMS backups and restore tests (23 Nov 2026 security patch SEC-02, hardened at Gate 2).

One backup = one encrypted file holding the dump of the IMS tables (schema "public") plus the service-job documents folder:
    ims-backup-YYYYMMDD-HHMMSSZ-xxxxxxxx.imsbak

Usage (Windows PowerShell, from the backend folder, with the venv's python):
    .venv\\Scripts\\python scripts\\backup_db.py new-key             # once: prints a backup key; keep it in a password manager
    .venv\\Scripts\\python scripts\\backup_db.py backup              # into <ims-ui>\\_local\\backups (or --out <folder inside ims-ui>)
    .venv\\Scripts\\python scripts\\backup_db.py verify  <file.imsbak>
    .venv\\Scripts\\python scripts\\backup_db.py prepare-restore --admin-url postgresql://postgres@127.0.0.1:5433/postgres --name ims_restore_test_nov
    .venv\\Scripts\\python scripts\\backup_db.py restore <file.imsbak> --to-url postgresql://postgres@127.0.0.1:5433/ims_restore_test_nov
                                                         --confirm-disposable ims_restore_test_nov [--files-to <folder in _local\\tmp>]
    .venv\\Scripts\\python scripts\\backup_db.py prune               # lists what retention would remove; deletes nothing

Settings come from environment variables (or the same --env-file the API uses):
    BACKUP_DATABASE_URL  database to back up, as a role that sees every row (table owner or BYPASSRLS; not ims_api).
                         Falls back to DATABASE_URL. A role that row level security would filter is refused.
    BACKUP_ENC_KEY       Fernet key from `new-key`. Different from DATA_ENC_KEY, and stored separately from the backups.
    FILE_STORAGE_ROOT    documents folder to include (or pass --no-documents)
    PG_BIN               folder with pg_dump of the SAME or NEWER major version as the server (optional;
                         defaults to PATH, then the PostgreSQL that ships with pgserver)

No plaintext copy of the database is ever written to disk: pg_dump -> compression -> encryption -> file, and file ->
decryption -> database connection, are streams with bounded memory. (Only the restore of a backup in the format used before
Gate 2 needs a temporary file: in _local/tmp, readable by this account only, removed whatever happens.) `restore` exists for restore TESTS only. It refuses every destination that is
not explicitly marked as a disposable test database on this computer (see check_restore_database). Restoring over the
live database is a deliberate manual step for the database owner and can't be done with this script.
"""
import argparse
import base64
import collections
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC_V1 = b"IMSBAK1\n"  # until Gate 2: one Fernet token over a zip file (still readable)
MAGIC = b"IMSBAK2\n"     # AES-256-GCM frames of at most 1 MiB
FRAME = 1024 * 1024
DATABASE = "database.sql.gz"  # always the first entry
NAME = re.compile(r"ims-backup-(\d{8}-\d{6})(Z-[0-9a-f]{8})?\.imsbak")
KEEP, MIN_KEEP, MIN_AGE_DAYS = 30, 7, 35

DISPOSABLE_NAME = re.compile(r"ims_restore_test_[a-z0-9_]{1,40}")
DISPOSABLE_MARK = "IMS-DISPOSABLE-RESTORE-TEST-DATABASE"
LOOPBACK = {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1"}
HOSTED_ROLES = ("supabase_admin", "supabase_auth_admin", "supabase_storage_admin", "pgbouncer", "rds_superuser", "cloudsqlsuperuser", "azure_pg_admin")


def _is_ims(folder: Path) -> bool:
    """The IMS API's own package file is there (true on every IMS branch, whichever one that folder has checked out)."""
    pyproject = folder / "backend" / "pyproject.toml"
    return (folder / "backend" / "app" / "main.py").is_file() and pyproject.is_file() and         'name = "ims-api"' in pyproject.read_text(encoding="utf-8", errors="replace")


def project_root() -> Path:
    """The ims-ui folder, also when this checkout is a worktree under ims-ui/_local/worktrees. Only a folder that holds the
    IMS backend counts, so another project's folder is never taken for it."""
    here = Path(__file__).resolve()
    root = next((p.parent for p in here.parents if p.name == "_local"), here.parents[2])
    if not _is_ims(root):
        sys.exit(f"Can't find the IMS project folder (looked at {root}).")
    return root


def _server_root() -> Path | None:
    """Gate 4, Linux server only: IMS_DATA_ROOT names the IMS private data folder (e.g. /home/knowit/ims_data). There the
    code is a release folder, not a project checkout, so backups, restore scratch files and --files-to live under this
    folder instead (backups/, tmp/). It must be explicitly set, absolute, reached directly (no link), named ims*, outside
    the temporary folders, owned by this account and closed to everyone else (mode 700). Refused on Windows, where the
    project-folder rule applies unchanged."""
    raw = os.environ.get("IMS_DATA_ROOT")
    if not raw:
        return None
    if os.name == "nt":
        sys.exit("IMS_DATA_ROOT is for the Linux server only; on Windows backups stay inside the IMS project folder.")
    p = Path(raw)
    if not p.is_absolute() or ".." in p.parts:
        sys.exit("IMS_DATA_ROOT must be an absolute path without '..'.")
    if os.path.abspath(raw) != os.path.realpath(raw):
        sys.exit("IMS_DATA_ROOT goes through a symbolic link; give the real folder.")
    if not p.is_dir():
        sys.exit("IMS_DATA_ROOT is not an existing folder.")
    real = Path(os.path.realpath(raw))
    if real.parent == real or not real.name.lower().startswith("ims"):
        sys.exit("IMS_DATA_ROOT must be the IMS-specific data folder (named ims..., e.g. /home/<user>/ims_data).")
    if any(real == Path(t) or Path(t) in real.parents for t in ("/tmp", "/var/tmp", "/dev/shm")):
        sys.exit("IMS_DATA_ROOT must not be inside a temporary folder.")
    st = real.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        sys.exit("IMS_DATA_ROOT must belong to this account and be closed to others (chmod 700).")
    return real


SERVER_ROOT = _server_root()
# git-ignored _local of the checkout, or the server's private data folder: the only places this script writes by default
LOCAL_DIR = SERVER_ROOT or project_root() / "_local"


def _code_root() -> Path:
    """The folder holding backend/ (a checkout); on the server the release folder's parent."""
    return Path(__file__).resolve().parents[2] if SERVER_ROOT else project_root()


def load_env_file(path: str | None) -> None:
    if not path:
        return
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def libpq_url(url: str) -> tuple[str, str | None]:
    """SQLAlchemy URL -> plain libpq URL for pg_dump, with the password moved to PGPASSWORD (never on the command line)."""
    url = url.replace("postgresql+psycopg://", "postgresql://", 1).replace("postgres+psycopg://", "postgresql://", 1)
    parts = urlsplit(url)
    query = parse_qsl(parts.query)
    password = unquote(parts.password) if parts.password else dict(query).get("password")
    netloc = parts.netloc.rsplit("@", 1)
    if len(netloc) == 2:
        user = netloc[0].split(":", 1)[0]
        netloc_clean = f"{user}@{netloc[1]}"
    else:
        netloc_clean = parts.netloc
    return urlunsplit((parts.scheme, netloc_clean, parts.path, urlencode([(k, v) for k, v in query if k != "password"]), "")), password


def tool(name: str) -> str:
    folder = os.environ.get("PG_BIN")
    exe = name + (".exe" if os.name == "nt" else "")
    if folder and (Path(folder) / exe).exists():
        return str(Path(folder) / exe)
    if found := shutil.which(name):
        return found
    try:
        import pgserver  # noqa: PLC0415 - optional, ships PostgreSQL binaries for local use

        bundled = Path(pgserver.__file__).parent / "pginstall" / "bin" / exe
        if bundled.exists():
            return str(bundled)
    except ImportError:
        pass
    sys.exit(f"{name} not found. Install the PostgreSQL client tools (same or newer version as the server) and set PG_BIN.")


def backup_key() -> str:
    key = os.environ.get("BACKUP_ENC_KEY")
    if not key:
        sys.exit("Set BACKUP_ENC_KEY (create one with: backup_db.py new-key).")
    if key in {os.environ.get("DATA_ENC_KEY"), os.environ.get("AADHAAR_ENC_KEY")} - {None}:
        sys.exit("BACKUP_ENC_KEY must be different from DATA_ENC_KEY (the document key).")
    try:
        Fernet(key)
    except ValueError:
        sys.exit("BACKUP_ENC_KEY is not a valid key (create one with: backup_db.py new-key).")
    return key


# ----------------------------------------------------------------- permissions, processes


@lru_cache
def _windows_sid() -> str:
    out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True).stdout
    return next(csv.reader(io.StringIO(out)))[1]


def restrict(path: Path) -> None:
    """Only this account (and, on Windows, SYSTEM and Administrators) may read it. Fails closed."""
    if os.name == "nt":
        flags = "(OI)(CI)F" if path.is_dir() else "F"
        grants = [f"*{sid}:{flags}" for sid in (_windows_sid(), "S-1-5-18", "S-1-5-32-544")]
        result = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", *grants], capture_output=True, text=True)
        if result.returncode != 0:
            sys.exit(f"Can't restrict access to {path}.")
    else:
        os.chmod(path, 0o700 if path.is_dir() else 0o600)


class Tool:
    """A PostgreSQL client program on a pipe. Keys stay out of its environment, its last messages are kept."""

    def __init__(self, cmd: list[str], password: str | None):
        env = {k: v for k, v in os.environ.items() if not (k.startswith("PG") or k.endswith(("_KEY", "DATABASE_URL", "_TOKEN", "_SECRET")))}
        if password:
            env["PGPASSWORD"] = password
        self.name, self._tail = Path(cmd[0]).stem, collections.deque(maxlen=30)
        self._p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._t = threading.Thread(target=lambda: self._tail.extend(self._p.stderr), daemon=True)
        self._t.start()

    def chunks(self):
        while data := self._p.stdout.read(FRAME):
            yield data

    def finish(self) -> None:
        for _ in self.chunks():
            pass
        code = self._p.wait()
        self._t.join(5)
        if code != 0:
            sys.exit(f"{self.name} failed:\n{b''.join(self._tail).decode(errors='replace').strip()[-2000:]}")

    def kill(self) -> None:
        if self._p.poll() is None:
            self._p.kill()
            self._p.wait()


# ----------------------------------------------------------------- the dump as a stream


def unix_newlines(chunks):
    """pg_dump for Windows writes its text output with CR LF. Exactly undone here (decided by the first line)."""
    crlf, held = None, b""
    for data in chunks:
        data, held = held + data, b""
        if crlf is None:
            if b"\n" not in data:
                held = data
                continue
            crlf = data[:data.index(b"\n")].endswith(b"\r")
        if crlf:
            if data.endswith(b"\r"):
                data, held = data[:-1], b"\r"
            data = data.replace(b"\r\n", b"\n")
        yield data
    if held:
        yield held


def compressed(chunks):
    z = zlib.compressobj(6, zlib.DEFLATED, 31)
    for data in chunks:
        if out := z.compress(data):
            yield out
    yield z.flush()


class SqlReader:
    """Reads a compressed pg_dump script piece by piece: statements go to sql(), rows of each table to rows(). Nothing in it
    is ever given to a program that understands commands (psql). Memory: the statements between two tables, or one row."""
    COPY = re.compile(rb'COPY public\.("(?:[^"]|"")+"|[a-z_][a-z0-9_$]*) \(.*\) FROM stdin;')

    def __init__(self, sql=None, copy_start=None, rows=None, copy_end=None):
        self._z, self._line, self._sql = zlib.decompressobj(31), b"", []
        self._do_sql, self._start, self._rows, self._end = sql, copy_start, rows, copy_end
        self._table, self.counts, self.complete = None, {}, False

    def feed(self, data: bytes) -> None:
        try:
            while True:
                text = self._z.decompress(data, FRAME)
                self._text(text)
                data = self._z.unconsumed_tail
                if not data and len(text) < FRAME:  # a full piece can mean zlib holds more back, even with all input used
                    break
        except zlib.error:
            raise DamagedBackup("the dump can't be decompressed") from None

    def _text(self, data: bytes) -> None:
        *lines, self._line = (self._line + data).split(b"\n")
        out: list[bytes] = []
        for line in lines:
            if self._table is not None:
                if line == b"\\.":
                    self._flush(out)
                    if self._end:
                        self._end()
                    self._table = None
                else:
                    out.append(line)
                    self.counts[self._table] += 1
            elif m := self.COPY.fullmatch(line):
                self._run()
                name = m[1].decode()
                self._table = name[1:-1].replace('""', '"') if name.startswith('"') else name
                self.counts[self._table] = 0
                if self._start:
                    self._start(line)
            elif not line.startswith((b"\\restrict ", b"\\unrestrict ")):  # newer pg_dump: a guard for psql only
                self._sql.append(line)
                self.complete = self.complete or line == b"-- PostgreSQL database dump complete"
        self._flush(out)

    def _flush(self, out: list[bytes]) -> None:
        if out and self._rows:
            self._rows(b"\n".join(out) + b"\n")
        out.clear()

    def _run(self) -> None:
        if self._do_sql and any(line and not line.startswith(b"--") for line in self._sql):
            self._do_sql(b"\n".join(self._sql))
        self._sql = []

    def close(self) -> None:
        if not self._z.eof or self._z.unused_data or self._line or self._table is not None or not self.complete:
            raise DamagedBackup("the dump is not complete")
        self._run()


# ----------------------------------------------------------------- encrypted container (bounded memory)
#
# MAGIC | 16 bytes salt | frames. Frame = 1 byte last? | 4 bytes length | AES-256-GCM(up to 1 MiB).
# Key = HKDF(BACKUP_ENC_KEY, salt), so every file has its own key; nonce = frame number + last flag, so frames can't be
# reordered, dropped, repeated or cut off at the end without failing. Inside the frames: for each entry "F" + name +
# blocks + empty block; at the end "M" + manifest (JSON with size and SHA-256 of every entry, source database, row counts).


class DamagedBackup(Exception):
    pass


def _cipher(salt: bytes) -> AESGCM:
    raw = base64.urlsafe_b64decode(backup_key())
    return AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=b"ims-backup-v2").derive(raw))


def _nonce(number: int, last: bool) -> bytes:
    return number.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


class Sealer:
    def __init__(self, fh):
        salt = os.urandom(16)
        self._fh, self._aes, self._aad, self._n, self._buf = fh, _cipher(salt), MAGIC + salt, 0, bytearray()
        fh.write(self._aad)

    def _frame(self, data: bytes, last: bool) -> None:
        sealed = self._aes.encrypt(_nonce(self._n, last), data, self._aad)
        self._fh.write(struct.pack(">BI", last, len(sealed)) + sealed)
        self._n += 1

    def write(self, data: bytes) -> None:
        self._buf += data
        while len(self._buf) > FRAME:
            self._frame(bytes(self._buf[:FRAME]), False)
            del self._buf[:FRAME]

    def close(self) -> None:
        self._frame(bytes(self._buf), True)


class Opener:
    def __init__(self, fh):
        salt = fh.read(16)
        if len(salt) != 16:
            raise DamagedBackup("the file is cut off")
        self._fh, self._aes, self._aad, self._n, self._buf, self._last = fh, _cipher(salt), MAGIC + salt, 0, bytearray(), False

    def _fill(self) -> None:
        head = self._fh.read(5)
        if len(head) != 5:
            raise DamagedBackup("the file is cut off")
        last, size = struct.unpack(">BI", head)
        if last > 1 or not 16 <= size <= FRAME + 16:
            raise DamagedBackup("bad frame")
        sealed = self._fh.read(size)
        try:
            self._buf += self._aes.decrypt(_nonce(self._n, bool(last)), sealed, self._aad)
        except (InvalidTag, ValueError):
            raise DamagedBackup("wrong BACKUP_ENC_KEY or the file is damaged") from None
        self._n, self._last = self._n + 1, bool(last)
        if self._last and self._fh.read(1):
            raise DamagedBackup("extra bytes at the end")

    def read(self, n: int) -> bytes:
        while len(self._buf) < n:
            if self._last:
                raise DamagedBackup("the content is cut off")
            self._fill()
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def at_end(self) -> bool:
        return self._last and not self._buf


class BackupWriter:
    def __init__(self, fh):
        self._s, self.entries = Sealer(fh), []

    def entry(self, name: str, chunks) -> None:
        raw, digest, size = name.encode(), hashlib.sha256(), 0
        self._s.write(b"F" + struct.pack(">H", len(raw)) + raw)
        for data in chunks:
            for i in range(0, len(data), FRAME):
                part = data[i:i + FRAME]
                self._s.write(struct.pack(">I", len(part)) + part)
                digest.update(part)
                size += len(part)
        self._s.write(struct.pack(">I", 0))
        self.entries.append({"name": name, "size": size, "sha256": digest.hexdigest()})

    def close(self, manifest: dict) -> None:
        raw = json.dumps(manifest | {"entries": self.entries}, sort_keys=True).encode()
        self._s.write(b"M" + struct.pack(">I", len(raw)) + raw)
        self._s.close()


def read_backup(path: Path, sink=lambda name: None) -> dict:
    """Streams a backup. sink(name) returns a function that receives the entry's blocks, or None to only check them.
    Returns the manifest after every authentication tag, size and checksum has been checked."""
    with open(path, "rb") as fh:
        magic = fh.read(len(MAGIC))
        if magic == MAGIC_V1:
            return _read_v1(fh, sink)
        if magic != MAGIC:
            raise DamagedBackup("not an IMS backup file")
        o, seen = Opener(fh), []
        while (kind := o.read(1)) == b"F":
            name = o.read(struct.unpack(">H", o.read(2))[0]).decode()
            out, digest, size = sink(name), hashlib.sha256(), 0
            while n := struct.unpack(">I", o.read(4))[0]:
                if n > FRAME:
                    raise DamagedBackup("bad block")
                data = o.read(n)
                digest.update(data)
                size += n
                if out:
                    out(data)
            seen.append({"name": name, "size": size, "sha256": digest.hexdigest()})
        if kind != b"M":
            raise DamagedBackup("bad record")
        manifest = json.loads(o.read(struct.unpack(">I", o.read(4))[0]))
        if not o.at_end():
            raise DamagedBackup("extra content at the end")
    if manifest.get("entries") != seen or not seen or seen[0]["name"] != DATABASE:
        raise DamagedBackup("the content does not match its checksums")
    return manifest


def _read_v1(fh, sink) -> dict:
    """Backups made before Gate 2 (one Fernet token over a zip). That format can only be opened in memory."""
    try:
        z = zipfile.ZipFile(io.BytesIO(Fernet(backup_key()).decrypt(fh.read())))
    except (InvalidToken, zipfile.BadZipFile):
        raise DamagedBackup("wrong BACKUP_ENC_KEY or the file is damaged") from None
    if bad := z.testzip():
        raise DamagedBackup(f"{bad} is damaged")
    names = [n for n in z.namelist() if n == "database.dump" or (n.startswith("files/") and not n.endswith("/"))]
    if "database.dump" not in names:
        raise DamagedBackup("database.dump missing")
    for n in names:
        out = sink(n)
        with z.open(n) as e:
            while data := e.read(FRAME):
                if out:
                    out(data)
    return {"version": 1, "source": None, "tables": None, "roles": [], "entries": [{"name": n, "size": z.getinfo(n).file_size} for n in names]}


# ----------------------------------------------------------------- database identity


def identity(conn) -> dict:
    """What the database IS, whatever user, host name, pooler or tunnel was used to reach it."""
    system = None  # unknown (not allowed to read it): a restore of that backup is refused, the backup itself is fine
    if conn.execute("SELECT has_function_privilege('pg_control_system()', 'EXECUTE')").fetchone()[0]:
        system = conn.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()[0]
    oid, name, version = conn.execute("SELECT oid::bigint, datname::text, current_setting('server_version') FROM pg_database WHERE datname = current_database()").fetchone()
    return {"system_identifier": system, "database_oid": oid, "database": name, "server_version": version}


def source_url() -> str:
    url = os.environ.get("BACKUP_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("Set BACKUP_DATABASE_URL or DATABASE_URL, or pass --env-file.")
    return url


# ----------------------------------------------------------------- protected folders


def _resolved(p) -> Path:
    return Path(os.path.realpath(p))


def _overlaps(a: Path, b: Path) -> bool:
    a, b = (Path(os.path.normcase(_resolved(x))) for x in (a, b))
    return a == b or a in b.parents or b in a.parents


def _user_folders() -> list[Path]:
    """Never a place for project files: the Windows temporary folders, Desktop and Downloads (also when redirected)."""
    out = [Path(v) / "Temp" for v in (os.environ.get("LOCALAPPDATA"), os.environ.get("SystemRoot"), os.environ.get("windir")) if v]
    out += [Path(r"C:\Windows\Temp")] if os.name == "nt" else [Path("/tmp"), Path("/var/tmp")]
    for name in ("Desktop", "Downloads"):
        out += [Path.home() / name, Path(os.environ.get("USERPROFILE", Path.home())) / name, Path(os.environ.get("OneDrive", "~")) / name]
    return out


def project_output(path: Path, option: str) -> Path:
    """A folder this script may create files in or remove files from: inside the IMS project folder, reached directly.
    Refused: anything outside it (other projects, Temp, Desktop, Downloads), "..", network and device paths, and any
    symbolic link, junction, substituted drive or short (8.3) name on the way, since those can point somewhere else."""
    raw = str(path)
    if raw.replace("/", "\\").startswith("\\\\"):
        sys.exit(f"{option}: network and device paths are not allowed.")
    if ".." in Path(raw).parts:
        sys.exit(f"{option}: '..' is not allowed; give the folder itself.")
    direct, real = Path(os.path.abspath(raw)), _resolved(raw)
    if os.path.normcase(direct) != os.path.normcase(real):
        sys.exit(f"{option}: the path goes through a link, junction or other redirect ({direct} is really {real}).")
    if SERVER_ROOT:  # Linux server: only inside the IMS data folder, never in the document storage or the code
        if SERVER_ROOT not in real.parents:
            sys.exit(f"{option}: must be a folder inside the IMS data folder {SERVER_ROOT}.")
        if any(_overlaps(real, p) for p in protected_folders()) or _overlaps(real, Path(__file__).resolve().parents[1]):
            sys.exit(f"{option}: not inside the document storage or the application code.")
        return real
    root = _resolved(project_root())
    if Path(os.path.normcase(root)) not in Path(os.path.normcase(real)).parents:
        sys.exit(f"{option}: must be a folder inside the IMS project folder {root}.")
    if any(Path(os.path.normcase(_resolved(u))) in [Path(os.path.normcase(real)), *Path(os.path.normcase(real)).parents] for u in _user_folders()):
        sys.exit(f"{option}: Temp, Desktop and Downloads are not allowed.")
    if _overlaps(real, root / ".git") or _overlaps(real, root / "backend" / "app") or _overlaps(real, root / "frontend" / "src"):
        sys.exit(f"{option}: not inside the source code or the Git folder.")
    return real


def protected_folders() -> list[Path]:
    """Live document storage: FILE_STORAGE_ROOT here and in any backend/.env of this project, and the default folders."""
    out = []
    if root := os.environ.get("FILE_STORAGE_ROOT"):
        out += [Path(root), Path(root) if Path(root).is_absolute() else Path(__file__).resolve().parents[1] / root]
    app_root = [Path(__file__).resolve().parents[3]] if SERVER_ROOT else []  # server: <app root>/.env next to releases/
    for backend in {Path(__file__).resolve().parents[1], _code_root() / "backend", LOCAL_DIR.parent / "backend", *app_root}:
        out.append(backend / "storage")
        env = backend / ".env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
                k, _, v = line.strip().partition("=")
                if k.strip() == "FILE_STORAGE_ROOT" and (v := v.strip().strip("\"'")):
                    out.append(Path(v) if Path(v).is_absolute() else backend / v)
    return out


# ----------------------------------------------------------------- backup


def documents(root: Path):
    for f in sorted(root.rglob("*")):
        if f.is_symlink() or (f.exists() and root not in _resolved(f).parents):
            sys.exit(f"Refusing to follow a link out of the documents folder: {f.relative_to(root)}")
        if f.is_file():
            yield f


def _file_chunks(path: Path):
    with open(path, "rb") as fh:
        while data := fh.read(FRAME):
            yield data


def _fsync_dir(folder: Path) -> None:
    if os.name != "nt":
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def publish(part: Path, target: Path) -> None:
    """Atomic, and never over an existing file."""
    try:
        if os.name == "nt":
            os.rename(part, target)  # Windows refuses when the target exists
        else:
            os.link(part, target)
            os.unlink(part)
    except FileExistsError:
        sys.exit(f"Refusing to overwrite an existing backup: {target.name}")
    _fsync_dir(target.parent)


def backup(out: Path, with_documents: bool = True) -> Path:
    import psycopg  # noqa: PLC0415

    out = project_output(out, "--out")
    backup_key()
    url, password = libpq_url(source_url())
    root = os.environ.get("FILE_STORAGE_ROOT") if with_documents else None
    if with_documents and not (root and Path(root).is_dir()):
        sys.exit("FILE_STORAGE_ROOT is not set or not a folder. Set it, or pass --no-documents for a database-only backup.")
    if any(_overlaps(out, p) for p in protected_folders()):
        sys.exit("Refusing to write backups inside (or around) the documents folder.")
    with contextlib.suppress(FileExistsError):
        out.mkdir(parents=True)
        restrict(out)  # only a folder made here; an existing one keeps its permissions
    stamp = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}Z-{secrets.token_hex(4)}"
    target = out / f"ims-backup-{stamp}.imsbak"
    part = out / f".{target.name}.part"
    dump = None
    with psycopg.connect(url, password=password) as conn:
        # One snapshot for the row counts and the dump. row_security=off: a role that would miss rows gets an error.
        conn.isolation_level, conn.read_only = psycopg.IsolationLevel.REPEATABLE_READ, True
        conn.execute("SET LOCAL row_security = off")
        source = identity(conn)
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        tables = {}
        try:
            for (name,) in conn.execute("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p') ORDER BY 1").fetchall():
                tables[name] = conn.execute(psycopg.sql.SQL("SELECT count(*) FROM public.{}").format(psycopg.sql.Identifier(name))).fetchone()[0]
        except psycopg.errors.InsufficientPrivilege as e:
            sys.exit(f"This database role can't read every row ({e.diag.message_primary}). Set BACKUP_DATABASE_URL to the table owner or a BYPASSRLS role.")
        roles = sorted({r for (names,) in conn.execute("SELECT roles FROM pg_policies WHERE schemaname = 'public'").fetchall() for r in names} - {"public"})
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as fh:
                restrict(part)
                w = BackupWriter(fh)
                dump = Tool([tool("pg_dump"), "--format=plain", "--encoding=UTF8", "--schema=public", "--no-owner", "--no-privileges",
                             f"--snapshot={snapshot}", url], password)
                w.entry(DATABASE, compressed(unix_newlines(dump.chunks())))
                dump.finish()
                count = 0
                if root:
                    base = _resolved(root)
                    for f in documents(base):
                        w.entry("files/" + f.relative_to(base).as_posix(), _file_chunks(f))
                        count += 1
                w.close({"version": 2, "created_utc": stamp, "source": source, "tables": tables, "roles": roles, "documents": count})
                fh.flush()
                os.fsync(fh.fileno())
            check_content(part)  # read back and checked before it gets its final name
            publish(part, target)
        finally:
            if dump:
                dump.kill()
            part.unlink(missing_ok=True)
    print(f"Backup written and verified: {target} ({target.stat().st_size // 1024} KB, {len(tables)} tables, {count} documents). "
          "Nothing was removed; see the prune command.")
    if not source["system_identifier"]:
        print("Note: this role can't read the server's identity (pg_control_system), so the restore test of this backup will be refused.")
    return target


def check_content(path: Path) -> tuple[dict, int]:
    """Every authentication tag and checksum, and the dump itself: complete, and as many rows in every table as counted in
    the same database snapshot. Nothing is written to disk."""
    reader = SqlReader()
    v1 = Listing()
    try:
        manifest = read_backup(path, lambda name: reader.feed if name == DATABASE else v1.feed if name == "database.dump" else None)
        if manifest["version"] == 1:
            return manifest, v1.close()
        reader.close()
    except (DamagedBackup, UnicodeDecodeError, json.JSONDecodeError) as e:
        sys.exit(f"Backup can't be used: {e}.")
    finally:
        v1.kill()
    if reader.counts != manifest["tables"]:
        wrong = sorted({k for k, _ in reader.counts.items() ^ manifest["tables"].items()})
        sys.exit(f"Backup can't be used: the dump does not hold the expected rows ({', '.join(wrong[:5])}).")
    return manifest, len(reader.counts)


class Listing:
    """pg_restore --list for the dump inside a backup of the old format."""

    def __init__(self):
        self._p, self._lines = None, []

    def feed(self, data: bytes) -> None:
        if self._p is None:
            self._p = subprocess.Popen([tool("pg_restore"), "--format=custom", "--list"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self._t = threading.Thread(target=lambda: self._lines.extend(self._p.stdout), daemon=True)
            self._t.start()
        with contextlib.suppress(OSError):  # it stops reading after the table of contents
            self._p.stdin.write(data)

    def close(self) -> int:
        with contextlib.suppress(OSError):
            self._p.stdin.close()
        if self._p.wait(60) != 0:
            raise DamagedBackup("database.dump can't be read by pg_restore")
        self._t.join(5)
        return sum(1 for line in self._lines if b" TABLE DATA " in line)

    def kill(self) -> None:
        if self._p and self._p.poll() is None:
            self._p.kill()
            self._p.wait()


def verify(path: Path) -> None:
    manifest, tables = check_content(path)
    files = sum(1 for e in manifest["entries"] if e["name"].startswith("files/"))
    print(f"OK: {path.name} decrypts, {tables} tables with data, {files} documents.")


# ----------------------------------------------------------------- restore test (disposable databases only)


def refuse(why: str):
    sys.exit(f"Restore refused: {why}. Nothing was changed.")


def target_connection(url: str) -> dict:
    """A plain, complete address on this computer. No defaults, services, sockets, host lists or options."""
    if "://" not in url:
        refuse("the address must be a full postgresql:// URL")
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres", "postgresql+psycopg"):
        refuse("the address must be a postgresql:// URL")
    if parts.query or parts.fragment or "?" in url or "#" in url:
        refuse("the address must not have options (host=, hostaddr=, service=, sslmode=...)")
    try:
        port, host = parts.port, parts.hostname or ""
    except ValueError:
        refuse("exactly one host and port are needed")
    if "," in parts.netloc or host not in LOOPBACK:
        refuse("the destination must be on this computer (127.0.0.1, ::1 or localhost)")
    name = unquote(parts.path.lstrip("/"))
    if not port or not parts.username or not name:
        refuse("the address must name the user, port and database")
    if not DISPOSABLE_NAME.fullmatch(name):
        refuse("the database name must be ims_restore_test_<something>")
    return {"hostaddr": LOOPBACK[host], "host": LOOPBACK[host], "port": port, "user": unquote(parts.username),
            "password": unquote(parts.password) if parts.password else None, "dbname": name}


def _without_pg_environment() -> None:
    """PGSERVICE, PGHOSTADDR, PGOPTIONS... must not be able to send a restore somewhere else."""
    for k in [k for k in os.environ if k.upper().startswith("PG") and k.upper() != "PG_BIN"]:
        del os.environ[k]


def check_server(conn, source: dict | None) -> None:
    """The server itself: local, not a hosted platform, and not the server the live data (or this backup) is on."""
    import psycopg  # noqa: PLC0415

    server, client, recovery = conn.execute("SELECT host(inet_server_addr()), host(inet_client_addr()), pg_is_in_recovery()").fetchone()
    if server not in LOOPBACK.values() or client not in LOOPBACK.values() or recovery:
        refuse("the server is not a local, writable PostgreSQL")
    if hosted := conn.execute("SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)", (list(HOSTED_ROLES),)).fetchone():
        refuse(f"the server is a hosted or pooled platform (role {hosted[0]} exists)")
    me = identity(conn)
    if not me["system_identifier"]:
        refuse("the server's identity can't be read")
    live = [source["system_identifier"]] if source else []
    for var in ("DATABASE_URL", "BACKUP_DATABASE_URL"):
        if not os.environ.get(var):
            continue
        url, password = libpq_url(os.environ[var])
        try:
            with psycopg.connect(url, password=password, connect_timeout=10) as other:
                other.read_only = True
                live.append(identity(other)["system_identifier"])
        except psycopg.Error:
            refuse(f"{var} is set but can't be reached, so the destination can't be told apart from it (unset it, or fix it)")
    if not live or None in live:
        refuse("it is unknown which server the data came from; set DATABASE_URL to the source so it can be compared")
    if me["system_identifier"] in live:
        refuse("the destination is on the same PostgreSQL server as the live / source database; use a separate disposable server")


def check_restore_database(conn, name: str, source: dict | None) -> None:
    """The database itself: marked as disposable by an explicit earlier step (prepare-restore), and completely empty."""
    check_server(conn, source)
    current, mark = conn.execute("SELECT current_database(), shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = current_database()").fetchone()
    if current != name:
        refuse("connected to a different database than asked")
    if mark != DISPOSABLE_MARK:
        refuse("the database is not marked as a disposable test database (create it with prepare-restore)")
    populated = conn.execute("""
        SELECT 'schema ' || nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname NOT IN ('information_schema', 'public')
        UNION ALL SELECT 'table / view / sequence ' || relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
        UNION ALL SELECT 'function ' || proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
         WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
        UNION ALL SELECT 'type ' || typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
         WHERE n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
        UNION ALL SELECT 'extension ' || extname FROM pg_extension WHERE extname <> 'plpgsql'
        UNION ALL SELECT 'large object' FROM pg_largeobject_metadata LIMIT 1""").fetchone()
    if populated:
        refuse(f"the database is not empty ({populated[0]})")


def check_files_target(files_to: Path) -> Path:
    """Documents only go into a new or empty folder inside ims-ui/_local/tmp, away from any live document storage."""
    if str(files_to).replace("/", "\\").startswith("\\\\"):
        refuse("network and device paths are not allowed for --files-to")
    if ".." in Path(str(files_to)).parts:
        refuse("'..' is not allowed in --files-to")
    if os.path.normcase(os.path.abspath(files_to)) != os.path.normcase(_resolved(files_to)):
        refuse("--files-to goes through a link, junction or other redirect")
    target, allowed = _resolved(files_to), _resolved(LOCAL_DIR / "tmp")
    if Path(os.path.normcase(allowed)) not in Path(os.path.normcase(target)).parents:
        refuse(f"--files-to must be a folder inside {allowed}")
    if any(_overlaps(target, p) for p in protected_folders()):
        refuse("--files-to touches a live documents folder")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        refuse("--files-to is not an empty folder")
    return target


RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)


def safe_relative(name: str) -> PurePosixPath:
    rel = name[len("files/"):]
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p != p.rstrip(". ") or RESERVED.fullmatch(p) or re.search(r'[\x00-\x1f\\:*?"<>|]', p) for p in parts):
        refuse(f"unsafe path in backup: {name!r}")
    return PurePosixPath(*parts)


def prepare_restore(admin_url: str, name: str) -> None:
    """Creates an empty database that is explicitly marked as disposable. Never touches an existing one."""
    import psycopg  # noqa: PLC0415

    _without_pg_environment()
    _refuse_in_production()
    if not DISPOSABLE_NAME.fullmatch(name):
        refuse("the database name must be ims_restore_test_<something>")
    parts = urlsplit(admin_url)
    to = target_connection(urlunsplit(parts._replace(path="/" + name)))
    try:
        with psycopg.connect(**(to | {"dbname": unquote(parts.path.lstrip("/")) or "postgres"}), autocommit=True, connect_timeout=10) as conn:
            check_server(conn, {"system_identifier": "0"})  # no backup yet: compared with DATABASE_URL when that is set
            conn.execute(psycopg.sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(psycopg.sql.Identifier(name)))
            conn.execute(psycopg.sql.SQL("COMMENT ON DATABASE {} IS {}").format(psycopg.sql.Identifier(name), psycopg.sql.Literal(DISPOSABLE_MARK)))
    except psycopg.Error as e:
        refuse(str(e).strip().splitlines()[0])
    print(f"Created the empty disposable database {name}.")


def _refuse_in_production() -> None:
    if os.environ.get("APP_ENV", "").strip().lower() in ("production", "prod", "live"):
        refuse("APP_ENV is production; restore tests run on a separate computer")


def restore(path: Path, to_url: str, files_to: Path | None, confirm: str | None = None) -> None:
    import psycopg  # noqa: PLC0415

    _without_pg_environment()
    _refuse_in_production()
    to = target_connection(to_url)
    if confirm != to["dbname"]:
        refuse("--confirm-disposable must repeat the name of the disposable test database")
    target = check_files_target(files_to) if files_to else None
    manifest, _ = check_content(path)  # the whole file is proven good before anything is written
    for e in manifest["entries"]:
        if e["name"].startswith("files/"):
            safe_relative(e["name"])
        elif e["name"] not in (DATABASE, "database.dump"):
            refuse(f"unexpected entry in backup: {e['name']!r}")
    try:
        conn = psycopg.connect(**to, connect_timeout=10)
    except psycopg.Error as e:
        refuse(str(e).strip().splitlines()[0])
    files, opened, created = 0, None, False
    scratch = LOCAL_DIR / "tmp" / f"ims-restore-{secrets.token_hex(8)}"  # used for the old format only
    try:
        with conn:  # one transaction: an error anywhere below leaves the database as it was
            check_restore_database(conn, to["dbname"], manifest["source"])
            # Policies name roles; this separate, disposable server gets them without any right to log in.
            for r in manifest["roles"]:
                if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (r,)).fetchone():
                    conn.execute(psycopg.sql.SQL("CREATE ROLE {} NOLOGIN").format(psycopg.sql.Identifier(r)))
            if manifest["version"] > 1:
                conn.execute("DROP SCHEMA public RESTRICT")  # fails if anything is in it; the dump creates it again
            copy = copying = None

            def copy_start(statement: bytes) -> None:
                nonlocal copy, copying
                copying = conn.cursor().copy(statement)
                copy = copying.__enter__()

            def copy_end() -> None:
                copying.__exit__(None, None, None)

            reader = SqlReader(sql=conn.execute, copy_start=copy_start, rows=lambda d: copy.write(d), copy_end=copy_end)

            def sink(name: str):
                nonlocal files, opened, created
                if opened:
                    opened.close()
                    opened = None
                if name == DATABASE:
                    return reader.feed
                if name == "database.dump":
                    scratch.mkdir(parents=True)
                    restrict(scratch)
                    opened = open(scratch / "database.dump", "xb")
                    return opened.write
                if target is None:
                    return None
                if not created:
                    target.mkdir(parents=True, exist_ok=True)
                    created = True
                    restrict(target)
                dest = target.joinpath(*safe_relative(name).parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                if target not in _resolved(dest).parents:
                    refuse(f"unsafe path in backup: {name!r}")
                opened = open(dest, "xb")
                files += 1
                return opened.write

            read_backup(path, sink)
            if opened:
                opened.close()
                opened = None
            if manifest["version"] > 1:
                reader.close()
                for name, expected in manifest["tables"].items():
                    got = conn.execute(psycopg.sql.SQL("SELECT count(*) FROM public.{}").format(psycopg.sql.Identifier(name))).fetchone()[0]
                    if got != expected:
                        sys.exit(f"Restore check failed: {name} has {got} rows, the backup has {expected}. Rolled back.")
        if manifest["version"] == 1:
            conninfo = psycopg.conninfo.make_conninfo(**{k: v for k, v in to.items() if k != "password"})
            pg = Tool([tool("pg_restore"), "--schema=public", "--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction",
                       "--dbname", conninfo, str(scratch / "database.dump")], to["password"])
            try:
                pg.finish()
            finally:
                pg.kill()
    except BaseException as e:
        if opened:
            opened.close()
        if created:
            shutil.rmtree(target, ignore_errors=True)
        if isinstance(e, (psycopg.Error, DamagedBackup)):
            sys.exit(f"Restore failed and was rolled back: {str(e).strip().splitlines()[0]}")
        raise
    finally:
        if scratch.exists():
            shutil.rmtree(scratch)
    if target is not None:
        print(f"Documents restored: {files} files into {target}")
    print(f"Database restored into {to['dbname']} and checked: {len(manifest['tables'])} tables, row counts match the backup."
          if manifest["version"] > 1 else f"Database restored into {to['dbname']} (old backup format: no row counts to compare).")


# ----------------------------------------------------------------- retention (reviewed)


def prune(out: Path, keep: int, min_age_days: int, approve: str | None) -> list[Path]:
    """Lists the backups outside the retention rule. Only --approve <code of exactly that list> deletes them, and only
    after the newest three backups have been opened and verified."""
    if keep < MIN_KEEP:
        sys.exit(f"--keep must be at least {MIN_KEEP}.")
    out = project_output(out, "--out")
    all_files = sorted((f for f in out.glob("ims-backup-*.imsbak") if NAME.fullmatch(f.name) and f.is_file()), key=lambda f: NAME.fullmatch(f.name).group(1))
    oldest_kept = datetime.now(timezone.utc) - timedelta(days=min_age_days)
    made = {f: datetime.strptime(NAME.fullmatch(f.name).group(1), "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc) for f in all_files}
    old = [f for f in all_files[:-keep] if made[f] < oldest_kept]
    for f in out.glob(".ims-backup-*.part"):
        print(f"  unfinished (from an interrupted run, remove by hand): {f.name}")
    print(f"{len(all_files)} backups; rule: keep the newest {keep} and everything younger than {min_age_days} days; {len(old)} outside the rule.")
    for f in old:
        print(f"  {f.name}  {f.stat().st_size // 1024} KB")
    if not old:
        return []
    code = hashlib.sha256("\n".join(f"{f.name}:{f.stat().st_size}:{f.stat().st_mtime_ns}" for f in old).encode()).hexdigest()[:12]
    if approve is None:
        print(f"Nothing deleted. After review, delete exactly this list with: prune --approve {code}")
        return []
    if approve != code:
        sys.exit("Nothing deleted: the list changed since it was reviewed. Run prune again.")
    for f in all_files[-3:]:
        check_content(f)
    with open(out / "retention.log", "a", encoding="utf-8") as log:
        for f in old:
            f.unlink()
            log.write(f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} removed {f.name} (approved {code})\n")
    print(f"Removed {len(old)} backups (recorded in retention.log).")
    return old


def main(argv: list[str]) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--env-file", help="read settings from this file (e.g. the API's backend\\.env)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("new-key")
    b = sub.add_parser("backup")
    b.add_argument("--out", type=Path, default=LOCAL_DIR / "backups")
    b.add_argument("--no-documents", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("file", type=Path)
    pr = sub.add_parser("prepare-restore")
    pr.add_argument("--admin-url", required=True)
    pr.add_argument("--name", required=True)
    r = sub.add_parser("restore")
    r.add_argument("file", type=Path)
    r.add_argument("--to-url", required=True)
    r.add_argument("--confirm-disposable", required=True, metavar="DATABASE")
    r.add_argument("--files-to", type=Path)
    n = sub.add_parser("prune")
    n.add_argument("--out", type=Path, default=LOCAL_DIR / "backups")
    n.add_argument("--keep", type=int, default=KEEP)
    n.add_argument("--min-age-days", type=int, default=MIN_AGE_DAYS)
    n.add_argument("--approve", metavar="CODE")
    a = p.parse_args(argv)
    load_env_file(a.env_file)
    if a.cmd == "new-key":
        print(Fernet.generate_key().decode())
        print("Save this key in a password manager, NOT next to the backups. Without it the backups can't be opened.", file=sys.stderr)
    elif a.cmd == "backup":
        backup(a.out, with_documents=not a.no_documents)
    elif a.cmd == "verify":
        verify(a.file)
    elif a.cmd == "prepare-restore":
        prepare_restore(a.admin_url, a.name)
    elif a.cmd == "prune":
        prune(a.out, a.keep, a.min_age_days, a.approve)
    else:
        restore(a.file, a.to_url, a.files_to, a.confirm_disposable)


if __name__ == "__main__":
    main(sys.argv[1:])
