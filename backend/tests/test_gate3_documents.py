"""Gate 3 (26 Nov 2026): scripts/aadhaar_documents.py, combined from Dhruvank's 06f43d6 (orphan files, metadata scrub) and
the Gate 2 safeguards. Synthetic files only, in a throwaway storage folder under _local/tmp."""
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import AuditLog, File, ServiceJob, ServiceJobDocument

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import aadhaar_documents as D  # noqa: E402

WINDOWS = os.name == "nt"
OLD = time.time() - 3 * 86400


def junction(link: Path, target: Path) -> Path:
    if WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)
    return link


def put(root: Path, rel: str, data=b"%PDF-synthetic", old=True) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    if old:
        os.utime(p, (OLD, OLD))
    return p


def upload_key(job_id, ext="pdf"):
    return f"jobs/{job_id}/{uuid.uuid4().hex}.{ext}"


def add_document(job_id, key, name, kind):
    with SessionLocal() as db:
        f = File(storage_key=key, original_name=name, mime_type="application/pdf", size_bytes=14)
        db.add(f)
        db.flush()
        d = ServiceJobDocument(job_id=job_id, file_id=f.id, document_type=kind)
        db.add(d)
        db.commit()
        return d.id, f.id


@pytest.fixture
def world(job, tmp_path, monkeypatch):
    root, outside = tmp_path / "storage", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    monkeypatch.setattr(settings, "file_storage_root", str(root))
    with SessionLocal() as db:
        jid = db.scalar(select(ServiceJob.id).where(ServiceJob.job_code == job["code"]))
    w = {"root": root, "outside": outside, "jid": jid}
    k = upload_key(jid)
    w["aadhaar"] = (put(root, k), *add_document(jid, k, "ramesh aadhaar card.pdf", "Aadhaar Card"))
    k = upload_key(jid)
    w["pan"] = (put(root, k), *add_document(jid, k, "pan.pdf", "PAN Card"))
    k = upload_key(jid)
    w["udyog"] = (put(root, k), *add_document(jid, k, "udyog aadhaar certificate.pdf", "Udyog Aadhaar"))
    w["orphan_old"] = put(root, upload_key(jid))
    w["orphan_new"] = put(root, upload_key(jid), old=False)                # an upload in progress: never touched
    w["other"] = [put(root, "notes.txt"), put(root, f"jobs/{jid}/scan-1.pdf"), put(root, "backup/ims.pdf")]
    w["far"] = put(outside, f"jobs/{jid}/{uuid.uuid4().hex}.pdf")          # reachable only through the junction below
    junction(root / "linked", outside)
    k = f"linked/jobs/{jid}/{uuid.uuid4().hex}.pdf"
    w["far_doc"] = (put(root, k), *add_document(jid, k, "aadhar.pdf", "Aadhar"))  # an Aadhaar row whose file sits behind a link
    yield w
    os.rmdir(root / "linked") if WINDOWS else (root / "linked").unlink()


def present(w):
    return {name: (p[0] if isinstance(p, tuple) else p).exists() for name, p in w.items() if name in (
        "aadhaar", "pan", "udyog", "orphan_old", "orphan_new", "far", "far_doc")} | {"other": all(p.exists() for p in w["other"])}


ALL_THERE = {"aadhaar": True, "pan": True, "udyog": True, "orphan_old": True, "orphan_new": True, "far": True, "far_doc": True, "other": True}


def test_inventory_and_dry_run_change_nothing(world, capsys):
    assert D.main(["inventory"]) == 0
    assert D.main(["delete"]) == 0
    assert D.main(["delete", "--orphans"]) == 0
    out = capsys.readouterr().out
    assert present(world) == ALL_THERE
    assert "Aadhaar documents: 2" in out and "Orphan app uploads (no database row, older than 24 h): 1" in out
    assert "ramesh" not in out and "aadhaar card.pdf" not in out  # file names are never printed


def test_confirm_removes_only_aadhaar_documents_and_old_orphans(world, capsys):
    assert D.main(["delete", "--confirm", "--change-ref", "TEST-CHANGE-001", "--orphans"]) == 0
    assert present(world) == ALL_THERE | {"aadhaar": False, "orphan_old": False}
    assert world["far"].read_bytes() == b"%PDF-synthetic"                 # nothing behind the junction was opened
    with SessionLocal() as db:
        f = db.get(File, world["aadhaar"][2])
        d = db.get(ServiceJobDocument, world["aadhaar"][1])
        assert (f.original_name, f.checksum, d.document_type) == ("removed.pdf", None, "Removed document")
        assert f.deleted_at and d.deleted_at
        assert db.get(ServiceJobDocument, world["pan"][1]).deleted_at is None
        assert db.get(ServiceJobDocument, world["udyog"][1]).deleted_at is None   # Udyog Aadhaar (MSME) is kept
        assert db.get(File, world["far_doc"][2]).original_name == "aadhar.pdf"    # skipped: reported for a manual check
        entry = db.scalars(select(AuditLog).where(AuditLog.action == "AADHAAR_DOCUMENTS_DELETED")).one()
        assert entry.after_data == {"documents": 1, "files_removed": 1, "skipped": 1, "orphan_files_removed": 1,
                                    "change_reference": "TEST-CHANGE-001"}
        assert "ramesh" not in str(entry.summary) + str(entry.after_data)
    assert "skipped (check by hand)" in capsys.readouterr().out


def test_orphans_stay_without_the_orphans_flag(world):
    assert D.main(["delete", "--confirm", "--change-ref", "TEST-CHANGE-001"]) == 0
    assert present(world) == ALL_THERE | {"aadhaar": False}


def test_a_redirected_or_missing_storage_root_is_refused(world, tmp_path, monkeypatch):
    for bad in (junction(tmp_path / "root-link", world["root"]), tmp_path / "missing", Path(Path.cwd().anchor)):
        monkeypatch.setattr(settings, "file_storage_root", str(bad))
        with pytest.raises(SystemExit, match="FILE_STORAGE_ROOT"):
            D.main(["delete", "--confirm", "--change-ref", "TEST-CHANGE-001", "--orphans"])
    os.rmdir(tmp_path / "root-link") if WINDOWS else (tmp_path / "root-link").unlink()
    assert present(world) == ALL_THERE
