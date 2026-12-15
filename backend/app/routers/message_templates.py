"""WhatsApp message templates for enquiries (Module 02).

The Admin (templates.manage) writes the texts in English and/or Marathi and may add one picture. Staff pick an active
template, see the personalised text, and send it themselves in WhatsApp: IMS sends nothing here and never reports a
message as sent. Placeholders are replaced once, as plain text, so a value that looks like a placeholder stays text.
"""
import hashlib
import re
import uuid
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response
from pydantic import field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..common import In, OptStr, Str, apply_changes, audit, institute, now, today, user_names, user_ref
from ..db import get_db
from ..errors import AppError, bad, not_found
from ..models import Enquiry, File as FileRow, MessageTemplate
from ..ratelimit import limited
from ..security import CurrentUser, require
from .jobs import _open, _seal, _storage_root, refuse_aadhaar_document

router = APIRouter(prefix="/message-templates", tags=["message templates"])
BODY_MAX = 1000  # keeps the wa.me link reasonably short: a Marathi letter takes 9 characters in a link
IMAGE_MAX_BYTES = 2 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg": ("jpg", b"\xff\xd8\xff"), "image/png": ("png", b"\x89PNG\r\n\x1a\n")}
PLACEHOLDERS = ("Student Name", "Course Name", "Institute Name", "Institute Mobile Number", "Follow-up Date", "Enquiry ID")
_TOKEN = re.compile(r"\{([^{}]*)\}")
SAMPLE = {"Student Name": "Aarav Sharma", "Course Name": "MS-CIT", "Enquiry ID": "EQ-2026-0001"}


def check_body(v: str | None) -> str | None:
    if v is None:
        return v
    unknown = [t for t in _TOKEN.findall(v) if t not in PLACEHOLDERS]
    if unknown:
        raise ValueError(f"Unknown placeholder {{{unknown[0]}}}. Use: " + ", ".join(f"{{{p}}}" for p in PLACEHOLDERS))
    if re.search(r"[{}]", _TOKEN.sub("", v)):
        raise ValueError("A { or } bracket is not closed")
    return v


def render(body: str, values: dict[str, str | None]) -> tuple[str, list[str]]:
    """(text, placeholders without a value). One pass over the template: inserted values are never expanded again."""
    missing = sorted({t for t in _TOKEN.findall(body) if not values.get(t)})
    return _TOKEN.sub(lambda m: values.get(m[1]) or "", body), missing


def values_for(db: Session, e: Enquiry | None) -> dict[str, str | None]:
    s = institute(db)
    due = e.next_follow_up_date if e else today()
    v = {"Institute Name": s.name, "Institute Mobile Number": s.phone, "Follow-up Date": due.strftime("%d/%m/%Y") if due else None}
    if e is None:
        return SAMPLE | v
    return v | {"Student Name": " ".join(x for x in (e.title, e.student_name) if x), "Course Name": e.course.name if e.course else None,
                "Enquiry ID": e.enquiry_code}


class _Bodies(In):
    body_en: OptStr(BODY_MAX) = None
    body_mr: OptStr(BODY_MAX) = None
    _check = field_validator("body_en", "body_mr")(check_body)


class TemplateIn(_Bodies):
    name: Str(120)
    is_active: bool = True

    @model_validator(mode="after")
    def _one_language(self):
        if not self.body_en and not self.body_mr:
            raise ValueError("Write the message in English or Marathi (or both)")
        return self


class TemplatePatch(_Bodies):
    name: Str(120) | None = None
    is_active: bool | None = None


class PreviewIn(In):
    body: Str(BODY_MAX)
    enquiry_code: OptStr(40) = None
    _check = field_validator("body")(check_body)


def _get(db: Session, tid: int, lock: bool = False) -> MessageTemplate:
    stmt = select(MessageTemplate).where(MessageTemplate.id == tid)
    t = db.scalars(stmt.with_for_update() if lock else stmt).first()
    if t is None:
        raise not_found("template")
    return t


def template_out(t: MessageTemplate, names: dict) -> dict:
    return {"id": t.id, "name": t.name, "body_en": t.body_en, "body_mr": t.body_mr, "is_active": t.is_active,
            "image": {"name": t.image.original_name, "mime_type": t.image.mime_type, "size": t.image.size_bytes, "version": t.image.id} if t.image else None,
            "updated_by": user_ref(names, t.updated_by), "updated_at": t.updated_at}


def _one(db: Session, t: MessageTemplate) -> dict:
    return template_out(t, user_names(db, [t.updated_by]))


@router.get("")
def list_templates(include_inactive: bool = False, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.view"))):
    """Active templates for everyone who works with enquiries; the Admin may also list the inactive ones."""
    stmt = select(MessageTemplate).options(joinedload(MessageTemplate.image)).order_by(MessageTemplate.name)
    if not (include_inactive and user.can("templates.manage")):
        stmt = stmt.where(MessageTemplate.is_active.is_(True))
    rows = db.scalars(stmt).all()
    names = user_names(db, [t.updated_by for t in rows])
    return {"items": [template_out(t, names) for t in rows], "placeholders": list(PLACEHOLDERS), "body_max": BODY_MAX}


@router.post("", status_code=201)
def create_template(body: TemplateIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("templates.manage"))):
    t = MessageTemplate(**body.model_dump(), created_by=user.id, updated_by=user.id)
    db.add(t)
    db.flush()
    audit(db, user.id, "TEMPLATE_CREATED", "Message Template", str(t.id), f"WhatsApp template {t.name} created", after=body.model_dump())
    db.commit()
    return _one(db, t)


@router.post("/preview")
def preview(body: PreviewIn, db: Session = Depends(get_db), user: CurrentUser = Depends(require("templates.manage"))):
    """The text as a real enquiry (or sample data) would get it, also before the template is saved."""
    text, missing = render(body.body, values_for(db, _enquiry(db, body.enquiry_code) if body.enquiry_code else None))
    return {"text": text, "missing": missing}


def _enquiry(db: Session, code: str) -> Enquiry:
    e = db.scalars(select(Enquiry).options(joinedload(Enquiry.course)).where(Enquiry.enquiry_code == code, Enquiry.deleted_at.is_(None))).first()
    if e is None:
        raise not_found("enquiry")
    return e


@router.get("/{tid}/render")
def render_for(tid: int, enquiry: str, language: Literal["en", "mr"] = "en", db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.view"))):
    t = _get(db, tid)
    if not t.is_active and not user.can("templates.manage"):
        raise not_found("template")
    body = t.body_mr if language == "mr" else t.body_en
    if not body:
        raise bad("LANGUAGE_NOT_AVAILABLE", "This template has no text in that language.", "language")
    text, missing = render(body, values_for(db, _enquiry(db, enquiry)))
    return {"text": text, "missing": missing}


@router.patch("/{tid}")
def update_template(tid: int, body: TemplatePatch, db: Session = Depends(get_db), user: CurrentUser = Depends(require("templates.manage"))):
    t = _get(db, tid, lock=True)
    data = body.model_dump(exclude_unset=True)
    for key in ("name", "is_active"):
        if key in data and data[key] is None:
            data.pop(key)
    if not (data.get("body_en", t.body_en) or data.get("body_mr", t.body_mr)):
        raise bad("TEMPLATE_TEXT_REQUIRED", "Write the message in English or Marathi (or both).", "body_en")
    before, after = apply_changes(t, data)
    if after:
        t.updated_by = user.id
        audit(db, user.id, "TEMPLATE_UPDATED", "Message Template", str(t.id), f"WhatsApp template {t.name} updated", before, after)
    db.commit()
    return _one(db, t)


@router.post("/{tid}/image", dependencies=[Depends(limited("upload"))])
def upload_image(tid: int, file: UploadFile = File(...), db: Session = Depends(get_db), user: CurrentUser = Depends(require("templates.manage"))):
    """One JPG or PNG picture up to 2 MB, checked by its content (not its name) and encrypted on disk like every document."""
    t = _get(db, tid, lock=True)
    original = re.sub(r"[\x00-\x1f\\/]", "_", Path(file.filename or "picture").name)[:255]
    refuse_aadhaar_document(None, original)
    data = file.file.read(IMAGE_MAX_BYTES + 1)
    if len(data) > IMAGE_MAX_BYTES:
        raise bad("FILE_TOO_LARGE", "The picture must be 2 MB or smaller.", "file")
    mime = next((m for m, (_, magic) in IMAGE_TYPES.items() if data.startswith(magic)), None)
    if mime is None:
        raise bad("FILE_TYPE_NOT_ALLOWED", "Only JPG and PNG pictures are allowed.", "file")
    key = f"templates/{t.id}/{uuid.uuid4().hex}.{IMAGE_TYPES[mime][0]}"
    path = _storage_root() / key
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_bytes(_seal(data))
        f = FileRow(storage_key=key, original_name=original, mime_type=mime, size_bytes=len(data), checksum=hashlib.sha256(data).hexdigest(), uploaded_by=user.id)
        db.add(f)
        db.flush()
        if t.image:
            t.image.deleted_at = now()  # the replaced file stays on disk, like a removed document
        t.image, t.updated_by = f, user.id
        audit(db, user.id, "TEMPLATE_IMAGE_UPLOADED", "Message Template", str(t.id), f"Picture {original} added to WhatsApp template {t.name}")
        db.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return _one(db, t)


@router.delete("/{tid}/image")
def remove_image(tid: int, db: Session = Depends(get_db), user: CurrentUser = Depends(require("templates.manage"))):
    t = _get(db, tid, lock=True)
    if t.image:
        audit(db, user.id, "TEMPLATE_IMAGE_REMOVED", "Message Template", str(t.id), f"Picture {t.image.original_name} removed from WhatsApp template {t.name}")
        t.image.deleted_at = now()
        t.image, t.updated_by = None, user.id
        db.commit()
    return _one(db, t)


@router.get("/{tid}/image", dependencies=[Depends(limited("document"))])
def get_image(tid: int, db: Session = Depends(get_db), user: CurrentUser = Depends(require("students.view"))):
    t = _get(db, tid)
    if t.image is None or (not t.is_active and not user.can("templates.manage")):
        raise not_found("picture")
    path = (_storage_root() / t.image.storage_key).resolve()
    if _storage_root() not in path.parents or not path.is_file():
        raise not_found("picture")
    data = _open(path.read_bytes())
    if hashlib.sha256(data).hexdigest() != t.image.checksum:
        raise AppError(500, "DOCUMENT_CHANGED", "The stored picture doesn't match its checksum.")
    return Response(data, media_type=t.image.mime_type, headers={"Content-Disposition": f'inline; filename="template-{t.id}.{IMAGE_TYPES[t.image.mime_type][0]}"'})
