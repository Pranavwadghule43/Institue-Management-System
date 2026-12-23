"""ORM definitions for the IMS PostgreSQL schema.

Never call metadata.create_all() against the shared database. Tests use it on a
throwaway local Postgres only. tests/test_schema_drift.py checks these models
against the live schema.
"""
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    JSON, BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Identity, Index, Integer,
    Numeric, SmallInteger, String, Text, Time, UniqueConstraint, Uuid, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

MONEY = Numeric(12, 2)
JSONDOC = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class WhatsAppDocumentDelivery(Base):
    __tablename__ = "whatsapp_document_deliveries"
    __table_args__ = (
        CheckConstraint("document_type IN ('receipt', 'bill')", name="whatsapp_delivery_document_type"),
        CheckConstraint("status IN ('pending', 'submitted', 'sent', 'delivered', 'read', 'failed')", name="whatsapp_delivery_status"),
        CheckConstraint("recipient ~ '^[1-9][0-9]{7,14}$'", name="whatsapp_delivery_recipient"),
        Index("whatsapp_delivery_active_doc", "document_type", "document_code", unique=True, postgresql_where=text("status <> 'failed'")),
        Index("whatsapp_delivery_history", "document_type", "document_code", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    document_type: Mapped[str] = mapped_column(String(12))
    document_code: Mapped[str] = mapped_column(String(40))
    recipient: Mapped[str] = mapped_column(String(15))
    consent_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    provider_timestamp: Mapped[int | None] = mapped_column(BigInteger)
    provider_message_id: Mapped[str | None] = mapped_column(String(255), unique=True)
    status: Mapped[str] = mapped_column(String(12))
    result_code: Mapped[str | None] = mapped_column(String(50))


def pk():
    return mapped_column(BigInteger, Identity(), primary_key=True)


def fk(target: str, nullable: bool = True, **kw):
    return mapped_column(BigInteger, ForeignKey(target, **kw), nullable=nullable)


def created():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def updated():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)


def ts():
    return mapped_column(DateTime(timezone=True), nullable=True)


# ----------------------------------------------------------------- security / accounts

class AccountLimit(Base):
    __tablename__ = "account_limits"
    __table_args__ = (
        CheckConstraint("id = 1", name="account_limits_id_check"),
        CheckConstraint("max_admin = 1", name="account_limits_max_admin_check"),
        CheckConstraint("max_staff = 4", name="account_limits_max_staff_check"),
    )
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default=text("1"))
    max_admin: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    max_staff: Mapped[int] = mapped_column(Integer, server_default=text("4"))
    updated_at: Mapped[datetime] = updated()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('ADMIN', 'STAFF')", name="users_role_check"),
        Index("idx_users_role", "role"),
    )
    id: Mapped[int] = pk()
    username: Mapped[str] = mapped_column(String(100), unique=True)
    full_name: Mapped[str] = mapped_column(String(160))
    mobile: Mapped[str | None] = mapped_column(String(20))
    designation: Mapped[str | None] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(12))
    password_hash: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    failed_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[datetime | None] = ts()
    last_login_at: Mapped[datetime | None] = ts()
    # 23 Nov security patches (backend/sql/2026-11-23_security_patches.sql): forced change of temporary passwords, and
    # the Admin's one-time recovery key for a forgotten password (scrypt hash only; the key itself is shown once).
    must_change_password: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    recovery_key_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()
    deleted_at: Mapped[datetime | None] = ts()


class Permission(Base):
    __tablename__ = "permissions"
    id: Mapped[int] = pk()
    code: Mapped[str] = mapped_column(String(120), unique=True)
    description: Mapped[str | None] = mapped_column(Text)
    admin_only: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class UserPermission(Base):
    __tablename__ = "user_permissions"
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    permission_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True)
    granted_at: Mapped[datetime] = created()


class UserSession(Base):
    __tablename__ = "user_sessions"
    id: Mapped[int] = pk()
    user_id: Mapped[int] = fk("users.id", nullable=False)
    token_hash: Mapped[str] = mapped_column(String(200), unique=True)
    created_at: Mapped[datetime] = created()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = ts()
    last_activity_at: Mapped[datetime | None] = ts()


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    id: Mapped[int] = pk()
    username: Mapped[str] = mapped_column(String(100))
    succeeded: Mapped[bool] = mapped_column(Boolean)
    attempted_at: Mapped[datetime] = created()
    ip_address: Mapped[str | None] = mapped_column(String(64))


class SecurityRateLimit(Base):
    """Shared counters of app/throttle.py (backend/sql/2026-11-25_security_rate_limits.sql). Digests only, no addresses."""
    __tablename__ = "security_rate_limits"
    __table_args__ = (
        CheckConstraint("hits > 0", name="security_rate_limits_hits_check"),
        Index("idx_security_rate_limits_window", "window_start"),
    )
    bucket: Mapped[str] = mapped_column(String(40), primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    hits: Mapped[int] = mapped_column(Integer)


# ----------------------------------------------------------------- settings / ids / files

class InstituteSettings(Base):
    __tablename__ = "institute_settings"
    __table_args__ = (CheckConstraint("id = 1", name="institute_settings_id_check"),)
    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default=text("1"))
    name: Mapped[str | None] = mapped_column(String(180))
    tagline: Mapped[str | None] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(String(30))
    email: Mapped[str | None] = mapped_column(String(255))
    fee_receipt_prefix: Mapped[str] = mapped_column(String(20), server_default=text("'RCP'"))
    service_bill_prefix: Mapped[str] = mapped_column(String(20), server_default=text("'SB'"))
    receipt_heading: Mapped[str | None] = mapped_column(String(255))
    receipt_footer: Mapped[str | None] = mapped_column(Text)
    service_bill_footer: Mapped[str | None] = mapped_column(Text)
    service_bill_account_note: Mapped[str | None] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(String(64), server_default=text("'Asia/Kolkata'"))
    # Module 08 (sql/2026-12-24_communication_module_08.sql): default footer added to every WhatsApp template message
    whatsapp_footer_en: Mapped[str | None] = mapped_column(Text)
    whatsapp_footer_mr: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = updated()


class NumberSequence(Base):
    __tablename__ = "number_sequences"
    __table_args__ = (
        UniqueConstraint("entity_type", "period_key", name="number_sequences_entity_type_period_key_key"),
        CheckConstraint("next_value > 0", name="number_sequences_next_value_check"),
        CheckConstraint("width >= 1 AND width <= 12", name="number_sequences_width_check"),
    )
    id: Mapped[int] = pk()
    entity_type: Mapped[str] = mapped_column(String(50))
    period_key: Mapped[str] = mapped_column(String(12), server_default=text("'GLOBAL'"))
    next_value: Mapped[int] = mapped_column(BigInteger)
    prefix: Mapped[str] = mapped_column(String(20))
    width: Mapped[int] = mapped_column(SmallInteger, server_default=text("4"))


class File(Base):
    __tablename__ = "files"
    __table_args__ = (CheckConstraint("size_bytes >= 0", name="files_size_bytes_check"),)
    id: Mapped[int] = pk()
    storage_key: Mapped[str] = mapped_column(String(300), unique=True)
    original_name: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    checksum: Mapped[str | None] = mapped_column(String(128))
    uploaded_by: Mapped[int | None] = fk("users.id")
    created_at: Mapped[datetime] = created()
    deleted_at: Mapped[datetime | None] = ts()


# ----------------------------------------------------------------- academics / admissions

class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (CheckConstraint("fee >= 0", name="courses_fee_check"),)
    id: Mapped[int] = pk()
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    duration: Mapped[str | None] = mapped_column(String(80))
    fee: Mapped[Decimal] = mapped_column(MONEY, server_default=text("0"))
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()
    deleted_at: Mapped[datetime | None] = ts()


class CourseSubtype(Base):
    __tablename__ = "course_subtypes"
    __table_args__ = (
        UniqueConstraint("course_id", "name", name="course_subtypes_course_id_name_key"),
        UniqueConstraint("course_id", "id", name="course_subtypes_course_id_id_key"),
        CheckConstraint("fee >= 0 AND fee <> 'NaN'::numeric", name="course_subtypes_fee_check"),
    )
    id: Mapped[int] = pk()
    course_id: Mapped[int] = fk("courses.id", nullable=False)
    name: Mapped[str] = mapped_column(String(150))
    fee: Mapped[Decimal | None] = mapped_column(MONEY)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = created()


class SeatLimit(Base):
    """Module 04: the institute's computers in one hour of the day, shared by all courses and days (course_id NULL).
    Rows with a course_id are not used (per-course pools were not approved, 21 Dec 2026); the column stays. See app/seats.py."""
    __tablename__ = "seat_limits"
    __table_args__ = (
        UniqueConstraint("course_id", "hour", name="seat_limits_course_id_hour_key", postgresql_nulls_not_distinct=True),
        CheckConstraint("hour BETWEEN 8 AND 21", name="seat_limits_hour_check"),
        CheckConstraint("seats BETWEEN 0 AND 1000", name="seat_limits_seats_check"),
    )
    id: Mapped[int] = pk()
    course_id: Mapped[int | None] = fk("courses.id")
    hour: Mapped[int] = mapped_column(SmallInteger)  # 8 = 8-9 AM ... 21 = 9-10 PM
    seats: Mapped[int | None] = mapped_column(Integer)  # NULL = not set: only batch capacities count (cleared, never deleted)
    updated_by: Mapped[int | None] = fk("users.id")
    updated_at: Mapped[datetime] = updated()


class TimeSlot(Base):
    __tablename__ = "time_slots"
    __table_args__ = (
        CheckConstraint("capacity > 0", name="time_slots_capacity_check"),
        CheckConstraint("start_time >= '08:00:00' AND end_time <= '22:00:00' AND end_time > start_time", name="time_slots_check"),  # 10 PM since Module 04
        ForeignKeyConstraint(["course_id", "course_subtype_id"], ["course_subtypes.course_id", "course_subtypes.id"],
                             name="time_slots_course_subtype_fk"),
    )
    id: Mapped[int] = pk()
    course_id: Mapped[int] = fk("courses.id", nullable=False)
    course_subtype_id: Mapped[int | None] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(120))
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    days_of_week: Mapped[str] = mapped_column(String(100))
    faculty_name: Mapped[str | None] = mapped_column(String(140))
    capacity: Mapped[int] = mapped_column(Integer)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = created()

    course: Mapped[Course] = relationship()
    course_subtype: Mapped[CourseSubtype | None] = relationship(viewonly=True)


class Enquiry(Base):
    __tablename__ = "enquiries"
    __table_args__ = (
        CheckConstraint("status IN ('New', 'Pending', 'Follow-Up', 'Converted', 'Not Interested')", name="enquiries_status_check"),
        # Module 02 (Dec 2026), sql/2026-12-15_enquiry_module_02.sql
        CheckConstraint("(status = 'Not Interested') = (lost_reason IS NOT NULL)", name="enquiries_lost_reason_check"),
        Index("idx_enquiries_follow_up", "next_follow_up_date",
              postgresql_where=text("deleted_at IS NULL AND status IN ('New', 'Pending', 'Follow-Up')")),
        # Module 01 (Dec 2026), sql/2026-12-14_enquiry_module_01.sql
        CheckConstraint("title IS NULL OR title IN ('Mr.', 'Mrs.', 'Miss')", name="enquiries_title_check"),
        CheckConstraint("(deleted_at IS NULL AND deleted_by IS NULL AND delete_reason IS NULL) OR "
                        "(deleted_at IS NOT NULL AND deleted_by IS NOT NULL AND length(btrim(delete_reason)) >= 5)",
                        name="enquiries_soft_delete_check"),
        Index("idx_enquiries_status_created", "status", "created_at"),
        Index("idx_enquiries_mobile", "mobile"),
        Index("idx_enquiries_parent_mobile", "parent_mobile"),
        Index("idx_enquiries_course_created", "course_id", "created_at"),
    )
    id: Mapped[int] = pk()
    enquiry_code: Mapped[str] = mapped_column(String(40), unique=True)
    student_name: Mapped[str] = mapped_column(String(160))
    guardian_name: Mapped[str | None] = mapped_column(String(160))
    mobile: Mapped[str] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(255))
    address: Mapped[str | None] = mapped_column(Text)
    reference: Mapped[str | None] = mapped_column(Text)  # "Enquiry source" since Module 01 (predefined label or custom text)
    # IMS does not collect or store Aadhaar (26 Nov 2026). The old Aadhaar columns are dropped by
    # backend/sql/2026-11-26_aadhaar_final_removal.sql; nothing here may reintroduce them (tests/test_aadhaar_final.py).
    course_id: Mapped[int | None] = fk("courses.id")
    course_subtype_id: Mapped[int | None] = fk("course_subtypes.id")  # first chosen sub-type; full list in enquiry_course_subtypes
    status: Mapped[str] = mapped_column(String(20), server_default=text("'New'"))
    handling_staff_id: Mapped[int | None] = fk("users.id")
    created_by: Mapped[int | None] = fk("users.id")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()
    # Module 01 (Dec 2026): all nullable, so enquiries saved before the release keep working unchanged.
    title: Mapped[str | None] = mapped_column(String(10))
    gender: Mapped[str | None] = mapped_column(String(40))
    parent_mobile: Mapped[str | None] = mapped_column(String(20))  # parent / relative WhatsApp number
    education_qualification: Mapped[str | None] = mapped_column(String(200))
    next_follow_up_date: Mapped[date | None] = mapped_column(Date)
    remark: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    deleted_at: Mapped[datetime | None] = ts()  # soft delete (Admin only); the row and its history stay
    deleted_by: Mapped[int | None] = fk("users.id")
    delete_reason: Mapped[str | None] = mapped_column(Text)
    lost_reason: Mapped[str | None] = mapped_column(String(200))  # Module 02: why no admission; set with status Not Interested

    course: Mapped[Course | None] = relationship()
    subtypes: Mapped[list[CourseSubtype]] = relationship(secondary="enquiry_course_subtypes", order_by="CourseSubtype.id")


class EnquiryActivity(Base):
    __tablename__ = "enquiry_activities"
    __table_args__ = (
        CheckConstraint("activity_kind IS NULL OR activity_kind IN ('FOLLOW_UP', 'EDIT', 'REOPEN', 'MESSAGE')", name="enquiry_activities_kind_check"),
        Index("idx_enquiry_activities_enquiry", "enquiry_id", "created_at"),
    )
    id: Mapped[int] = pk()
    enquiry_id: Mapped[int] = fk("enquiries.id", nullable=False)
    actor_id: Mapped[int | None] = fk("users.id")
    old_status: Mapped[str | None] = mapped_column(String(20))
    new_status: Mapped[str | None] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()
    # Module 02: follow-up details. NULL on history saved before the release.
    activity_kind: Mapped[str | None] = mapped_column(String(20))  # FOLLOW_UP | EDIT | REOPEN | MESSAGE
    contacted_at: Mapped[datetime | None] = ts()  # when the contact took place (created_at = when it was saved)
    contact_mode: Mapped[str | None] = mapped_column(String(20))
    outcome: Mapped[str | None] = mapped_column(String(40))
    lost_reason: Mapped[str | None] = mapped_column(String(200))
    next_follow_up_date: Mapped[date | None] = mapped_column(Date)


class MessageTemplate(Base):
    """WhatsApp message texts the Admin maintains (Module 02). The staff member sends the message in WhatsApp; IMS never does."""
    __tablename__ = "message_templates"
    __table_args__ = (
        CheckConstraint("body_en IS NOT NULL OR body_mr IS NOT NULL", name="message_templates_body_check"),
        # Module 08: what a template is for decides its placeholders and where staff can use it
        CheckConstraint("category IN ('enquiry_follow_up', 'fee_reminder', 'admission_confirmation', 'payment_receipt', 'batch_reminder', "
                        "'service_bill')", name="message_templates_category_check"),
    )
    id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(String(120), unique=True)
    category: Mapped[str] = mapped_column(String(40), server_default=text("'enquiry_follow_up'"))
    body_en: Mapped[str | None] = mapped_column(Text)
    body_mr: Mapped[str | None] = mapped_column(Text)
    image_file_id: Mapped[int | None] = fk("files.id")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_by: Mapped[int | None] = fk("users.id")
    updated_by: Mapped[int | None] = fk("users.id")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()

    image: Mapped[File | None] = relationship()


# 16 Nov (client): a student / enquiry can take several sub-types of the course (e.g. DCA: Advance excel + Tally).
class EnquiryCourseSubtype(Base):
    __tablename__ = "enquiry_course_subtypes"
    enquiry_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("enquiries.id", ondelete="CASCADE"), primary_key=True)
    course_subtype_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("course_subtypes.id"), primary_key=True)


class StudentCourseSubtype(Base):
    __tablename__ = "student_course_subtypes"
    student_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("students.id", ondelete="CASCADE"), primary_key=True)
    course_subtype_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("course_subtypes.id"), primary_key=True)


class Student(Base):
    __tablename__ = "students"
    __table_args__ = (
        CheckConstraint("agreed_fee >= 0", name="students_agreed_fee_check"),
        CheckConstraint("discount <= agreed_fee", name="students_check"),
        CheckConstraint("net_fee = agreed_fee - discount", name="students_check1"),
        CheckConstraint("discount >= 0", name="students_discount_check"),
        CheckConstraint("net_fee >= 0", name="students_net_fee_check"),
        # Module 06 (Dec 2026), sql/2026-12-22_student_lifecycle_module_06.sql. 'Left' is legacy: kept as it is, no longer set.
        CheckConstraint("status IN ('Active', 'Inactive', 'Completed', 'Dropout', 'Left')", name="students_status_check"),
        CheckConstraint("batch_removed_at IS NULL OR status <> 'Active'", name="students_batch_removed_check"),
        CheckConstraint("title IS NULL OR title IN ('Mr.', 'Mrs.', 'Miss')", name="students_title_check"),  # Module 03
        Index("idx_students_course_slot", "course_id", "time_slot_id"),
        Index("idx_students_mobile", "mobile"),
    )
    id: Mapped[int] = pk()
    student_code: Mapped[str] = mapped_column(String(40), unique=True)
    enquiry_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("enquiries.id"), unique=True)
    full_name: Mapped[str] = mapped_column(String(160))
    guardian_name: Mapped[str | None] = mapped_column(String(160))  # no longer asked for (Module 03); older values stay
    dob: Mapped[date] = mapped_column(Date)
    gender: Mapped[str | None] = mapped_column(String(40))
    mobile: Mapped[str] = mapped_column(String(20))
    whatsapp_number: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(255))
    address: Mapped[str] = mapped_column(Text)
    # IMS does not collect or store Aadhaar (26 Nov 2026). The old Aadhaar columns are dropped by
    # backend/sql/2026-11-26_aadhaar_final_removal.sql; nothing here may reintroduce them (tests/test_aadhaar_final.py).
    education_qualification: Mapped[str | None] = mapped_column(String(200))
    photo_file_id: Mapped[int | None] = fk("files.id")
    # Module 03 (Dec 2026), sql/2026-12-16_admission_module_03.sql; copied from the enquiry at admission
    title: Mapped[str | None] = mapped_column(String(10))
    parent_mobile: Mapped[str | None] = mapped_column(String(20))
    course_id: Mapped[int] = fk("courses.id", nullable=False)
    course_subtype_id: Mapped[int | None] = fk("course_subtypes.id")
    time_slot_id: Mapped[int] = fk("time_slots.id", nullable=False)
    admission_date: Mapped[date] = mapped_column(Date)
    reference: Mapped[str | None] = mapped_column(Text)
    remark: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), server_default=text("'Active'"))
    agreed_fee: Mapped[Decimal] = mapped_column(MONEY)
    discount: Mapped[Decimal] = mapped_column(MONEY, server_default=text("0"))
    net_fee: Mapped[Decimal] = mapped_column(MONEY)
    created_by: Mapped[int | None] = fk("users.id")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()
    deleted_at: Mapped[datetime | None] = ts()
    # Module 06: taken out of the batch. time_slot_id then is the LAST batch, which receipts and admission reports still need.
    batch_removed_at: Mapped[datetime | None] = ts()

    course: Mapped[Course] = relationship()
    subtype: Mapped[CourseSubtype | None] = relationship()  # first chosen; kept in step for older readers
    subtypes: Mapped[list[CourseSubtype]] = relationship(secondary="student_course_subtypes", order_by="CourseSubtype.id")
    time_slot: Mapped[TimeSlot] = relationship()


class StudentTimeSlotHistory(Base):
    __tablename__ = "student_time_slot_history"
    id: Mapped[int] = pk()
    student_id: Mapped[int] = fk("students.id", nullable=False)
    old_time_slot_id: Mapped[int | None] = fk("time_slots.id")
    new_time_slot_id: Mapped[int] = fk("time_slots.id", nullable=False)
    changed_by: Mapped[int | None] = fk("users.id")
    reason: Mapped[str | None] = mapped_column(Text)
    changed_at: Mapped[datetime] = created()


# ----------------------------------------------------------------- student finance

class StudentInstallment(Base):
    __tablename__ = "student_installments"
    __table_args__ = (
        UniqueConstraint("student_id", "installment_no", name="student_installments_student_id_installment_no_key"),
        CheckConstraint("amount >= 0", name="student_installments_amount_check"),
        CheckConstraint("paid_amount <= amount", name="student_installments_check"),
        CheckConstraint("installment_no > 0", name="student_installments_installment_no_check"),
        CheckConstraint("paid_amount >= 0", name="student_installments_paid_amount_check"),
        Index("idx_installments_student_due", "student_id", "due_date"),
    )
    id: Mapped[int] = pk()
    student_id: Mapped[int] = fk("students.id", nullable=False)
    installment_no: Mapped[int] = mapped_column(Integer)
    due_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    paid_amount: Mapped[Decimal] = mapped_column(MONEY, server_default=text("0"))
    created_at: Mapped[datetime] = created()


class StudentPayment(Base):
    __tablename__ = "student_payments"
    __table_args__ = (
        CheckConstraint("amount > 0", name="student_payments_amount_check"),
        CheckConstraint("status IN ('Valid', 'Reversed')", name="student_payments_status_check"),
        CheckConstraint("corrects_payment_id <> id", name="student_payments_corrects_check"),
        UniqueConstraint("corrects_payment_id", name="student_payments_corrects_payment_id_key"),  # one payment is corrected once
        Index("idx_payments_student_date", "student_id", "received_at"),
    )
    id: Mapped[int] = pk()
    student_id: Mapped[int] = fk("students.id", nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[str] = mapped_column(String(30))
    payment_reference: Mapped[str | None] = mapped_column(String(150))
    remarks: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), server_default=text("'Valid'"))
    received_at: Mapped[datetime] = created()
    collected_by: Mapped[int | None] = fk("users.id")
    reversed_by: Mapped[int | None] = fk("users.id")
    reversed_at: Mapped[datetime | None] = ts()
    reversal_reason: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    # Module 07: the cancelled payment this one replaces (Admin correction). received_at stays the day the money came in;
    # the receipt's issued_at is the day of the correction.
    corrects_payment_id: Mapped[int | None] = fk("student_payments.id")


class StudentPaymentAllocation(Base):
    __tablename__ = "student_payment_allocations"
    __table_args__ = (CheckConstraint("allocated_amount > 0", name="student_payment_allocations_allocated_amount_check"),)
    payment_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("student_payments.id"), primary_key=True)
    installment_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("student_installments.id"), primary_key=True)
    allocated_amount: Mapped[Decimal] = mapped_column(MONEY)


class FeeReceipt(Base):
    __tablename__ = "fee_receipts"
    id: Mapped[int] = pk()
    receipt_code: Mapped[str] = mapped_column(String(40), unique=True)
    payment_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("student_payments.id"), unique=True)
    student_id: Mapped[int] = fk("students.id", nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONDOC)
    next_payment_date_snapshot: Mapped[str] = mapped_column(String(40))
    issued_at: Mapped[datetime] = created()
    issued_by: Mapped[int | None] = fk("users.id")


class FeeReminderEvent(Base):
    __tablename__ = "fee_reminder_events"
    id: Mapped[int] = pk()
    student_id: Mapped[int] = fk("students.id", nullable=False)
    opened_by: Mapped[int | None] = fk("users.id")
    opened_at: Mapped[datetime] = created()
    channel: Mapped[str] = mapped_column(String(20), server_default=text("'WhatsApp'"))
    note: Mapped[str | None] = mapped_column(Text)
    # Module 08: "<student id>:<channel>:<institute date>" - one reminder per student, channel and day; older rows keep NULL
    dedupe_key: Mapped[str | None] = mapped_column(String(120), unique=True)


class WhatsAppOpenEvent(Base):
    """Module 08: a staff member opened WhatsApp (wa.me) with a message for someone. IMS never knows whether it was sent, so
    this is all that is recorded: who, for what, which template, and the last four digits of the number. Append-only."""
    __tablename__ = "whatsapp_open_events"
    __table_args__ = (
        CheckConstraint("category IN ('enquiry_follow_up', 'fee_reminder', 'admission_confirmation', 'payment_receipt', 'batch_reminder', "
                        "'service_bill')", name="whatsapp_open_events_category_check"),
        CheckConstraint("context_type IN ('enquiry', 'student', 'receipt', 'bill')", name="whatsapp_open_events_context_check"),
        CheckConstraint("recipient IN ('student', 'parent', 'customer', 'other')", name="whatsapp_open_events_recipient_check"),
        CheckConstraint("language IS NULL OR language IN ('en', 'mr')", name="whatsapp_open_events_language_check"),
        Index("idx_whatsapp_open_events_context", "context_type", "context_code", "opened_at"),
    )
    id: Mapped[int] = pk()
    actor_id: Mapped[int | None] = fk("users.id")
    category: Mapped[str] = mapped_column(String(40))
    template_id: Mapped[int | None] = fk("message_templates.id")
    language: Mapped[str | None] = mapped_column(String(2))
    context_type: Mapped[str] = mapped_column(String(20))
    context_code: Mapped[str] = mapped_column(String(40))
    recipient: Mapped[str] = mapped_column(String(20))
    number_last4: Mapped[str] = mapped_column(String(4))
    opened_at: Mapped[datetime] = created()
    # "<actor>:<context>:<code>:<recipient>:<template>:<minute>" - a double click or a retry within the minute is one event
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)


class UserNotification(Base):
    """Module 08: one bell item per user, kind, record and due date (an enquiry follow-up). Built when the bell is read; the
    unique key means a refresh never adds it twice. read_at = the user opened or dismissed it; resolved_at = no longer due."""
    __tablename__ = "user_notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "ref_code", "due_date", name="user_notifications_dedupe_key"),
        CheckConstraint("kind IN ('enquiry_follow_up')", name="user_notifications_kind_check"),
        Index("idx_user_notifications_open", "user_id", "resolved_at"),
    )
    id: Mapped[int] = pk()
    user_id: Mapped[int] = fk("users.id", nullable=False)
    kind: Mapped[str] = mapped_column(String(40))
    ref_code: Mapped[str] = mapped_column(String(40))
    due_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = created()
    read_at: Mapped[datetime | None] = ts()
    resolved_at: Mapped[datetime | None] = ts()


# ----------------------------------------------------------------- services

class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = pk()
    customer_code: Mapped[str] = mapped_column(String(40), unique=True)
    full_name: Mapped[str] = mapped_column(String(160))
    mobile: Mapped[str] = mapped_column(String(20))
    whatsapp_number: Mapped[str | None] = mapped_column(String(20))
    address: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()
    deleted_at: Mapped[datetime | None] = ts()


class ServiceCategory(Base):
    __tablename__ = "service_categories"
    id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(String(160), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = created()


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        CheckConstraint("customer_price >= 0", name="services_customer_price_check"),
        CheckConstraint("estimated_minutes >= 0", name="services_estimated_minutes_check"),
        CheckConstraint("service_cost IS NULL OR service_cost >= 0", name="services_service_cost_check"),
    )
    id: Mapped[int] = pk()
    service_code: Mapped[str | None] = mapped_column(String(40), unique=True)
    category_id: Mapped[int] = fk("service_categories.id", nullable=False)
    name: Mapped[str] = mapped_column(String(160))
    customer_price: Mapped[Decimal] = mapped_column(MONEY)
    service_cost: Mapped[Decimal | None] = mapped_column(MONEY)
    estimated_minutes: Mapped[int | None] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()

    category: Mapped[ServiceCategory] = relationship()


class ServiceJob(Base):
    __tablename__ = "service_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('Pending', 'In Process', 'On Hold', 'Completed', 'Cancelled')", name="service_jobs_status_check"),
        Index("idx_service_jobs_status_due", "status", "due_date"),
        Index("idx_service_jobs_customer", "customer_id"),
    )
    id: Mapped[int] = pk()
    job_code: Mapped[str] = mapped_column(String(40), unique=True)
    customer_id: Mapped[int] = fk("customers.id", nullable=False)
    application_name: Mapped[str | None] = mapped_column(String(200))
    service_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), server_default=text("'Pending'"))
    priority: Mapped[str | None] = mapped_column(String(40))
    created_by: Mapped[int | None] = fk("users.id")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()
    completed_at: Mapped[datetime | None] = ts()

    customer: Mapped[Customer] = relationship()
    items: Mapped[list["ServiceJobItem"]] = relationship(order_by="ServiceJobItem.id")


class ServiceJobItem(Base):
    __tablename__ = "service_job_items"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="service_job_items_quantity_check"),
        CheckConstraint("rate_snapshot >= 0", name="service_job_items_rate_snapshot_check"),
    )
    id: Mapped[int] = pk()
    job_id: Mapped[int] = fk("service_jobs.id", nullable=False)
    service_id: Mapped[int] = fk("services.id", nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    rate_snapshot: Mapped[Decimal] = mapped_column(MONEY)

    service: Mapped[Service] = relationship()


class ServiceJobStaff(Base):
    __tablename__ = "service_job_staff"
    job_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("service_jobs.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True)
    assigned_at: Mapped[datetime] = created()


class ServiceJobEvent(Base):
    __tablename__ = "service_job_events"
    id: Mapped[int] = pk()
    job_id: Mapped[int] = fk("service_jobs.id", nullable=False)
    old_status: Mapped[str | None] = mapped_column(String(20))
    new_status: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[int | None] = fk("users.id")
    created_at: Mapped[datetime] = created()


class ServiceJobDocument(Base):
    __tablename__ = "service_job_documents"
    id: Mapped[int] = pk()
    job_id: Mapped[int] = fk("service_jobs.id", nullable=False)
    file_id: Mapped[int] = fk("files.id", nullable=False)
    document_type: Mapped[str | None] = mapped_column(String(100))
    uploaded_by: Mapped[int | None] = fk("users.id")
    created_at: Mapped[datetime] = created()
    deleted_at: Mapped[datetime | None] = ts()

    file: Mapped[File] = relationship()


class ServiceBill(Base):
    __tablename__ = "service_bills"
    __table_args__ = (
        CheckConstraint("discount <= subtotal", name="service_bills_check"),
        CheckConstraint("grand_total = subtotal - discount", name="service_bills_check1"),
        CheckConstraint("discount >= 0", name="service_bills_discount_check"),
        CheckConstraint("grand_total >= 0", name="service_bills_grand_total_check"),
        CheckConstraint("status IN ('Unpaid', 'Paid', 'Cancelled')", name="service_bills_status_check"),
        CheckConstraint("subtotal >= 0", name="service_bills_subtotal_check"),
        Index("one_non_cancelled_bill_per_job", "job_id", unique=True, postgresql_where=text("status <> 'Cancelled'")),
        Index("idx_service_bills_status_date", "status", "paid_at"),
    )
    id: Mapped[int] = pk()
    bill_code: Mapped[str] = mapped_column(String(40), unique=True)
    job_id: Mapped[int] = fk("service_jobs.id", nullable=False)
    customer_id: Mapped[int] = fk("customers.id", nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(MONEY, server_default=text("0"))
    discount: Mapped[Decimal] = mapped_column(MONEY, server_default=text("0"))
    grand_total: Mapped[Decimal] = mapped_column(MONEY, server_default=text("0"))
    service_login_username: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(20), server_default=text("'Unpaid'"))
    created_by: Mapped[int | None] = fk("users.id")
    paid_by: Mapped[int | None] = fk("users.id")
    paid_at: Mapped[datetime | None] = ts()
    cancelled_by: Mapped[int | None] = fk("users.id")
    cancelled_at: Mapped[datetime | None] = ts()
    cancellation_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()

    job: Mapped[ServiceJob] = relationship()
    customer: Mapped[Customer] = relationship()
    items: Mapped[list["ServiceBillItem"]] = relationship(order_by="ServiceBillItem.id")


class ServiceBillItem(Base):
    __tablename__ = "service_bill_items"
    __table_args__ = (
        CheckConstraint("line_amount = quantity * rate", name="service_bill_items_check"),
        CheckConstraint("line_amount >= 0", name="service_bill_items_line_amount_check"),
        CheckConstraint("master_rate_snapshot >= 0", name="service_bill_items_master_rate_snapshot_check"),
        CheckConstraint("quantity > 0", name="service_bill_items_quantity_check"),
        CheckConstraint("rate >= 0", name="service_bill_items_rate_check"),
    )
    id: Mapped[int] = pk()
    bill_id: Mapped[int] = fk("service_bills.id", nullable=False)
    service_id: Mapped[int | None] = fk("services.id")
    service_name_snapshot: Mapped[str] = mapped_column(String(160))
    quantity: Mapped[int] = mapped_column(Integer)
    master_rate_snapshot: Mapped[Decimal] = mapped_column(MONEY)
    rate: Mapped[Decimal] = mapped_column(MONEY)
    line_amount: Mapped[Decimal] = mapped_column(MONEY)
    overridden_by: Mapped[int | None] = fk("users.id")


class ServicePayment(Base):
    __tablename__ = "service_payments"
    __table_args__ = (CheckConstraint("amount >= 0", name="service_payments_amount_check"),)
    id: Mapped[int] = pk()
    bill_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("service_bills.id"), unique=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[str] = mapped_column(String(30))
    reference: Mapped[str | None] = mapped_column(String(150))
    paid_by: Mapped[int | None] = fk("users.id")
    paid_at: Mapped[datetime] = created()
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True)


class ServiceBillAdjustment(Base):
    """QA-02 (Gate 4 final): Admin carry-over of a cancelled bill's payment to its replacement bill, or an actual refund.
    Append-only (sql/2026-11-26_service_bill_adjustments.sql). The original service_payments row is never changed."""
    __tablename__ = "service_bill_adjustments"
    __table_args__ = (
        CheckConstraint("kind IN ('CARRY_OVER', 'REFUND')", name="service_bill_adjustments_kind_check"),
        CheckConstraint("amount > 0", name="service_bill_adjustments_amount_check"),
        CheckConstraint("length(btrim(reason)) >= 5", name="service_bill_adjustments_reason_check"),
        CheckConstraint("(kind = 'CARRY_OVER' AND target_bill_id IS NOT NULL AND payment_mode IS NULL) OR "
                        "(kind = 'REFUND' AND target_bill_id IS NULL AND payment_mode IS NOT NULL)", name="service_bill_adjustments_shape_check"),
        CheckConstraint("target_bill_id IS DISTINCT FROM source_bill_id", name="service_bill_adjustments_not_self_check"),
        UniqueConstraint("idempotency_key", "source_payment_id", name="service_bill_adjustments_idempotency_key_key"),
        Index("idx_service_bill_adjustments_source", "source_payment_id"),
        Index("idx_service_bill_adjustments_target", "target_bill_id"),
        Index("idx_service_bill_adjustments_created", "created_at"),
    )
    id: Mapped[int] = pk()
    kind: Mapped[str] = mapped_column(String(20))
    source_payment_id: Mapped[int] = fk("service_payments.id", nullable=False)
    source_bill_id: Mapped[int] = fk("service_bills.id", nullable=False)
    target_bill_id: Mapped[int | None] = fk("service_bills.id")
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[str | None] = mapped_column(String(30))
    reference: Mapped[str | None] = mapped_column(String(150))
    reason: Mapped[str] = mapped_column(Text)
    audit_log_id: Mapped[int] = fk("audit_logs.id", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    created_by: Mapped[int] = fk("users.id", nullable=False)
    created_at: Mapped[datetime] = created()


# ----------------------------------------------------------------- expenses / operations

class ExpenseCategory(Base):
    __tablename__ = "expense_categories"
    id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(String(160), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class Expense(Base):
    __tablename__ = "expenses"
    __table_args__ = (
        CheckConstraint("amount > 0", name="expenses_amount_check"),
        Index("idx_expenses_date", "expense_date"),
    )
    id: Mapped[int] = pk()
    expense_code: Mapped[str] = mapped_column(String(40), unique=True)
    expense_date: Mapped[date] = mapped_column(Date)
    category_id: Mapped[int] = fk("expense_categories.id", nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[str] = mapped_column(String(30))
    description: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int | None] = fk("users.id")
    attachment_file_id: Mapped[int | None] = fk("files.id")
    created_at: Mapped[datetime] = created()
    updated_at: Mapped[datetime] = updated()
    deleted_at: Mapped[datetime | None] = ts()

    category: Mapped[ExpenseCategory] = relationship()


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("idx_audit_created", "created_at"),
        Index("idx_audit_entity", "entity_type", "entity_id"),
    )
    id: Mapped[int] = pk()
    actor_id: Mapped[int | None] = fk("users.id")
    category: Mapped[str] = mapped_column(String(30), server_default=text("'Business'"))
    action: Mapped[str] = mapped_column(String(100))
    entity_type: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[str | None] = mapped_column(String(100))
    summary: Mapped[str | None] = mapped_column(Text)
    before_data: Mapped[dict | None] = mapped_column(JSONDOC)
    after_data: Mapped[dict | None] = mapped_column(JSONDOC)
    reason: Mapped[str | None] = mapped_column(Text)
    ip_address: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created()


class BackupRun(Base):
    __tablename__ = "backup_runs"
    id: Mapped[int] = pk()
    started_at: Mapped[datetime] = created()
    finished_at: Mapped[datetime | None] = ts()
    status: Mapped[str] = mapped_column(String(30), server_default=text("'Pending'"))
    storage_key: Mapped[str | None] = mapped_column(String(300))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    created_by: Mapped[int | None] = fk("users.id")
    error_message: Mapped[str | None] = mapped_column(Text)
