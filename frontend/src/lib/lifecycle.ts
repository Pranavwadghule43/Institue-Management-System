import type { StudentStatus } from '../api/types';

/** Module 06. The API (POST /students/{code}/status) is the authority; these rules only decide what the screen offers. */
export const STATUSES: StudentStatus[] = ['Active', 'Inactive', 'Completed', 'Dropout', 'Left'];
export type NewStatus = Exclude<StudentStatus, 'Left'>;

/** "Left" is from before Module 06: shown as legacy and never offered. Only the Admin can correct it, one student at a time. */
export const statusLabel = (s: string) => (s === 'Left' ? 'Left (legacy)' : s);

/** An Active student can be stopped by anyone who may edit students; every other step is the Admin's. */
export function nextStatuses(current: StudentStatus, isAdmin: boolean): NewStatus[] {
  if (current !== 'Active' && !isAdmin) return [];
  return (['Active', 'Inactive', 'Completed', 'Dropout'] as NewStatus[]).filter((s) => s !== current);
}

export const REASON_MIN = 5;
export const reasonOk = (reason: string) => reason.trim().length >= REASON_MIN;

/** Inactive and Dropout students get no other batch, except as part of the Admin's restore. */
export const canChangeBatch = (s: StudentStatus) => s !== 'Inactive' && s !== 'Dropout';

export const canRemoveFromBatch = (s: StudentStatus, removedAt: string | null) => !removedAt && (s === 'Completed' || s === 'Left');

export const STATUS_MEANING: Record<NewStatus, string> = {
  Active: 'Studying now. Needs a free seat in the batch.',
  Inactive: 'Temporary pause. The seat becomes free; the Admin can restore the student later.',
  Completed: 'Successfully completed the course. The seat becomes free.',
  Dropout: 'Left before completing the course. The seat becomes free; the student stays in all reports.',
};
