/* Module 01 enquiry option lists (client document, page 1). Mirrors backend/app/routers/enquiries.py. */
import type { EnquiryInput, EnquiryStatus } from '../api/types';

export type Title = 'Mr.' | 'Mrs.' | 'Miss';
export type Gender = 'Male' | 'Female';
export const TITLES: Title[] = ['Mr.', 'Mrs.', 'Miss'];
export const GENDER_BY_TITLE: Record<Title, Gender> = { 'Mr.': 'Male', 'Mrs.': 'Female', Miss: 'Female' };

export const OTHER = 'Other';
export const EDUCATION_OPTIONS = ['5th Std.', '6th Std.', '7th Std.', '8th Std.', '9th Std.', 'SSC', '11th Std.', 'HSC (Arts)',
  'HSC (Commerce)', 'HSC (Science)', 'Diploma', 'Graduate', 'Post Graduate', OTHER] as const;
export const SOURCE_OPTIONS = ['Student', 'Friends', 'Family', 'Hoarding', 'Center Board', 'Pamphlet', 'Poster', 'WhatsApp',
  'Facebook', 'Instagram', 'YouTube', 'X (Twitter)', OTHER] as const;

export const STATUSES: EnquiryStatus[] = ['New', 'Pending', 'Follow-Up', 'Converted'];
export const OPEN_STATUSES = ['New', 'Pending', 'Follow-Up'] as const;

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
