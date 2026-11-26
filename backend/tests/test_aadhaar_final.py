"""Final Aadhaar removal (26 Nov 2026, Dhruvank's 06f43d6, combined at Gate 3): no Aadhaar in the schema or code paths,
the destructive migration keeps the internal change-reference gate, and backups are never deleted automatically
(Gate 2's reviewed prune stays; the automatic BACKUP_KEEP_DAYS expiry of 06f43d6 was not taken)."""
import importlib.util
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import models
from app.config import Settings

AADHAAR = re.compile(r"(aadhaa?r|aadhar|adhaar|adhar|uidai)", re.I)
ROOT = Path(__file__).resolve().parents[1]


def test_no_model_maps_an_aadhaar_column():
    found = [f"{t.name}.{c.name}" for t in models.Base.metadata.sorted_tables for c in t.columns
             if AADHAAR.search(c.name) and "udyog" not in c.name.lower()]
    assert found == []


def test_no_aadhaar_specific_crypto_or_reveal_left():
    from app import common
    for name in ("aadhaar_hash", "aadhaar_decrypt", "aadhaar_mask", "aadhaar_columns", "OptAadhaar"):
        assert not hasattr(common, name), name
    assert "aadhaar_hash_key" not in Settings.model_fields
    app_src = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "app").rglob("*.py"))
    assert not re.search(r"/aadhaar[\"'/]", app_src)                 # no reveal routes
    assert "aadhaar_ciphertext" not in app_src and "aadhaar_lookup_hash" not in app_src and "aadhaar_last4" not in app_src


def test_final_migration_is_guarded_and_drops_only_the_six_columns():
    sql = (ROOT / "sql" / "2026-11-26_aadhaar_final_removal.sql").read_text(encoding="utf-8")
    assert sql.count("BEGIN;") == 1 and "COMMIT;" in sql
    assert "Stopped, nothing changed" in sql                          # preflight stops on values / unrelated dependents
    assert " CASCADE" not in sql.upper()                              # RESTRICT only: never takes unrelated objects with it
    dropped = re.findall(r"DROP COLUMN IF EXISTS (\w+)", sql)
    assert sorted(dropped) == sorted(["aadhaar_ciphertext", "aadhaar_last4", "aadhaar_lookup_hash"] * 2)
    assert re.findall(r"ALTER TABLE public\.(\w+)\s+DROP COLUMN", sql) == ["students", "enquiries"]
    assert "DELETE FROM" not in sql.upper() and "UPDATE public." not in sql   # no rows changed
    assert not (ROOT / "sql" / "2026-11-25_aadhaar_DELETE_requires_approval.sql").exists()
    assert not (ROOT / "sql" / "2026-11-25_aadhaar_block_new_values.sql").exists()
    gate = sql.index("IMS_AADHAAR_DELETION_NOT_APPROVED")                 # Gate 2 change-reference gate, kept
    assert gate < sql.index("LOCK TABLE") < sql.index("DROP COLUMN") and "'change_reference'" in sql
    assert "CREATE EVENT TRIGGER" not in sql                            # optional guard lives in its own file
    assert "ims_refuse_aadhaar_file_name" in sql                         # Gate 2 rename guard, kept


def _load_backup_module():
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("backup_db_gate3", ROOT / "scripts" / "backup_db.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_backups(folder: Path, ages_days: list[int]) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for age in ages_days:
        stamp = (datetime.now() - timedelta(days=age)).strftime("%Y%m%d-%H%M%S")
        f = folder / f"ims-backup-{stamp}.imsbak"
        f.write_bytes(b"x")
        out.append(f)
    return out


def test_backups_are_never_deleted_automatically(tmp_path, monkeypatch, capsys):
    """A 30-day policy is a recommendation for the reviewed prune; nothing expires on its own (BACKUP_KEEP_DAYS ignored)."""
    mod = _load_backup_module()
    monkeypatch.setenv("BACKUP_KEEP_DAYS", "1")
    files = _fake_backups(tmp_path / "backups", [90, 60, 45, 31, 20, 10, 5, 3, 2, 1])
    assert mod.prune(tmp_path / "backups", 7, 30, None) == []            # lists 3, deletes none without --approve
    assert all(f.exists() for f in files)
    assert "prune --approve" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="list changed"):
        mod.prune(tmp_path / "backups", 7, 30, "000000000000")
    assert all(f.exists() for f in files)
    src = (ROOT / "scripts" / "backup_db.py").read_text(encoding="utf-8")
    assert "BACKUP_KEEP_DAYS" not in src and "prune(out)" not in src


def test_document_cleanup_needs_a_change_reference(monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import aadhaar_documents as D
    for argv in (["delete", "--confirm"], ["delete", "--confirm", "--change-ref", "short"]):
        with pytest.raises(SystemExit, match="--change-ref"):
            D.main(argv)
