import type { PayMode, Payment } from '../api/types';

export const CORRECTION_REASON_MIN = 5;
export interface CorrectionForm { amount: number | ''; mode: PayMode; reference: string; remarks: string; reason: string }

/** The most a corrected payment can be: the balance, plus the wrong amount that is cancelled in the same step. */
export const correctionLimit = (balance: number, amount: number) => Math.round((balance + amount) * 100) / 100;

/** What stops the Admin from saving; '' = ready. The API checks all of it again. */
export function correctionProblem(f: CorrectionForm, old: Pick<Payment, 'amount' | 'mode' | 'reference' | 'remarks'>, limit: number): string {
  if (!f.amount || f.amount <= 0) return 'Enter the amount really received';
  if (f.amount > limit) return 'The amount is more than the student has to pay';
  if (f.mode === 'Bank' && !f.reference.trim()) return 'Transaction / UTR reference is required for bank transfers';
  if (f.amount === Number(old.amount) && f.mode === old.mode && f.reference.trim() === (old.reference ?? '') && f.remarks.trim() === (old.remarks ?? '')) return 'Nothing is changed yet';
  return f.reason.trim().length < CORRECTION_REASON_MIN ? `Give a reason of at least ${CORRECTION_REASON_MIN} characters` : '';
}

/** One printed installment box: "✓" when it is paid. Receipts from before Module 07 don't know, so they show nothing. */
export function installmentMark(x: { amount: string; paid?: string }): 'paid' | 'part' | '' {
  if (x.paid === undefined) return '';
  return Number(x.paid) >= Number(x.amount) ? 'paid' : Number(x.paid) > 0 ? 'part' : '';
}
