"""Aadhaar document storage check and cleanup (25 Nov 2026, final 26 Nov 2026; combined at Gate 3 from Dhruvank's
06f43d6 and the Gate 2 safeguards).

Updaate Computers has already approved the removal of Aadhaar collection and storage from IMS, as confirmed by the project
owner. No additional client authorization is required for this approved scope. This script checks the application-managed
document storage (FILE_STORAGE_ROOT) and the document metadata, and removes what is left:

  * Aadhaar documents: service-job documents whose type or file name says Aadhaar (Udyog Aadhaar / MSME is not one),
    including ones already deleted in the app (the app keeps their files);
  * orphan files (only with --orphans): files that look exactly like an app upload (jobs/<job id>/<32 hex>.<pdf|png|
    jpg|jpeg>), are older than 24 hours and that no row in `files` points to. The app can never show them. Anything else
    in the folder is counted and left alone.

Usage (from the backend folder, with the venv's python and the API's env file):
    .venv\\Scripts\\python scripts\\aadhaar_documents.py --env-file <file> inventory        # read only
    .venv\\Scripts\\python scripts\\aadhaar_documents.py --env-file <file> delete           # dry run: lists what would go
    .venv\\Scripts\\python scripts\\aadhaar_documents.py --env-file <file> delete --confirm --change-ref <ref> [--orphans]

Run it on the machine that holds FILE_STORAGE_ROOT for the live API. Before --confirm: take and verify an encrypted
backup (scripts/backup_db.py) and record the internal change reference (it goes into the audit entry); see
docs/DPDP_AADHAAR_REMOVAL.md. Old backups still hold the removed data until they are pruned with the reviewed
`backup_db.py prune --approve` (never automatically).

Safety: nothing is touched through a symbolic link, junction or other redirect, nor outside FILE_STORAGE_ROOT, and a
FILE_STORAGE_ROOT that is itself redirected, missing or a drive root is refused.

Printed: document id, job code, upload date, size, whether the file exists — never file names (they may hold a person's
name) and never contents. On --confirm, each Aadhaar document's file is overwritten and removed, its metadata is scrubbed
(file name, type and checksum) and the rows are marked deleted, so the job history still shows that a document existed.
Overwriting is best effort (SSDs and backups keep copies), which is why backups must also expire.
"""
import argparse
import os
import re
import sys
import time
from pathlib import Path

UPLOAD = re.compile(r"jobs/[0-9]+/[0-9a-f]{32}\.(pdf|png|jpg|jpeg)")  # app/routers/jobs.py: jobs/{job id}/{uuid4 hex}.{ext}
ORPHAN_MIN_AGE = 24 * 3600  # an upload in progress writes its file just before its row: never touch recent files

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def load_env_file(path: str | None) -> None:
    if not path:
        return
    # Gate 5A T1: app.config reads exactly this file (never a .env chosen by the working directory).
    os.environ.setdefault("IMS_ENV_FILE", str(Path(path).resolve()))
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def find_documents(db):
    from sqlalchemy import select

    from app.models import File, ServiceJob, ServiceJobDocument
    from app.routers.jobs import mentions_aadhaar

    rows = db.execute(select(ServiceJobDocument, File, ServiceJob.job_code)
                      .join(File, File.id == ServiceJobDocument.file_id)
                      .join(ServiceJob, ServiceJob.id == ServiceJobDocument.job_id)
                      .order_by(ServiceJobDocument.id)).all()
    return [(d, f, job) for d, f, job in rows if mentions_aadhaar(f"{d.document_type or ''} {f.original_name}")]


def _direct(path) -> bool:
    """True when nothing on the way to path is a symbolic link, junction, substituted drive or short (8.3) name."""
    return os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.realpath(path))


def storage_root(raw: str) -> Path:
    if not raw or not os.path.isdir(raw):
        sys.exit("FILE_STORAGE_ROOT does not exist or is not a folder.")
    if not _direct(raw):
        sys.exit("FILE_STORAGE_ROOT goes through a link, junction or other redirect; give the real folder.")
    root = Path(os.path.realpath(raw))
    if root.parent == root:
        sys.exit("FILE_STORAGE_ROOT is a drive or filesystem root; refusing.")
    return root


def inside(root: Path, path) -> bool:
    """path is a regular file strictly inside root, reached directly (no link anywhere on the way)."""
    return (_direct(path) and root in Path(os.path.realpath(path)).parents and os.path.isfile(path)
            and not os.path.islink(path))


def find_orphans(db, root: Path) -> tuple[list[Path], int]:
    """(app-upload files with no `files` row, older than ORPHAN_MIN_AGE; count of every other unreferenced file)."""
    from sqlalchemy import select

    from app.models import File

    known = {os.path.normcase(os.path.realpath(root / k)) for k in db.scalars(select(File.storage_key))}
    orphans, other, cutoff = [], 0, time.time() - ORPHAN_MIN_AGE
    for folder, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if _direct(os.path.join(folder, d))]  # junctions are not "links" to os.walk on 3.11
        for name in files:
            p = Path(folder) / name
            if os.path.normcase(os.path.realpath(p)) in known:
                continue
            if UPLOAD.fullmatch(p.relative_to(root).as_posix()) and inside(root, p) and p.stat().st_mtime < cutoff:
                orphans.append(p)
            else:
                other += 1
    return sorted(orphans), other


def shred(path: Path) -> None:
    size = path.stat().st_size
    with open(path, "r+b") as fh:  # best-effort overwrite before unlinking
        fh.write(os.urandom(size))
        fh.flush()
        os.fsync(fh.fileno())
    path.unlink()


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="Aadhaar document storage check and cleanup")
    p.add_argument("--env-file")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("inventory")
    d = sub.add_parser("delete")
    d.add_argument("--confirm", action="store_true", help="really remove (default: dry run)")
    d.add_argument("--change-ref", help="internal change reference for this removal (required with --confirm)")
    d.add_argument("--orphans", action="store_true", help="also remove orphan app-upload files (see above)")
    a = p.parse_args(argv)
    load_env_file(a.env_file)
    if a.cmd == "delete" and a.confirm and len((a.change_ref or "").strip()) < 8:
        sys.exit("--confirm needs --change-ref <internal change reference, at least 8 characters>.")

    from app.common import audit, now
    from app.config import settings
    from app.db import SessionLocal

    root = storage_root(settings.file_storage_root)
    with SessionLocal() as db:
        found = find_documents(db)
        orphans, other = find_orphans(db, root)
        total = sum(f.size_bytes or 0 for _, f, _ in found)
        print(f"Storage checked: {root}")
        print(f"Aadhaar documents: {len(found)} ({sum(1 for x, _, _ in found if x.deleted_at is None)} visible in the app, "
              f"{sum(1 for x, _, _ in found if x.deleted_at is not None)} deleted in the app), {total / 1048576:.2f} MB")
        for doc, f, job in found:
            path = (root / f.storage_key).resolve()
            exists = inside(root, path)
            print(f"  doc {doc.id:>6}  job {job:<16} uploaded {doc.created_at:%Y-%m-%d}  {f.size_bytes or 0:>9} bytes  "
                  f"file {'present' if exists else 'missing'}{'  (deleted in app)' if doc.deleted_at else ''}")
        with_orphans = a.cmd == "delete" and a.orphans
        print(f"Orphan app uploads (no database row, older than 24 h): {len(orphans)}, "
              f"{sum(o.stat().st_size for o in orphans) / 1048576:.2f} MB{'' if with_orphans else ' (removed only with --orphans)'}")
        print(f"Other files without a database row (never touched by this script): {other}")
        if a.cmd == "inventory":
            return 0
        if not a.confirm:
            print("\nDry run: nothing removed. Take and verify a backup, then add --confirm --change-ref <ref>.")
            return 0

        removed, skipped = 0, 0
        for doc, f, job in found:
            path = root / f.storage_key
            if os.path.lexists(path) and not inside(root, path):
                print(f"  doc {doc.id}: storage path is outside FILE_STORAGE_ROOT or redirected, skipped (check by hand)")
                skipped += 1
                continue
            if os.path.isfile(path):
                shred(path)
                removed += 1
            t = now()
            ext = f.original_name.rsplit(".", 1)[-1].lower() if "." in f.original_name else "bin"
            ext = ext if ext in ("pdf", "png", "jpg", "jpeg") else "bin"   # never keep any part of the old name
            f.original_name = f"removed.{ext}"[:255]      # the old name could hold a person's name
            f.checksum = None
            f.deleted_at = f.deleted_at or t
            doc.document_type = "Removed document"
            doc.deleted_at = doc.deleted_at or t
        gone = 0
        for o in (orphans if a.orphans else []):
            if inside(root, o):  # checked again right before removal
                shred(o)
                gone += 1
        done = len(found) - skipped
        audit(db, None, "AADHAAR_DOCUMENTS_DELETED", "Service Job", "documents",
              f"Aadhaar document cleanup: {done} documents ({removed} files) and {gone} orphan files removed",
              after={"documents": done, "files_removed": removed, "skipped": skipped, "orphan_files_removed": gone,
                     "change_reference": a.change_ref.strip()})
        db.commit()
        print(f"\nRemoved: {removed} Aadhaar document files ({done} rows scrubbed and marked deleted, {skipped} skipped) and "
              f"{gone} orphan files. Audit entry written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
