"""Optional student photo (Module 03): check, clean, store encrypted, read back.

The picture is recognised by its content (JPEG, PNG or WebP; never by name or the type the browser claims) and drawn
again as a small JPEG. That drops camera data (place, device), comments and anything hidden behind the picture. It is kept
like every uploaded document: encrypted under FILE_STORAGE_ROOT with a random name and a "files" row, so the normal backup
(scripts/backup_db.py) covers it. It is only served through GET /students/{code}/photo after sign-in.
"""
import hashlib
import io
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile
from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from .common import now
from .config import settings
from .errors import AppError, bad, not_found
from .models import File as FileRow
from .routers.jobs import _open, _seal, _storage_root, refuse_aadhaar_document

FORMATS = ("JPEG", "PNG", "WEBP")
MAX_SIDE = 800  # pixels; enough for the profile and a printed card
MAX_PIXELS = 40_000_000  # refused before the picture is unpacked in memory
MIN_SIDE = 50


@dataclass(frozen=True)
class Photo:
    data: bytes  # cleaned JPEG


def prepare(file: UploadFile) -> Photo:
    refuse_aadhaar_document(None, Path(file.filename or "").name)
    limit = settings.student_photo_max_mb * 1024 * 1024
    raw = file.file.read(limit + 1)
    if len(raw) > limit:
        raise bad("FILE_TOO_LARGE", f"The photo must be {settings.student_photo_max_mb} MB or smaller.", "photo")
    try:
        with Image.open(io.BytesIO(raw), formats=FORMATS) as img:
            if img.width * img.height > MAX_PIXELS:
                raise bad("PHOTO_DIMENSIONS", "The photo has too many pixels. Choose a smaller one.", "photo")
            if min(img.size) < MIN_SIDE:
                raise bad("PHOTO_DIMENSIONS", f"The photo must be at least {MIN_SIDE} x {MIN_SIDE} pixels.", "photo")
            img = ImageOps.exif_transpose(img).convert("RGBA")
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            clean = Image.new("RGB", img.size, "white")  # a new picture carries none of the old one's metadata
            clean.paste(img, mask=img.getchannel("A"))
    except AppError:
        raise
    except Exception:  # whatever a damaged or forged file makes the decoder raise: it isn't a usable picture
        raise bad("FILE_TYPE_NOT_ALLOWED", "Choose a JPG, PNG or WebP photo. This file can't be read as one.", "photo") from None
    out = io.BytesIO()
    clean.save(out, "JPEG", quality=85)
    return Photo(out.getvalue())


@contextmanager
def saved(db: Session, photo: Photo | None, user_id: int) -> Iterator[int | None]:
    """Store the photo and yield its files.id. Commit inside the block: if anything in it fails, the file is removed again."""
    if photo is None:
        yield None
        return
    key = f"students/{uuid.uuid4().hex}.jpg"  # nothing from the upload or the student is used in the path
    path = _storage_root() / key
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_bytes(_seal(photo.data))
        row = FileRow(storage_key=key, original_name="student-photo.jpg", mime_type="image/jpeg", size_bytes=len(photo.data),
                      checksum=hashlib.sha256(photo.data).hexdigest(), uploaded_by=user_id)
        db.add(row)
        db.flush()
        yield row.id
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def retire(db: Session, file_id: int | None) -> None:
    """A replaced or removed photo can't be opened any more. Like other removed documents, the encrypted file stays on disk."""
    if file_id and (row := db.get(FileRow, file_id)):
        row.deleted_at = now()


def read(db: Session, file_id: int | None) -> bytes:
    row = db.get(FileRow, file_id) if file_id else None
    if row is None or row.deleted_at is not None:
        raise not_found("photo")
    path = (_storage_root() / row.storage_key).resolve()
    if _storage_root() not in path.parents or not path.is_file():
        raise not_found("photo")
    data = _open(path.read_bytes())
    if hashlib.sha256(data).hexdigest() != row.checksum:
        raise AppError(500, "DOCUMENT_CHANGED", "The stored photo doesn't match its checksum.")
    return data
