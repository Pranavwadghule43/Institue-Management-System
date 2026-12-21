/* Module 02: one filter set for the enquiry list and the enquiry reports, kept in the address so a dashboard card, a
   reminder or the Back button opens exactly the same list. */
import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { RotateCcw, Search, SlidersHorizontal } from 'lucide-react';
import { useDebounced } from './ui';
import { useQuery } from '../api/client';
import type { Course, EnquiryView, TimeSlot } from '../api/types';
import { SOURCE_OPTIONS, STATUSES, VIEW_LABELS, isView } from '../lib/enquiry';

const KEYS = ['view', 'status', 'q', 'created_from', 'created_to', 'course_id', 'source', 'staff_id', 'follow_up_from', 'follow_up_to', 'batch_id'] as const;
type Key = (typeof KEYS)[number];
export type EnquiryQuery = Record<Key, string>;

export function useEnquiryFilters() {
  const [params, setParams] = useSearchParams();
  const f = Object.fromEntries(KEYS.map((k) => [k, params.get(k) ?? ''])) as EnquiryQuery;
  if (!isView(f.view)) f.view = '';
  const set = (change: Partial<EnquiryQuery>) => setParams((p) => {
    const next = new URLSearchParams(p);
    Object.entries(change).forEach(([k, v]) => (v ? next.set(k, v) : next.delete(k)));
    return next;
  }, { replace: true });
  const clear = () => setParams((p) => {
    const next = new URLSearchParams(p);
    KEYS.forEach((k) => next.delete(k));
    return next;
  }, { replace: true });
  const rangeError = (f.created_from && f.created_to && f.created_to < f.created_from) || (f.follow_up_from && f.follow_up_to && f.follow_up_to < f.follow_up_from)
    ? 'The end date can’t be before the start date.' : '';
  // an impossible range is not sent: the page shows the message and keeps the start date only
  const query: EnquiryQuery = rangeError ? { ...f, created_to: f.created_to < f.created_from ? '' : f.created_to, follow_up_to: f.follow_up_to < f.follow_up_from ? '' : f.follow_up_to } : f;
  return { f, query, set, clear, rangeError, view: (f.view || undefined) as EnquiryView | undefined, filtered: KEYS.some((k) => f[k]) };
}

export function EnquiryFilterBar({ filters, search, viewPicker, dateLabel = 'Enquiry from' }: { filters: ReturnType<typeof useEnquiryFilters>; search?: boolean; viewPicker?: boolean; dateLabel?: string }) {
  const { f, set, clear, rangeError, filtered } = filters;
  const { data: courses } = useQuery<Course[]>('/courses');
  const { data: staff } = useQuery<{ id: number; name: string }[]>('/directory/staff');
  const [more, setMore] = useState(!!(f.staff_id || f.batch_id || f.follow_up_from || f.follow_up_to));
  const { data: slots } = useQuery<TimeSlot[]>(more ? '/time-slots' : null, { course_id: f.course_id });

  // The search box types freely; the address follows a moment later. A change that comes from the address wins.
  const [text, setText] = useState(f.q);
  const typed = useDebounced(text);
  const sent = useRef(f.q);
  useEffect(() => {
    if (typed.trim() !== sent.current) {
      sent.current = typed.trim();
      set({ q: typed.trim() });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [typed]);
  useEffect(() => {
    if (f.q !== sent.current) {
      sent.current = f.q;
      setText(f.q);
    }
  }, [f.q]);

  const day = (key: Key, label: string, min?: string, max?: string) => (
    <label className="enquiry-filters__date">{label} <input className="input" type="date" aria-label={label} value={f[key]} min={min || undefined} max={max || undefined} onChange={(e) => set({ [key]: e.target.value })} /></label>
  );
  return (
    <>
      <div className="table-toolbar enquiry-filters">
        {search && <div className="input-group"><Search /><input className="input" aria-label="Search enquiries" placeholder="Name, mobile, parent number or enquiry ID" value={text} onChange={(e) => setText(e.target.value)} /></div>}
        {viewPicker && <select className="select" aria-label="Follow-up status" value={f.view} onChange={(e) => set({ view: e.target.value })}>
          <option value="">All enquiries</option>{(Object.keys(VIEW_LABELS) as EnquiryView[]).filter((v) => v !== 'total').map((v) => <option key={v} value={v}>{VIEW_LABELS[v]}</option>)}
        </select>}
        <select className="select" aria-label="Enquiry status" value={f.status} onChange={(e) => set({ status: e.target.value })}><option value="">All statuses</option>{STATUSES.map((s) => <option key={s}>{s}</option>)}</select>
        <select className="select" aria-label="Course" value={f.course_id} onChange={(e) => set({ course_id: e.target.value, batch_id: '' })}><option value="">All courses</option>{courses?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>
        <select className="select" aria-label="Enquiry source" value={f.source} onChange={(e) => set({ source: e.target.value })}><option value="">All sources</option>{SOURCE_OPTIONS.map((s) => <option key={s}>{s}</option>)}</select>
        {day('created_from', dateLabel, undefined, f.created_to)}
        {day('created_to', 'to', f.created_from)}
        <button className="btn btn-ghost btn-sm" aria-expanded={more} onClick={() => setMore((m) => !m)}><SlidersHorizontal /> {more ? 'Fewer filters' : 'More filters'}</button>
        {filtered && <button className="btn btn-ghost btn-sm" onClick={clear}><RotateCcw /> Clear filters</button>}
        {more && <>
          <select className="select" aria-label="Responsible staff" value={f.staff_id} onChange={(e) => set({ staff_id: e.target.value })}><option value="">All staff</option>{staff?.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
          {day('follow_up_from', 'Follow-up from', undefined, f.follow_up_to)}
          {day('follow_up_to', 'to', f.follow_up_from)}
          <select className="select" aria-label="Batch of the admitted student" title="Only enquiries that became admissions have a batch" value={f.batch_id} onChange={(e) => set({ batch_id: e.target.value })}>
            <option value="">All batches (admitted)</option>{slots?.map((s) => <option key={s.id} value={s.id}>{s.name}{s.course && !f.course_id ? ` · ${s.course.name}` : ''}</option>)}
          </select>
        </>}
      </div>
      {rangeError && <p className="field__error" role="alert" style={{ padding: '8px 16px 0' }}>{rangeError}</p>}
    </>
  );
}
