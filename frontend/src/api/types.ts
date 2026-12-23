/* Shapes returned by the FastAPI backend (snake_case, money as "1500.00" strings, dates as ISO strings). */

export type Role = 'Admin' | 'Staff';
export type PayMode = 'Cash' | 'GPay' | 'PhonePe' | 'UPI' | 'Card' | 'Bank';
/** Left is legacy (before Module 06): shown and filtered, never set. */
export type StudentStatus = 'Active' | 'Inactive' | 'Completed' | 'Dropout' | 'Left';
export type JobStatus = 'Pending' | 'In Process' | 'On Hold' | 'Completed' | 'Cancelled';
export type BillStatus = 'Paid' | 'Unpaid' | 'Cancelled';
export type EnquiryStatus = 'New' | 'Pending' | 'Follow-Up' | 'Converted' | 'Not Interested';
export type EnquiryView = 'total' | 'today' | 'follow_up_pending' | 'follow_up_today' | 'follow_up_overdue' | 'follow_up_upcoming' | 'follow_up_none'
  | 'confirmed' | 'pending_admission' | 'not_interested';
export type FeeState = 'Fully Paid' | 'Overdue' | 'Due Today' | 'Due Tomorrow' | 'On Track';
export type InstState = 'Paid' | 'Partial' | 'Overdue' | 'Due Today' | 'Upcoming';
export type Money = string;

export interface Ref { id: number; name: string }

export interface Me { id: number; username: string; full_name: string; role: Role; designation: string | null; permissions: string[]; whatsapp_document_delivery?: boolean; must_change_password?: boolean; recovery_key_set?: boolean; recovery_key_reminder?: boolean }

export interface Course {
  id: number; code: string; name: string; duration_months: number | null; fee: Money; description: string | null; is_active: boolean;
  active_students?: number; time_slots?: number; subtypes?: SubtypeRef[];
}
export interface SubtypeRef extends Ref { fee: Money | null }
export interface Subtype extends SubtypeRef { course_id: number; is_active: boolean }
export interface TimeSlot {
  id: number; course_id: number; name: string; start_time: string; end_time: string; timing: string; days: string; faculty: string | null;
  course_subtype_id: number | null; course_subtype: Ref | null;
  capacity: number; start_date: string | null; end_date: string | null; is_active: boolean; status: 'Running' | 'Upcoming' | 'Completed';
  kind: 'single' | 'double' | 'custom'; category: DayPart; template: string | null; hours: number[];
  /** Module 04: seats_left is the fewest free in any hour of the batch, within its own capacity. */
  assigned_students?: number; seats_left?: number; is_full?: boolean; limited_by_hour?: string | null; full_reason?: string | null;
  /** false: the computers of one of its hours are not set yet, so seats_left counts the batch capacity only. */
  capacity_configured?: boolean;
  course?: { id: number; code: string; name: string; is_active?: boolean };
}
export type DayPart = 'Morning' | 'Afternoon' | 'Evening' | 'Night';
export interface BatchTemplate { name: string; kind: 'single' | 'double'; category: DayPart; start_time: string; end_time: string; timing: string }
export interface AcademicOptions { course_names: string[]; batch_templates: BatchTemplate[] }
export interface HourSeats { hour: number; label: string; category: DayPart; seats: number | null; configured: boolean; used: number; left: number | null; over_by: number }
export interface SeatOverview {
  /** hours always count every course (one pool of computers); course_id only narrows batches and students */
  course_id: number | null; hours: HourSeats[]; configured: { hours_set: number; all_hours: boolean }; students: number;
  totals: { hours_set: number; seats: number; used: number; left: number };
  batches: { active: number; full: number; single: number; double: number; custom: number };
}

export interface Enquiry {
  code: string; title: 'Mr.' | 'Mrs.' | 'Miss' | null; student_name: string; gender: 'Male' | 'Female' | null;
  /** No longer collected (Module 01); older enquiries may still have a value. */
  guardian_name: string | null; mobile: string; parent_mobile: string | null;
  /** No longer collected (Module 01); older enquiries may still have a value. */
  email: string | null; address: string | null;
  education_qualification: string | null; source: string | null; source_kind: string | null;
  /** Older name of `source`. */
  reference: string | null;
  next_follow_up_date: string | null; remark: string | null; enquiry_date: string;
  course: { id: number; code: string; name: string } | null;
  course_subtype: { id: number; name: string } | null; course_subtypes: { id: number; name: string }[]; status: EnquiryStatus; handling_staff: Ref | null; created_by: Ref | null;
  student_code: string | null; created_at: string; updated_at: string; replayed?: boolean;
  lost_reason: string | null; follow_up_state: 'overdue' | 'today' | 'upcoming' | null; overdue_days: number;
  last_follow_up: { at: string; note: string | null; outcome: string | null; by: string | null } | null;
}
export interface EnquirySummary {
  total: number; by_status: Record<EnquiryStatus, number>; cards: Record<EnquiryView, number>; date: string; confirmed_admissions: number;
  by_staff: { staff_id: number; name: string; count: number }[];
}
/** Module 08: what a template is for decides its placeholders and where staff can pick it. */
export type TemplateCategory = 'enquiry_follow_up' | 'fee_reminder' | 'admission_confirmation' | 'payment_receipt' | 'batch_reminder' | 'service_bill';
export interface MessageTemplate {
  id: number; name: string; category: TemplateCategory; body_en: string | null; body_mr: string | null; is_active: boolean;
  image: { name: string; mime_type: string; size: number; version: number } | null; updated_by: Ref | null; updated_at: string;
}
export interface TemplateList {
  items: MessageTemplate[]; placeholders: string[]; body_max: number;
  categories: { value: TemplateCategory; label: string; placeholders: string[] }[];
}
/** POST /communication/render: the template filled in for one record, and the wa.me link for the chosen recipient. */
export interface RenderedMessage { text: string; missing: string[]; category: TemplateCategory; number: string; number_last4: string; link: string; app_link: string }
export interface CommunicationSettings {
  name: string; phone: string | null; email: string | null; whatsapp_footer_en: string | null; whatsapp_footer_mr: string | null;
  footer_max: number; footer_placeholders: string[];
}
export interface BellItem { id: number; kind: 'enquiry_follow_up'; ref_code: string; due_date: string; overdue: boolean; read: boolean; title: string; link: string }
export interface Bell { items: BellItem[]; unread_count: number; total: number }
export interface EnquiryReport {
  slug: string; name: string; note: string | null; columns: { key: string; label: string; type: 'text' | 'int' | 'pct' | 'date' | 'days' | 'datetime' }[];
  items: Record<string, string | number | null>[]; totals: Record<string, number>; total: number; filters: Record<string, string | number>;
  /** Module 05: the period filter selects follow-up dates (follow-up history and activity) */
  by_contact_date?: boolean;
  generated_at: string; generated_by: string;
}
/** Body of POST /enquiries and PATCH /enquiries/{code} (PATCH: only the changed fields). */
export interface EnquiryInput {
  title?: 'Mr.' | 'Mrs.' | 'Miss' | null; student_name?: string; gender?: 'Male' | 'Female' | null; mobile?: string; parent_mobile?: string | null;
  education_qualification?: string | null; source?: string | null; course_id?: number | null; course_subtype_ids?: number[];
  next_follow_up_date?: string | null; status?: Exclude<EnquiryStatus, 'Converted' | 'Not Interested'>; remark?: string | null; address?: string | null;
}
export interface EnquiryExport { columns: string[]; items: Enquiry[]; total: number; filters: Record<string, string | number>; generated_at: string; generated_by: string }
export interface EnquiryActivity { at: string; by: Ref | null; action: string; old_status: string | null; status: string; note: string | null;
  kind: string | null; contacted_at: string | null; contact_mode: string | null; outcome: string | null; lost_reason: string | null; next_follow_up_date: string | null }

export interface StudentRow {
  code: string; full_name: string; guardian_name: string | null; mobile: string; whatsapp_number: string; course: { id: number; code: string; name: string };
  time_slot: { id: number; name: string }; batch_removed_at: string | null; admission_date: string; status: StudentStatus;
  /** null for people who may not see fees; fee_state is null then too. */
  net_fee: Money | null; paid: Money | null; balance: Money | null;
  paid_pct: number | null; fee_state: FeeState | null; next_due: { due_date: string; amount: Money } | null; archived: boolean;
}
export interface StudentCounts { total: number; active: number; by_status: Record<StudentStatus, number> }
export interface StatusEvent { at: string; from: StudentStatus | null; to: StudentStatus | null; kind: 'change' | 'restore' | 'correction'; reason: string | null; by: Ref | null }
export interface Reactivation { eligible: boolean; reason: string | null; notes: string[]; seats_left: number; time_slot: { id: number; name: string; timing: string } }
export interface Student {
  code: string; title: 'Mr.' | 'Mrs.' | 'Miss' | null; full_name: string;
  /** No longer collected (Module 03); older students may still have a value. Same for email. */
  guardian_name: string | null;
  dob: string; gender: string | null; mobile: string; parent_mobile: string | null; whatsapp_number: string | null;
  /** null = no photo; another number = another photo (GET /students/{code}/photo). */
  photo_version: number | null;
  email: string | null; address: string; education_qualification: string | null; reference: string | null;
  remark: string | null; status: StudentStatus; admission_date: string;
  course: { id: number; code: string; name: string; duration_months: number | null }; course_subtype: { id: number; name: string } | null; course_subtypes: { id: number; name: string }[];
  time_slot: { id: number; name: string; timing: string; days: string; faculty: string | null };
  /** Set: the student is in no batch any more and time_slot is the last one. */
  batch_removed_at: string | null;
  /** null for people who may not see fees. */
  agreed_fee: Money | null; discount: Money | null; net_fee: Money | null; archived: boolean; created_at: string; updated_at: string;
}
export interface ScheduleRow { no: number; label: string; due_date: string; amount: Money; paid: Money; state: InstState }
export interface FeeSummary {
  agreed_fee: Money; discount: Money; net_fee: Money; total_paid: Money; balance: Money; paid_pct: number; fee_state: FeeState;
  next_due: { due_date: string; amount: Money; label: string } | null; overdue_days: number; schedule: ScheduleRow[];
}
export interface Payment {
  id: number; receipt_no: string | null; student: { code: string; name: string }; amount: Money; mode: PayMode; mode_label: string;
  reference: string | null; remarks: string | null; status: 'Valid' | 'Reversed'; received_at: string; collected_by: Ref | null;
  reversed_by: Ref | null; reversed_at: string | null; reversal_reason: string | null;
  /** Admin correction (Module 07): receipt numbers of the cancelled payment and of its replacement. */
  replaces?: string | null; replaced_by?: string | null;
}
export interface ReceiptSnapshot {
  /** Since Module 07. Older receipts were always issued on the payment date. */
  payment_date?: string; corrects?: { receipt_no: string; amount: Money; by: string } | null;
  receipt_no: string; issued_at: string; student: { code: string; name: string; guardian: string | null; mobile: string };
  course: { code: string; name: string }; course_subtype: string | null; time_slot: { name: string; timing: string; days: string };
  joining_date?: string; course_expiry_date?: string | null; installments?: { no: number; due_date: string; amount: Money; paid?: Money; state?: InstState }[]; total_course_fee?: Money;
  payment: { amount: Money; mode: PayMode; mode_label: string; reference: string | null; remarks: string | null; collected_by: string };
  amount_in_words: string; net_fee: Money; previous_paid: Money; total_paid: Money; balance: Money; next_payment_date: string;
  institute: { name: string | null; tagline: string | null; address: string | null; phone: string | null; email: string | null; receipt_heading: string; receipt_footer: string | null };
}
export interface Receipt {
  receipt_no: string; payment_id: number; issued_at: string; status: 'Valid' | 'Reversed'; reversed_at: string | null; reversal_reason: string | null;
  next_payment_date: string; snapshot: ReceiptSnapshot; payment_date?: string; replaces?: string | null; replaced_by?: string | null;
  send_to?: { name: string; whatsapp_number: string } | null; // live registered WhatsApp number (19 Nov)
}

export interface Customer {
  code: string; full_name: string; mobile: string; whatsapp_number: string; address: string | null; created_at: string; updated_at: string;
  total_jobs: number; last_visit: string | null; total_paid: Money; unpaid: Money; duplicate_mobile_of?: { code: string; full_name: string }[];
}
export interface ServiceCategory { id: number; name: string; is_active: boolean; services: number }
export interface Service {
  id: number; code: string | null; name: string; category: { id: number; name: string }; price: Money; estimated_minutes: number | null;
  is_active: boolean; cost?: Money | null;
}
export interface Job {
  code: string; customer: { code: string; name: string; mobile: string; whatsapp_number: string };
  services: { id: number; name: string; category: string; quantity: number; rate: Money }[]; application_name: string | null;
  service_date: string; due_date: string | null; status: JobStatus; priority: string | null; notes: string | null; assignees: Ref[];
  estimate: Money; amount: Money; bill: { code: string; status: BillStatus; grand_total: Money } | null; overdue: boolean; overdue_days: number;
  created_at: string; completed_at: string | null;
}
export interface JobEvent { at: string; type: 'Created' | 'Status' | 'Assigned' | 'Note' | 'Document'; old_status?: string | null; status: string | null; note: string | null; by: Ref | null }
export interface JobDocument {
  id: number; document_type: string | null; original_name: string; mime_type: string; size_bytes: number; sensitive: boolean; can_view: boolean;
  uploaded_by: Ref | null; created_at: string;
}
export interface BillLine {
  id: number; service_id: number | null; name: string; quantity: number; master_rate: Money; rate: Money; line_amount: Money; overridden: boolean;
  overridden_by: Ref | null;
}
export interface Bill {
  code: string; status: BillStatus; job: { code: string; status: JobStatus; application_name: string | null };
  service_login_username?: string | null;
  customer: { code: string; name: string; mobile: string; whatsapp_number: string }; items: BillLine[]; units: number; subtotal: Money;
  discount: Money; grand_total: Money; amount_in_words: string; created_by: Ref | null; created_at: string; paid_by: Ref | null;
  paid_at: string | null; payment: { amount: Money; mode: PayMode; mode_label: string; reference: string | null } | null;
  cancelled_by: Ref | null; cancelled_at: string | null; cancellation_reason: string | null; replaces: string[];
  institute: { name: string | null; tagline: string | null; address: string | null; phone: string | null; bill_footer: string | null; account_note: string | null };
  /* QA-02: carried-over / cash split, the job's unapplied credit from cancelled bills, and the adjustment history */
  settlement?: { carried_over: Money; cash: Money } | null;
  job_credit?: { available: Money; sources: { bill: string; payment_id: number; paid: Money; mode: PayMode; paid_at: string; available: Money }[] };
  this_bill_credit?: { payment_id: number; paid: Money; available: Money } | null;
  adjustments?: BillAdjustment[];
}
export interface BillAdjustment {
  id: number; kind: 'CARRY_OVER' | 'REFUND'; amount: Money; from_bill: string; to_bill: string | null; payment_mode: PayMode | null;
  reference: string | null; reason: string; original_payment: { id: number; mode: PayMode; paid_at: string }; by: Ref | null; at: string; audit_log_id: number;
}
export interface BillRow { code: string; job_code: string; customer: string; items: number; created_at: string; paid_at: string | null; mode: PayMode | null; grand_total: Money; status: BillStatus }

export interface ExpenseCategory { id: number; name: string; is_active: boolean; expenses?: number }
export interface Expense {
  code: string; expense_date: string; amount: Money; category: { id: number; name: string }; payment_mode: PayMode; description: string;
  added_by: Ref | null; has_attachment: boolean; created_at: string; updated_at: string;
}

export interface Followup { code: string; name: string; mobile: string; whatsapp_number: string; course_code: string; due_date: string; installment_due: Money; balance: Money; overdue_days: number }
export interface AuditItem { at: string; action: string; summary: string | null; entity_type: string; entity_id: string | null; by: Ref | null }
export interface DayTotals { fees: Money; services: Money; expenses: Money; income: Money; net: Money }
export interface SeriesRow extends DayTotals { key: string; receipts: number; bills: number; partial?: boolean }

export interface StaffMember {
  id: number; username: string; full_name: string; role: Role; mobile: string | null; designation: string | null;
  status: 'Active' | 'Disabled' | 'Locked'; last_login_at: string | null; created_at: string; permissions?: string[];
  must_change_password?: boolean; recovery_key_set?: boolean;
}
export interface AccountLimit { admin_accounts: number; staff_used: number; staff_limit: number; staff_remaining: number }
export interface Settings {
  institute: { name: string | null; tagline: string | null; address: string | null; phone: string | null; email: string | null; timezone: string };
  receipts: {
    fee_receipt_prefix: string; service_bill_prefix: string; receipt_heading: string | null; receipt_footer: string | null;
    service_bill_footer: string | null; service_bill_account_note: string | null; next_receipt_preview: string; next_bill_preview: string;
  };
}
