/* Module 03: admission form rules without any screen code, so they can be tested. Mirrors AdmissionIn in the API. */
import type { Enquiry } from '../api/types';
import { EDUCATION_OPTIONS, GENDER_BY_TITLE, OTHER, joinOption, splitOption, type Gender, type Title } from './enquiry';
import { cleanName, mobileError, nameError, normalizeMobile, otherError } from './validation';
import { addMonthsClamped } from './schedule';
import { iso } from './format';

export interface StudentFields {
  title: Title | ''; name: string; gender: Gender | ''; dob: string; phone: string; parent: string; sameWa: boolean; whatsapp: string;
  address: string; education: string; educationOther: string;
}
export const EMPTY_STUDENT: StudentFields = {
  title: '', name: '', gender: '', dob: '', phone: '', parent: '', sameWa: true, whatsapp: '', address: '', education: '', educationOther: '',
};

/** What the enquiry already knows. Date of birth, photo and batch are asked for here. */
export function fromEnquiry(e: Enquiry): Omit<StudentFields, 'dob' | 'sameWa' | 'whatsapp'> {
  const edu = splitOption(e.education_qualification, EDUCATION_OPTIONS);
  return {
    title: e.title ?? '', name: e.student_name, gender: e.gender ?? (e.title ? GENDER_BY_TITLE[e.title] : ''), phone: e.mobile, parent: e.parent_mobile ?? '',
    address: e.address ?? '', education: edu.choice, educationOther: edu.custom,
  };
}

export const withTitle = <T extends StudentFields>(f: T, title: Title | ''): T => ({ ...f, title, gender: title ? GENDER_BY_TITLE[title] : f.gender });
/** Correcting the gender drops a title that no longer fits. */
export const withGender = <T extends StudentFields>(f: T, gender: Gender): T => ({ ...f, gender, title: f.title && GENDER_BY_TITLE[f.title] !== gender ? '' : f.title });

export function studentErrors(f: StudentFields, today: string): Record<string, string> {
  const e: Record<string, string> = {};
  const name = nameError(f.name);
  if (name) e.name = name;
  else if (cleanName(f.name).length < 3) e.name = 'Enter the full name';
  if (!f.gender) e.gender = 'Choose the gender';
  if (!f.dob) e.dob = 'Date of birth is required';
  else if (f.dob >= today) e.dob = 'Date of birth must be in the past';
  const phone = mobileError(f.phone, true);
  if (phone) e.phone = phone;
  const parent = mobileError(f.parent, false);
  if (parent) e.parent = parent;
  if (!f.sameWa) {
    const wa = mobileError(f.whatsapp, true);
    if (wa) e.whatsapp = f.whatsapp.trim() ? wa : 'Enter the WhatsApp number or tick “Same as student mobile”';
  }
  if (!f.address.trim()) e.address = 'Address is required';
  if (f.education === OTHER) {
    const other = otherError(f.educationOther, 'qualification', 200);
    if (other) e.education = other;
  }
  return e;
}

/** The student part of the request. null = left empty on purpose, so the API doesn't take the enquiry's value instead. */
export function studentBody(f: StudentFields) {
  return {
    full_name: cleanName(f.name), title: f.title || null, gender: f.gender, dob: f.dob, mobile: normalizeMobile(f.phone) ?? f.phone,
    parent_mobile: normalizeMobile(f.parent), whatsapp_number: f.sameWa ? null : normalizeMobile(f.whatsapp), address: f.address.trim(),
    education_qualification: joinOption(f.education, f.educationOther),
  };
}

/** Suggested dates only: one month after the admission, then monthly, as before. Every date can be changed on the screen. */
export const suggestedFirstDue = (today: Date) => iso(addMonthsClamped(today, 1));

/** The first date was changed and no other date was typed by hand yet: the others follow month by month. */
export function followFirstDate<R extends { due: string }>(rows: R[]): R[] {
  if (!rows[0]?.due) return rows;
  const base = new Date(`${rows[0].due}T00:00:00`);
  return rows.map((r, i) => (i ? { ...r, due: iso(addMonthsClamped(base, i)) } : r));
}

/** What to tell the user about the course asked for in the enquiry and the one chosen here. */
export function courseNotice(asked: { id: number; name: string } | null | undefined, chosenId: string, activeIds: number[] | undefined): 'none' | 'inactive' | 'changed' {
  if (!asked || !activeIds) return 'none';
  if (chosenId === String(asked.id) || !chosenId) return activeIds.includes(asked.id) ? 'none' : 'inactive';
  return 'changed';
}
