"""WhatsApp message templates (Module 02, categories since Module 08).

The Admin (templates.manage) writes the texts in English and/or Marathi and may add one picture. Staff pick an active
template, see the personalised text, and send it themselves in WhatsApp: IMS sends nothing here and never reports a
message as sent. Placeholders are replaced once, as plain text, so a value that looks like a placeholder stays text.

Module 08: every template has a category (enquiry follow-up, fee reminder, admission confirmation, payment receipt, batch
reminder, service bill). The category decides which placeholders the text may use and where staff can pick it
(app/communication.py renders it for a student, receipt or bill). The Marathi text must be written in Devanagari and the
English text must not be; the Admin's default footer (Settings -> Communication) is added to every rendered message.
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
from ..security import CurrentUser, get_current_user, require
from .jobs import _open, _seal, _storage_root, refuse_aadhaar_document

router = APIRouter(prefix="/message-templates", tags=["message templates"])
BODY_MAX = 1000  # keeps the wa.me link reasonably short: a Marathi letter takes 9 characters in a link
IMAGE_MAX_BYTES = 2 * 1024 * 1024
IMAGE_TYPES = {"image/jpeg": ("jpg", b"\xff\xd8\xff"), "image/png": ("png", b"\x89PNG\r\n\x1a\n")}
PLACEHOLDERS = ("Student Name", "Course Name", "Institute Name", "Institute Mobile Number", "Follow-up Date", "Enquiry ID")  # enquiry
INSTITUTE_FIELDS = ("Institute Name", "Institute Mobile Number")
Category = Literal["enquiry_follow_up", "fee_reminder", "admission_confirmation", "payment_receipt", "batch_reminder", "service_bill"]
# Module 08: label, where it is used, and the placeholders its text may use (the institute's two are allowed everywhere).
CATEGORIES: dict[str, dict] = {
    "enquiry_follow_up": {"label": "Enquiry follow-up", "context": "enquiry",
                          "placeholders": ("Student Name", "Parent Name", "Course Name", "Follow-up Date", "Enquiry ID")},
    "fee_reminder": {"label": "Fee reminder", "context": "student",
                     "placeholders": ("Student Name", "Parent Name", "Student ID", "Course Name", "Batch Name", "Amount", "Due Date", "Balance")},
    "admission_confirmation": {"label": "Admission confirmation", "context": "student",
                               "placeholders": ("Student Name", "Parent Name", "Student ID", "Course Name", "Batch Name", "Batch Time",
                                                "Admission Date", "Amount", "Balance")},
    "payment_receipt": {"label": "Payment receipt", "context": "receipt",
                        "placeholders": ("Student Name", "Parent Name", "Student ID", "Course Name", "Amount", "Receipt Number", "Balance", "Due Date")},
    "batch_reminder": {"label": "Batch reminder", "context": "student",
                       "placeholders": ("Student Name", "Parent Name", "Course Name", "Batch Name", "Batch Time")},
    "service_bill": {"label": "Service bill message", "context": "bill",
                     "placeholders": ("Customer Name", "Bill Number", "Amount", "Balance")},
}
_TOKEN = re.compile(r"\{([^{}]*)\}")
TEMPLATE_USERS = ("students.view", "reminders.view", "receipts.view_print", "service_bill.create")  # who may list templates
SAMPLE = {"Student Name": "Aarav Sharma", "Course Name": "MS-CIT", "Enquiry ID": "EQ-2026-0001", "Parent Name": "Rajesh Sharma",
          "Student ID": "UC-2026-0001", "Batch Name": "Morning 8-9", "Batch Time": "08:00 AM – 09:00 AM, Mon-Sat", "Amount": "₹1,500.00",
          "Due Date": "05/01/2027", "Balance": "₹4,500.00", "Receipt Number": "RCP-2026-0001", "Admission Date": "01/12/2026",
          "Customer Name": "Sunita Patil", "Bill Number": "SB-2026-0001", "Follow-up Date": "05/01/2027"}
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN = re.compile(r"[A-Za-z]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def allowed(category: str) -> tuple[str, ...]:
    return CATEGORIES[category]["placeholders"] + INSTITUTE_FIELDS


ANY_PLACEHOLDER = tuple(dict.fromkeys(p for k in CATEGORIES for p in allowed(k)))


def check_body(v: str | None, category: str | None = "enquiry_follow_up") -> str | None:
    """Placeholders of the category (None: any known placeholder), closed brackets, no control characters."""
    if v is None:
        return v
    names = allowed(category) if category else ANY_PLACEHOLDER
    unknown = [t for t in _TOKEN.findall(v) if t not in names]
    if unknown and category:
        raise ValueError(f"Unknown placeholder {{{unknown[0]}}} for a {CATEGORIES[category]['label'].lower()} template. Use: "
                         + ", ".join(f"{{{p}}}" for p in names))
    if unknown:
        raise ValueError(f"Unknown placeholder {{{unknown[0]}}}")
    if re.search(r"[{}]", _TOKEN.sub("", v)):
        raise ValueError("A { or } bracket is not closed")
    if _CONTROL.search(v):
        raise ValueError("The text contains a control character")
    return v


def check_language(text: str | None, language: str, need_letters: bool = True) -> str | None:
    """Module 08: the Marathi text is written in Devanagari (a footer may be placeholders only); the English text has no
    Devanagari. Placeholders don't count (a filled-in name may be in either script)."""
    if not text:
        return text
    words = _TOKEN.sub("", text)
    if language == "mr" and need_letters and not _DEVANAGARI.search(words):
        raise ValueError("Write the Marathi message in Marathi (Devanagari) letters")
    if language == "mr" and _LATIN.search(words) and not _DEVANAGARI.search(words):
        raise ValueError("Write the Marathi message in Marathi (Devanagari) letters")
    if language == "en" and _DEVANAGARI.search(words):
        raise ValueError("Write the English message in English letters; put Marathi text in the Marathi message")
    return text


def render(body: str, values: dict[str, str | None]) -> tuple[str, list[str]]:
    """(text, placeholders without a value). One pass over the template: inserted values are never expanded again."""
    missing = sorted({t for t in _TOKEN.findall(body) if not values.get(t)})
    return _TOKEN.sub(lambda m: values.get(m[1]) or "", body), missing


def institute_values(db: Session) -> dict[str, str | None]:
    s = institute(db)
    return {"Institute Name": s.name, "Institute Mobile Number": s.phone}


def values_for(db: Session, e: Enquiry | None) -> dict[str, str | None]:
    due = e.next_follow_up_date if e else today()
    v = institute_values(db) | {"Follow-up Date": due.strftime("%d/%m/%Y") if due else None}
    if e is None:
        return SAMPLE | v
    return v | {"Student Name": " ".join(x for x in (e.title, e.student_name) if x), "Course Name": e.course.name if e.course else None,
                "Enquiry ID": e.enquiry_code, "Parent Name": None}  # an enquiry records the parent's number, not the name


def with_footer(db: Session, text: str, language: str, values: dict[str, str | None]) -> str:
    """Module 08: the Admin's default footer for that language, filled in with the same values (institute name, mobile)."""
    s = institute(db)
    footer = s.whatsapp_footer_mr if language == "mr" else s.whatsapp_footer_en
    if not footer:
        return text
    return f"{text}\n\n{render(footer, values)[0]}"


def _validate(category: str, body_en: str | None, body_mr: str | None) -> None:
    for key, lang, body in (("body_en", "en", body_en), ("body_mr", "mr", body_mr)):
        try:
            check_body(body, category)
            check_language(body, lang)
        except ValueError as x:
            raise bad("TEMPLATE_TEXT_INVALID", str(x), key)


def _body_validator(cls, v: str | None, info):
    """422 with the field name, as before Module 08. With a category: its placeholders; without (PATCH): any known one -
    the endpoint then checks the stored category."""
    check_body(v, info.data.get("category"))
    return check_language(v, "mr" if info.field_name == "body_mr" else "en")


class TemplateIn(In):
    name: Str(120)
    category: Category = "enquiry_follow_up"  # clients before Module 08 only made enquiry templates
    body_en: OptStr(BODY_MAX) = None
    body_mr: OptStr(BODY_MAX) = None
    is_active: bool = True
    _check = field_validator("body_en", "body_mr")(_body_validator)

    @model_validator(mode="after")
    def _one_language(self):
        if not self.body_en and not self.body_mr:
            raise ValueError("Write the message in English or Marathi (or both)")
        return self


class TemplatePatch(In):
    name: Str(120) | None = None
    category: Category | None = None
    body_en: OptStr(BODY_MAX) = None
    body_mr: OptStr(BODY_MAX) = None
    is_active: bool | None = None
    _check = field_validator("body_en", "body_mr")(_body_validator)


class PreviewIn(In):
    category: Category = "enquiry_follow_up"
    language: Literal["en", "mr"] | None = None
    body: Str(BODY_MAX)
    enquiry_code: OptStr(40) = None

    @field_validator("body")
    @classmethod
    def _check(cls, v, info):
        check_body(v, info.data.get("category") or "enquiry_follow_up")
        return check_language(v, info.data["language"]) if info.data.get("language") else v


def _get(db: Session, tid: int, lock: bool = False) -> MessageTemplate:
    stmt = select(MessageTemplate).where(MessageTemplate.id == tid)
    t = db.scalars(stmt.with_for_update() if lock else stmt).first()
    if t is None:
        raise not_found("template")
    return t


def template_out(t: MessageTemplate, names: dict) -> dict:
    return {"id": t.id, "name": t.name, "category": t.category, "body_en": t.body_en, "body_mr": t.body_mr, "is_active": t.is_active,
            "image": {"name": t.image.original_name, "mime_type": t.image.mime_type, "size": t.image.size_bytes, "version": t.image.id} if t.image else None,
            "updated_by": user_ref(names, t.updated_by), "updated_at": t.updated_at}


def _one(db: Session, t: MessageTemplate) -> dict:
    return template_out(t, user_names(db, [t.updated_by]))


def categories_out() -> list[dict]:
    return [{"value": k, "label": v["label"], "placeholders": list(allowed(k))} for k, v in CATEGORIES.items()]


@router.get("")
def list_templates(include_inactive: bool = False, category: Category | None = None, db: Session = Depends(get_db),
                   user: CurrentUser = Depends(get_current_user)):
    """Active templates (optionally of one category) for everyone who writes messages: enquiries and students, fee reminders,
    receipts or service bills; the Admin may also list the inactive ones. "placeholders" stays the enquiry list for clients
    before Module 08."""
    if not any(user.can(p) for p in TEMPLATE_USERS):
        raise AppError(403, "FORBIDDEN", "You do not have permission for this action.")
    stmt = select(MessageTemplate).options(joinedload(MessageTemplate.image)).order_by(MessageTemplate.name)
    if not (include_inactive and user.can("templates.manage")):
        stmt = stmt.where(MessageTemplate.is_active.is_(True))
    if category:
        stmt = stmt.where(MessageTemplate.category == category)
    rows = db.scalars(stmt).all()
    names = user_names(db, [t.updated_by for t in rows])
    return {"items": [template_out(t, names) for t in rows], "placeholders": list(allowed(category or "enquiry_follow_up")),
            "categories": categories_out(), "body_max": BODY_MAX}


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
    e = _enquiry(db, body.enquiry_code) if body.enquiry_code and body.category == "enquiry_follow_up" else None
    values = values_for(db, e) if e else SAMPLE | institute_values(db)
    text, missing = render(body.body, values)
    return {"text": with_footer(db, text, body.language or "en", values), "missing": missing}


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
    if t.category != "enquiry_follow_up":
        raise bad("TEMPLATE_WRONG_CATEGORY", "This template is not an enquiry follow-up template.", "template_id")
    body = t.body_mr if language == "mr" else t.body_en
    if not body:
        raise bad("LANGUAGE_NOT_AVAILABLE", "This template has no text in that language.", "language")
    values = values_for(db, _enquiry(db, enquiry))
    text, missing = render(body, values)
    return {"text": with_footer(db, text, language, values), "missing": missing}


@router.patch("/{tid}")
def update_template(tid: int, body: TemplatePatch, db: Session = Depends(get_db), user: CurrentUser = Depends(require("templates.manage"))):
    t = _get(db, tid, lock=True)
    data = body.model_dump(exclude_unset=True)
    for key in ("name", "is_active"):
        if key in data and data[key] is None:
            data.pop(key)
    if not (data.get("body_en", t.body_en) or data.get("body_mr", t.body_mr)):
        raise bad("TEMPLATE_TEXT_REQUIRED", "Write the message in English or Marathi (or both).", "body_en")
    # the stored texts are checked again when the category changes (placeholders differ per category)
    _validate(data.get("category", t.category), data.get("body_en", t.body_en), data.get("body_mr", t.body_mr))
    before, after = apply_changes(t, data)
    if after:
        t.updated_by = user.id
        switched = set(after) == {"is_active"}
        action = ("TEMPLATE_ACTIVATED" if t.is_active else "TEMPLATE_DEACTIVATED") if switched else "TEMPLATE_UPDATED"
        what = ("switched on" if t.is_active else "switched off") if switched else "updated"
        audit(db, user.id, action, "Message Template", str(t.id), f"WhatsApp template {t.name} {what}", before, after)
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
