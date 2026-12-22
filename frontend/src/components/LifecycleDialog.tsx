import { useEffect, useState } from 'react';
import { ArrowRight, Info, UserCog } from 'lucide-react';
import { ApiError, api, useQuery, write } from '../api/client';
import type { Reactivation, Student, TimeSlot } from '../api/types';
import { errText, useApp } from '../app/AppContext';
import { REASON_MIN, STATUS_MEANING, nextStatuses, reasonOk, statusLabel, type NewStatus } from '../lib/lifecycle';
import { eligibleTimeSlots } from '../lib/schedule';
import { BatchOptions } from './BatchOptions';
import { Confirm, Field } from './ui';

/** Change, restore or correct a student's status. The server checks the right, the reason and the seat again. */
export function LifecycleDialog({ open, s, onClose }: { open: boolean; s: Student; onClose: () => void }) {
  const { role, toast } = useApp();
  const choices = nextStatuses(s.status, role === 'Admin');
  const [to, setTo] = useState<NewStatus | ''>('');
  const [reason, setReason] = useState('');
  const [slot, setSlot] = useState('');
  const [busy, setBusy] = useState(false);
  const back = open && to === 'Active';
  const { data: slots } = useQuery<TimeSlot[]>(back ? '/time-slots' : null, { course_id: s.course.id, active: true, include_completed: false });
  const { data: seat, error, loading, reload } = useQuery<Reactivation>(back ? `/students/${s.code}/reactivation` : null, slot ? { time_slot_id: slot } : {});
  const others = eligibleTimeSlots(slots, s.course.id, s.course_subtypes.map((x) => x.id))?.filter((b) => b.id !== s.time_slot.id);
  useEffect(() => {
    setTo('');
    setReason('');
    setSlot('');
  }, [open]);

  const save = async () => {
    setBusy(true);
    try {
      await write(api(`/students/${s.code}/status`, { method: 'POST', body: { status: to, reason: reason.trim(), ...(back && slot ? { time_slot_id: Number(slot) } : {}) } }));
      toast('success', `${s.full_name} is now ${to}`);
      onClose();
    } catch (e) {
      toast('error', errText(e));
      if (e instanceof ApiError && e.code === 'BATCH_FULL') reload(); // nothing was saved; show the seats again
    } finally {
      setBusy(false);
    }
  };

  return (
    <Confirm open={open} onClose={onClose} icon={<UserCog />} title="Change status" body={`${s.full_name} is ${statusLabel(s.status)} now. The change is kept in the lifecycle history.`}
      confirmLabel={to === 'Active' ? 'Return to Active' : to ? `Mark ${to}` : 'Save'} tone={to === 'Dropout' ? 'danger' : 'primary'} busy={busy}
      disabled={!to || !reasonOk(reason) || (back && (loading || !seat?.eligible))} onConfirm={save}>
      <div className="stack">
        {s.status === 'Left' && <div className="callout warning"><Info /> <span>This is an older record. Change it only when you know what happened to this student: Left can’t be set again.</span></div>}
        <Field label="New status" required htmlFor="lc-to" hint={to ? STATUS_MEANING[to] : undefined}>
          <select id="lc-to" className="select" value={to} onChange={(e) => { setTo(e.target.value as NewStatus | ''); setSlot(''); }}>
            <option value="">Select…</option>
            {choices.map((c) => <option key={c}>{c}</option>)}
          </select>
        </Field>
        {back && (
          <Field label="Batch" htmlFor="lc-slot">
            <select id="lc-slot" className="select" value={slot} onChange={(e) => setSlot(e.target.value)}>
              <option value="">{`${s.batch_removed_at ? 'Last' : 'Same'} batch: ${s.time_slot.name} · ${s.time_slot.timing}`}</option>
              <BatchOptions slots={others} />
            </select>
          </Field>
        )}
        {back && (
          <div className={`callout ${error || (seat && !seat.eligible) ? 'warning' : 'info'}`} role="status">
            <ArrowRight />
            <span>
              {error ? errText(error) : loading || !seat ? 'Checking seats…' : seat.eligible ? `A seat is free (${seat.seats_left} left).` : `${seat.reason} Choose another batch.`}
              {!loading && seat?.notes.map((x) => <span key={x}> {x}</span>)}
            </span>
          </div>
        )}
        <Field label="Reason" required htmlFor="lc-reason" hint={`Minimum ${REASON_MIN} characters. Kept in the lifecycle history.`}>
          <textarea id="lc-reason" className="textarea" maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} />
        </Field>
      </div>
    </Confirm>
  );
}
