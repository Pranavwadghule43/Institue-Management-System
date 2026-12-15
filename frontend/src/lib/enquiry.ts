/* Module 01 enquiry option lists (client document, page 1). Mirrors backend/app/routers/enquiries.py. */
import type { EnquiryInput, EnquiryStatus, EnquiryView } from '../api/types';

export type Title = 'Mr.' | 'Mrs.' | 'Miss';
export type Gender = 'Male' | 'Female';
export const TITLES: Title[] = ['Mr.', 'Mrs.', 'Miss'];
export const GENDER_BY_TITLE: Record<Title, Gender> = { 'Mr.': 'Male', 'Mrs.': 'Female', Miss: 'Female' };

export const OTHER = 'Other';
export const EDUCATION_OPTIONS = ['5th Std.', '6th Std.', '7th Std.', '8th Std.', '9th Std.', 'SSC', '11th Std.', 'HSC (Arts)',
  'HSC (Commerce)', 'HSC (Science)', 'Diploma', 'Graduate', 'Post Graduate', OTHER] as const;
export const SOURCE_OPTIONS = ['Student', 'Friends', 'Family', 'Hoarding', 'Center Board', 'Pamphlet', 'Poster', 'WhatsApp',
  'Facebook', 'Instagram', 'YouTube', 'X (Twitter)', OTHER] as const;

export const STATUSES: EnquiryStatus[] = ['New', 'Pending', 'Follow-Up', 'Converted', 'Not Interested'];
export const OPEN_STATUSES = ['New', 'Pending', 'Follow-Up'] as const;

/* Module 02: follow-up choices and dashboard cards. The counts and lists come from the API (view=...). */
export const CONTACT_MODES = ['Call', 'WhatsApp', 'Visit', 'Other'] as const;
export const OUTCOMES = ['Interested', 'Call back later', 'No answer', 'Will visit', 'Will join', 'Not interested'] as const;
export const LOST_REASONS = ['Fees too high', 'Joined elsewhere', 'Timing not suitable', 'Distance', 'No response', OTHER] as const;

export const VIEW_LABELS: Record<EnquiryView, string> = {
  total: 'Total enquiries', today: 'Today’s enquiries', follow_up_pending: 'Follow-up pending', follow_up_today: 'Today’s follow-up',
  follow_up_overdue: 'Overdue follow-ups', follow_up_upcoming: 'Upcoming follow-ups', follow_up_none: 'No follow-up date',
  confirmed: 'Admission confirmed', pending_admission: 'Pending admission', not_interested: 'Not interested',
};
/** Card order: what needs action today comes first. */
export const CARDS: { view: EnquiryView; hint: string; tone?: 'danger' | 'accent' }[] = [
  { view: 'follow_up_overdue', hint: 'Follow-up date has passed', tone: 'danger' },
  { view: 'follow_up_today', hint: 'Contact them today', tone: 'accent' },
  { view: 'follow_up_pending', hint: 'Due today or overdue' },
  { view: 'today', hint: 'Received today' },
  { view: 'total', hint: 'All enquiries' },
  { view: 'pending_admission', hint: 'Open, not yet admitted' },
  { view: 'confirmed', hint: 'With a student record' },
  { view: 'not_interested', hint: 'Closed with a reason' },
];
export const isView = (v: string | null): v is EnquiryView => !!v && v in VIEW_LABELS;

/** What the follow-up form still needs before it can be saved. Mirrors FollowUpIn in the API, which has the last word. */
export function followUpErrors(f: { status: string; reason: string; reasonOther: string; next: string; contacted: string }, today: string, now: string): Record<string, string> {
  const err: Record<string, string> = {};
  if (!f.contacted) err.contacted_at = 'Enter the date and time';
  else if (f.contacted > now) err.contacted_at = 'This can’t be in the future. Use the next follow-up date for a planned contact.';
  if (f.status === 'Not Interested') {
    if (!f.reason) err.lost_reason = 'Choose the reason';
    else if (f.reason === OTHER && !f.reasonOther.trim()) err.lost_reason = 'Type the reason';
  } else if (f.next && f.next < today) err.next_follow_up_date = 'The next follow-up date can’t be in the past.';
  return err;
}

/** A stored value -> dropdown choice + custom text. Values outside the list (incl. older free text) show as Other. */
export function splitOption(value: string | null | undefined, options: readonly string[]): { choice: string; custom: string } {
  if (!value) return { choice: '', custom: '' };
  return options.includes(value) && value !== OTHER ? { choice: value, custom: '' } : { choice: OTHER, custom: value };
}

/** Dropdown choice + custom text -> the value the API stores (null when nothing was chosen). */
export function joinOption(choice: string, custom: string): string | null {
  if (!choice) return null;
  return choice === OTHER ? custom.replace(/\s+/g, ' ').trim() || null : choice;
}

/** Display: "Other: <text>" for custom values. */
export const optionLabel = (value: string | null | undefined, options: readonly string[]) =>
  !value ? '—' : options.includes(value) ? value : `Other: ${value}`;

/** Only what changed, so an older value the new rules would refuse (e.g. a name saved with a digit) is never resent. */
export function changes(before: EnquiryInput, after: EnquiryInput): EnquiryInput {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(after)) {
    if (JSON.stringify(v) !== JSON.stringify((before as Record<string, unknown>)[k])) out[k] = v;
  }
  if ('course_id' in out && !('course_subtype_ids' in out)) out.course_subtype_ids = after.course_subtype_ids;
  return out as EnquiryInput;
}
