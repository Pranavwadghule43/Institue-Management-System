/* 21 Dec 2026 — forgotten password by email (replaces the recovery key). UI-side checks only: the server decides
   (backend/app/security.py password_problem and the reset endpoints). Mirrored rules: at least 10 characters, a mix of
   different characters, both entries equal. */
export const MIN_PASSWORD_LENGTH = 10;

/** The token from a reset link (#/reset-password?token=…), or '' when the link is damaged. */
export function resetTokenFrom(search: string): string {
  const t = new URLSearchParams(search).get('token') ?? '';
  return /^[A-Za-z0-9_-]{20,200}$/.test(t) ? t : '';
}

/** Why the new password can't be sent yet, or null. */
export function newPasswordIssue(password: string, again: string): string | null {
  if (password.length < MIN_PASSWORD_LENGTH) return `Use at least ${MIN_PASSWORD_LENGTH} characters.`;
  if (new Set(password).size < 4) return 'Use a mix of different characters.';
  if (password !== again) return 'The two passwords don’t match.';
  return null;
}

/** What the person typed on the Forgot password page: a username or an email address. */
export function cleanIdentifier(value: string): string {
  return value.trim().replace(/\s+/g, ' ');
}
