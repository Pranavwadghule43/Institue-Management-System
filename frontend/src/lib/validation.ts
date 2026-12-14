/* Shared input rules (Module 01, Dec 2026). Mirrors backend/app/common.py so the screen explains a mistake before the API
   refuses it; the API stays the authority. Online Services (customer names) can reuse isPersonName unchanged. */

// Letters of any script (English, Marathi/Devanagari incl. vowel signs and virama = combining marks), spaces, . ' ’ -
// and the zero-width (non-)joiners Marathi spellings use. Digits, emoji and other symbols are refused.
const NAME_CHARS = /^[\p{L}\p{M}‌‍ .'’-]+$/u;
const HAS_LETTER = /\p{L}/u;
export const NAME_ERROR = 'Use letters only (English or Marathi). Digits, emoji and symbols are not allowed.';

/** Trims and collapses spaces, like the API does before saving. */
export const cleanName = (v: string) => v.normalize('NFC').replace(/\s+/g, ' ').trim();

/** '' when the name is valid, otherwise the message to show. */
export function nameError(v: string, max = 160): string {
  const name = cleanName(v);
  if (!name) return 'Enter the student name';
  if (!NAME_CHARS.test(name) || !HAS_LETTER.test(name)) return NAME_ERROR;
  if (name.length > max) return `Use at most ${max} characters`;
  return '';
}

export const isPersonName = (v: string) => nameError(v) === '';

/** 10-digit Indian mobile: spaces, dashes and a +91 / 91 prefix are ignored. Returns the 10 digits or null. */
export function normalizeMobile(v: string): string | null {
  let d = v.replace(/\D/g, '');
  if (d.length === 12 && d.startsWith('91')) d = d.slice(2);
  return /^[6-9]\d{9}$/.test(d) ? d : null;
}

export function mobileError(v: string, required: boolean): string {
  if (!v.trim()) return required ? 'Enter the mobile number' : '';
  return normalizeMobile(v) ? '' : 'Enter a valid 10-digit Indian mobile number';
}

const OPTION_TEXT = /^[\p{L}\p{M}\p{N}‌‍ .,'’()&/+\-:]+$/u;
/** Text typed for a dropdown's "Other" choice (qualification, enquiry source). */
export function otherError(v: string, what: string, max: number): string {
  const t = v.replace(/\s+/g, ' ').trim();
  if (!t) return `Type the ${what}`;
  if (t.toLowerCase() === 'other') return `Type the ${what} instead of "Other"`;
  if (!OPTION_TEXT.test(t)) return "Use letters, digits, spaces and . , ' ( ) & / + - only";
  if (t.length > max) return `Use at most ${max} characters`;
  return '';
}
