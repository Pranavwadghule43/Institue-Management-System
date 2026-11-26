/* QA-02 (approved 26 Nov 2026): money received on a cancelled bill stays on record as the customer's credit for the job.
   Only the Admin can settle the corrected replacement bill with it (a carry-over — no money is collected again, only a
   higher difference) or record an actual refund. The server enforces all of this; this panel only shows and asks.
   Amounts shown here are display only: the server calculates and checks every amount in exact rupees and paise. */
import { useRef, useState } from 'react';
import { ArrowRightLeft, HandCoins, History, Info, Undo2 } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { PayModePicker } from '../../components/PayModePicker';
import { Confirm, Field, MoneyInput } from '../../components/ui';
import { api, newKey, write } from '../../api/client';
import type { Bill, PayMode } from '../../api/types';
import { dateTime, money, n } from '../../lib/format';
import { PAY_LABEL } from '../../lib/payModes';

export function hasOpenCredit(bill?: Bill) {
  return !!bill && bill.status === 'Unpaid' && n(bill.job_credit?.available ?? '0') > 0;
}

export function BillCredit({ bill }: { bill: Bill }) {
  const { role, toast } = useApp();
  const admin = role === 'Admin';
  const [settleOpen, setSettleOpen] = useState(false);
  const [refundOpen, setRefundOpen] = useState(false);
  const [reason, setReason] = useState('');
  const [mode, setMode] = useState<PayMode>('Cash');
  const [reference, setReference] = useState('');
  const [amount, setAmount] = useState<number | ''>('');
  const [busy, setBusy] = useState(false);
  const key = useRef(newKey());

  const credit = n(bill.job_credit?.available ?? '0');
  const own = bill.this_bill_credit;
  const total = n(bill.grand_total);
  const carry = Math.min(credit, total);
  const difference = Math.max(0, total - credit);
  const left = Math.max(0, credit - total);
  const history = bill.adjustments ?? [];
  const sources = (bill.job_credit?.sources ?? []).filter((s) => n(s.available) > 0);
  const open = (setter: (v: boolean) => void) => { setReason(''); setReference(''); setMode('Cash'); setAmount(''); key.current = newKey(); setter(true); };

  const run = async (path: string, body: object, done: string) => {
    setBusy(true);
    try {
      await write(api<Bill>(path, { method: 'POST', idempotencyKey: key.current, body }));
      key.current = newKey();
      toast('success', done, bill.code);
      setSettleOpen(false);
      setRefundOpen(false);
    } catch (e) {
      toast('error', errText(e));
    } finally {
      setBusy(false);
    }
  };

  const showSettle = bill.status === 'Unpaid' && credit > 0;
  const showOwn = bill.status === 'Cancelled' && own;
  const showSettled = bill.status !== 'Unpaid' && bill.settlement && n(bill.settlement.carried_over) > 0;
  if (!showSettle && !showOwn && !showSettled && history.length === 0) return null;

  return (
    <div className="billdesk__credit" style={{ borderTop: '1px solid var(--line)', padding: 16 }}>
      {showSettle && (
        <div className="callout info" style={{ marginBottom: 12 }}>
          <HandCoins />
          <div>
            <strong>Customer credit {money(credit)}</strong> from {sources.length ? `cancelled bill${sources.length > 1 ? 's' : ''} ${sources.map((s) => s.bill).join(', ')}` : 'a cancelled bill of this job'} (already received).
            {' '}Carry-over does <strong>not</strong> collect money again. {difference > 0 ? `Only the difference of ${money(difference)} is collected.` : left > 0 ? `${money(left)} stays as unapplied credit.` : ''}
            {admin
              ? <div style={{ marginTop: 8 }}><button className="btn btn-primary btn-sm" onClick={() => open(setSettleOpen)}><ArrowRightLeft /> Settle with credit</button></div>
              : <div className="muted" style={{ marginTop: 6 }}>Only the Admin can settle this bill with the credit or record a refund.</div>}
          </div>
        </div>
      )}

      {showOwn && own && (
        <div className="callout warning" style={{ marginBottom: 12 }}>
          <Info />
          <div>
            <strong>Payment kept:</strong> {money(own.paid)} was received on this bill before it was cancelled. Unapplied: <strong>{money(own.available)}</strong>.
            {' '}It can be carried over to the replacement bill, or refunded when the money is actually returned.
            {admin && n(own.available) > 0 && (
              <div style={{ marginTop: 8 }}><button className="btn btn-secondary btn-sm" onClick={() => open(setRefundOpen)}><Undo2 /> Record refund</button></div>
            )}
          </div>
        </div>
      )}

      {showSettled && bill.settlement && (
        <div className="callout success" style={{ marginBottom: 12 }}>
          <ArrowRightLeft />
          <span>Settled: {money(bill.settlement.carried_over)} carried over from a cancelled bill (no new receipt){n(bill.settlement.cash) > 0 ? ` + ${money(bill.settlement.cash)} collected${bill.payment ? ` by ${bill.payment.mode_label}` : ''}` : ''}.</span>
        </div>
      )}

      {history.length > 0 && (
        <div>
          <div className="row" style={{ gap: 6, margin: '4px 0 8px' }}><History size={15} /><strong>Carry-overs &amp; refunds for this job</strong></div>
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th>When</th><th>Type</th><th>From → to</th><th>Mode</th><th className="ta-r">Amount</th><th>By · reason</th></tr></thead>
              <tbody>
                {history.map((a) => (
                  <tr key={a.id}>
                    <td className="num">{dateTime(a.at)}</td>
                    <td><span className={`badge ${a.kind === 'REFUND' ? 'badge--danger' : 'badge--info'}`}>{a.kind === 'REFUND' ? 'Refund' : 'Carry-over'}</span></td>
                    <td className="id">{a.from_bill}{a.to_bill ? ` → ${a.to_bill}` : ''}</td>
                    <td>{a.payment_mode ? PAY_LABEL[a.payment_mode] : 'No money moved'}</td>
                    <td className="ta-r num">{a.kind === 'REFUND' ? '− ' : ''}{money(a.amount)}</td>
                    <td style={{ whiteSpace: 'normal' }}>{a.by?.name} · {a.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <Confirm open={settleOpen} onClose={() => setSettleOpen(false)} icon={<ArrowRightLeft />} title={`Settle ${bill.code} with customer credit?`}
        body="The credit was already received on the cancelled bill. Carrying it over records no new receipt and moves no money."
        confirmLabel={difference > 0 ? `Carry over ${money(carry)} + collect ${money(difference)}` : `Carry over ${money(carry)}`} busy={busy}
        disabled={reason.trim().length < 5 || (difference > 0 && mode === 'Bank' && !reference.trim())}
        onConfirm={() => run(`/service-bills/${bill.code}/settle-with-credit`,
          { reason: reason.trim(), ...(difference > 0 ? { payment_mode: mode, reference: reference.trim() || null } : {}) }, 'Bill settled with credit')}>
        <div className="stack" style={{ gap: 12 }}>
          <div className="summary-box">
            <div className="kv"><span>Bill total</span><strong>{money(total)}</strong></div>
            <div className="kv"><span>Credit carried over (not collected again)</span><strong>{money(carry)}</strong></div>
            <div className="kv"><span>Difference to collect now</span><strong>{money(difference)}</strong></div>
            <div className="kv total"><span>Credit left after</span><strong>{money(left)}</strong></div>
          </div>
          {difference > 0 && (
            <>
              <div className="field"><span className="field__label">How the difference is paid</span><PayModePicker value={mode} onChange={setMode} dense /></div>
              {mode !== 'Cash' && <Field label="Transaction reference" required={mode === 'Bank'} htmlFor="sref"><input id="sref" className="input" value={reference} onChange={(e) => setReference(e.target.value)} /></Field>}
            </>
          )}
          <Field label="Reason" required htmlFor="sreason" hint="Minimum 5 characters — recorded in the audit log"><textarea id="sreason" className="textarea" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
        </div>
      </Confirm>

      {own && (
        <Confirm open={refundOpen} onClose={() => setRefundOpen(false)} tone="danger" icon={<Undo2 />} title={`Record a refund on ${bill.code}?`}
          body="Record only money actually returned to the customer. It is shown as cash out today, in the mode chosen."
          confirmLabel={`Record refund ${amount === '' ? '' : money(amount)}`} busy={busy}
          disabled={amount === '' || amount <= 0 || amount > n(own.available) || reason.trim().length < 5 || (mode === 'Bank' && !reference.trim())}
          onConfirm={() => run(`/service-bills/${bill.code}/refunds`,
            { amount: Number(amount).toFixed(2), payment_mode: mode, reference: reference.trim() || null, reason: reason.trim() }, 'Refund recorded')}>
          <div className="stack" style={{ gap: 12 }}>
            <Field label={`Amount returned (up to ${money(own.available)})`} required htmlFor="ramt"
              error={amount !== '' && amount > n(own.available) ? 'More than the unapplied amount' : undefined}>
              <MoneyInput id="ramt" value={amount} onChange={setAmount} allowPaise />
            </Field>
            <div className="field"><span className="field__label">Paid back by</span><PayModePicker value={mode} onChange={setMode} dense /></div>
            {mode !== 'Cash' && <Field label="Transaction reference" required={mode === 'Bank'} htmlFor="rref"><input id="rref" className="input" value={reference} onChange={(e) => setReference(e.target.value)} /></Field>}
            <Field label="Reason" required htmlFor="rreason" hint="Minimum 5 characters — recorded in the audit log"><textarea id="rreason" className="textarea" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
          </div>
        </Confirm>
      )}
    </div>
  );
}
