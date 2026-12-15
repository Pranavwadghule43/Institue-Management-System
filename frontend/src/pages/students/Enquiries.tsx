import { useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { BarChart3, CheckCircle2, FileDown, FileSpreadsheet, MessageCircle, Pencil, Phone, PhoneCall, Plus, RotateCcw, Search, Trash2 } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { Badge, Empty, Field, LoadError, PageHeader, Pagination, Panel, SkeletonRows, Tabs, pager, usePage } from '../../components/ui';
import { api, download, newKey, useQuery, write, type Page } from '../../api/client';
import type { Course, Enquiry, EnquiryActivity, EnquiryExport, EnquiryInput, EnquirySummary, EnquiryView } from '../../api/types';
import { QuickStatus, RowActions, isOpen, useEnquiryDialogs } from '../../components/EnquiryActions';
import { EnquiryCards } from '../../components/EnquiryCards';
import { EnquiryFilterBar, useEnquiryFilters } from '../../components/EnquiryFilters';
import { SubtypeChecks } from '../../components/SubtypeChecks';
import { date, dateTime, iso } from '../../lib/format';
import {
  EDUCATION_OPTIONS, GENDER_BY_TITLE, OPEN_STATUSES, OTHER, SOURCE_OPTIONS, TITLES, VIEW_LABELS, changes, joinOption, optionLabel, splitOption,
  type Gender, type Title,
} from '../../lib/enquiry';
import { cleanName, mobileError, nameError, normalizeMobile, otherError } from '../../lib/validation';
import NotFound from '../NotFound';

type OpenStatus = (typeof OPEN_STATUSES)[number];

/* ------------------------------------------------------------------ list */

/** Follow-up date with what it means today. The state comes from the server (India time). */
export function FollowUpDate({ e }: { e: Enquiry }) {
  if (!e.next_follow_up_date || !isOpen(e)) return <span className="muted">—</span>;
  return <div className="enq-due">{date(e.next_follow_up_date)}
    {e.follow_up_state === 'overdue' ? <Badge tone="danger">{e.overdue_days} day{e.overdue_days === 1 ? '' : 's'} overdue</Badge> : e.follow_up_state === 'today' ? <Badge tone="accent">Today</Badge> : null}
  </div>;
}

const FOLLOW_UP_TABS: EnquiryView[] = ['follow_up_overdue', 'follow_up_today', 'follow_up_upcoming', 'follow_up_none'];

export function EnquiryDashboard() {
  const { can, toast } = useApp();
  const { pathname, search } = useLocation();
  const filters = useEnquiryFilters();
  const { query, view, filtered, clear } = filters;
  const [page, setPage] = usePage([JSON.stringify(query)]);
  // The cards use the same filters as the list (all but the card itself), so a card always shows what it opens.
  const { data: sum } = useQuery<EnquirySummary>('/enquiries/summary', { ...query, view: '' });
  const { data: courses } = useQuery<Course[]>('/courses');
  const { data, error, loading, reload } = useQuery<Page<Enquiry>>('/enquiries', { ...query, page, page_size: 20 });
  const [exporting, setExporting] = useState<'' | 'xlsx' | 'pdf'>('');
  const [selected, setSelected] = useState<Enquiry>();
  const dialogs = useEnquiryDialogs(selected);
  const canExport = can('students.view') && can('reports.view');
  const toView = (v: EnquiryView) => {
    const p = new URLSearchParams(search);
    p.set('view', v);
    return `${pathname}?${p}`;
  };

  const exportXlsx = async () => {
    setExporting('xlsx');
    try {
      await download('/enquiries/export.xlsx', query);
    } catch (err) {
      toast('error', 'Excel export failed', errText(err));
    } finally {
      setExporting('');
    }
  };
  const exportPdf = async () => {
    setExporting('pdf');
    try {
      const out = await api<EnquiryExport>('/enquiries/export', { query });
      if (out.total > PDF_MAX_ROWS) throw new Error(`${out.total} enquiries match. A PDF holds up to ${PDF_MAX_ROWS}: narrow the filters or use Excel.`);
      const courseName = courses?.find((c) => String(c.id) === query.course_id)?.name;
      const { docToPdf, saveFile } = await import('../../lib/pdf');
      saveFile(await docToPdf(<EnquiryPdf data={out} courseName={courseName} />, `enquiries-${iso(new Date())}.pdf`));
    } catch (err) {
      toast('error', 'PDF export failed', errText(err));
    } finally {
      setExporting('');
    }
  };

  return <>
    <PageHeader title="Enquiry dashboard" sub="Follow every enquiry from first contact to admission." crumbs={[["Students", "/students"], ["Enquiries"]]}
      actions={<>
        {canExport && <Link className="btn btn-secondary" to="/enquiries/reports"><BarChart3 /> Reports</Link>}
        {canExport && <button className="btn btn-secondary" disabled={!!exporting} onClick={exportXlsx}>{exporting === 'xlsx' ? <span className="spinner" /> : <FileSpreadsheet />} Excel</button>}
        {canExport && <button className="btn btn-secondary" disabled={!!exporting} onClick={exportPdf}>{exporting === 'pdf' ? <span className="spinner" /> : <FileDown />} PDF</button>}
        {can('students.create') && <Link className="btn btn-primary" to="/enquiries/new"><Plus /> New enquiry</Link>}
      </>} />
    <EnquiryCards cards={sum?.cards} active={view} to={toView} />
    <Panel flush title={view ? VIEW_LABELS[view] : 'All enquiries'} sub={`${view?.startsWith('follow_up') && view !== 'follow_up_none' ? 'Earliest follow-up first' : 'Newest first'}. Excel and PDF include every enquiry that matches, not only this page.`}>
      <Tabs value={view ?? 'total'} onChange={(v) => filters.set({ view: v === 'total' ? '' : v })}
        tabs={[...(view && view !== 'total' && !FOLLOW_UP_TABS.includes(view) ? [{ value: view, label: VIEW_LABELS[view], count: sum?.cards[view] }] : []),
          { value: 'total' as EnquiryView, label: 'All', count: sum?.cards.total },
          ...FOLLOW_UP_TABS.map((v) => ({ value: v, label: VIEW_LABELS[v], count: sum?.cards[v], alert: v === 'follow_up_overdue' }))]} />
      <EnquiryFilterBar filters={filters} search />
      {error ? <LoadError error={error} retry={reload} /> : loading ? <SkeletonRows rows={5} cols={7} /> : data!.items.length ? <>
        <div className="table-wrap"><table className="table enq-table"><thead><tr><th>Enquiry</th><th>Student</th><th>Course</th><th>Follow-up</th><th>Last remark</th><th>Status</th><th>Responsible</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>{data!.items.map((e) => <tr key={e.code}>
            <td><Link className="id" to={`/enquiries/${e.code}`}>{e.code}</Link><div className="muted" style={{ fontSize: 12 }}>{date(e.enquiry_date)}</div></td>
            <td>{e.title ? `${e.title} ` : ''}{e.student_name}<div className="muted" style={{ fontSize: 12 }}>{e.mobile}{e.parent_mobile && <> · Parent {e.parent_mobile}</>}</div></td>
            <td>{e.course?.name ?? 'Undecided'}<div className="muted" style={{ fontSize: 12 }}>{[e.course_subtypes?.map((x) => x.name).join(', '), e.source && optionLabel(e.source, SOURCE_OPTIONS)].filter(Boolean).join(' · ')}</div></td>
            <td><FollowUpDate e={e} /></td>
            <td className="enq-note">{e.last_follow_up?.note || e.last_follow_up?.outcome || e.remark || <span className="muted">—</span>}{e.last_follow_up && <div className="muted" style={{ fontSize: 12 }}>{date(e.last_follow_up.at)}{e.last_follow_up.by && ` · ${e.last_follow_up.by}`}</div>}</td>
            <td><QuickStatus enquiry={e} onLost={() => { setSelected(e); dialogs.show('lost'); }} /></td>
            <td>{e.handling_staff?.name ?? '—'}</td>
            <td><RowActions enquiry={e} show={(d) => { setSelected(e); dialogs.show(d); }} /></td>
          </tr>)}</tbody></table></div>
        <Pagination {...pager(data, setPage)} noun="enquiries" />
      </> : <Empty icon={<Search />} title={filtered ? 'No enquiries here' : 'No enquiries yet'} body={filtered ? 'Nothing matches this card and these filters.' : 'Create the first enquiry.'}
        action={filtered ? <button className="btn btn-secondary" onClick={clear}><RotateCcw /> Show all enquiries</button> : undefined} />}
    </Panel>
    <Panel title="Staff-wise enquiry distribution" sub="Person now responsible, with the filters above">
      {sum?.by_staff.map((s) => <div className="row-between" key={s.staff_id} style={{ padding: 8 }}><span>{s.name}</span><strong>{s.count}</strong></div>)}
      {sum && !sum.total && <p className="muted">No enquiries.</p>}
    </Panel>
    {dialogs.node}
  </>;
}

/* ------------------------------------------------------------------ PDF export (drawn by the browser, so Marathi renders) */

const PDF_MAX_ROWS = 1000;
const PDF_ROWS_PER_PAGE = 16;

function EnquiryPdf({ data, courseName }: { data: EnquiryExport; courseName?: string }) {
  const pages: Enquiry[][] = [];
  for (let i = 0; i < Math.max(data.items.length, 1); i += PDF_ROWS_PER_PAGE) pages.push(data.items.slice(i, i + PDF_ROWS_PER_PAGE));
  const fl = data.filters;
  const period = `${fl.created_from ? date(String(fl.created_from)) : 'Start'} to ${fl.created_to ? date(String(fl.created_to)) : 'today'}`;
  const other = [fl.view && VIEW_LABELS[fl.view as EnquiryView], fl.status && `Status: ${fl.status}`, fl.course_id && `Course: ${courseName ?? fl.course_id}`, fl.source && `Source: ${fl.source}`, fl.q && `Search: ${fl.q}`].filter(Boolean).join(' · ');
  const cell: CSSProperties = { border: '1px solid #999', padding: '3px 4px 5px', verticalAlign: 'top', fontSize: 10, lineHeight: 1.45, wordBreak: 'break-word' };
  return <div className="doc-set">{pages.map((rows, p) => (
    <div key={p} className="doc doc--a4l" style={{ padding: '8mm' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', marginBottom: 6 }}>
        <div><b style={{ fontSize: 16 }}>Enquiries</b> <span style={{ fontSize: 11 }}>· {period}{other && ` · ${other}`}</span></div>
        <span style={{ fontSize: 10 }}>{data.total} records · page {p + 1} of {pages.length}</span>
      </div>
      <table style={{ width: '100%', borderCollapse: 'collapse', tableLayout: 'fixed' }}>
        <thead><tr>{data.columns.map((c) => <th key={c} style={{ ...cell, background: '#eee', textAlign: 'left' }}>{c}</th>)}</tr></thead>
        <tbody>{rows.map((r) => <tr key={r.code}>
          {[r.code, `${r.title ? `${r.title} ` : ''}${r.student_name}`, r.mobile, r.parent_mobile, r.education_qualification,
            `${r.course?.name ?? 'Undecided'}${r.course_subtypes.length ? ` (${r.course_subtypes.map((x) => x.name).join(', ')})` : ''}`,
            date(r.enquiry_date), r.source, r.next_follow_up_date ? date(r.next_follow_up_date) : '', r.status, r.remark, r.address,
          ].map((v, i) => <td key={i} style={cell}>{v ?? ''}</td>)}
        </tr>)}</tbody>
      </table>
      {!rows.length && <p style={{ fontSize: 12 }}>No enquiries match these filters.</p>}
      <div style={{ fontSize: 9, marginTop: 6, color: '#555' }}>Generated {dateTime(data.generated_at)} by {data.generated_by}</div>
    </div>))}</div>;
}

/* ------------------------------------------------------------------ form (new + edit) */

/** Course picker with a type-to-filter box (the client asked for a searchable list). Active courses only. */
export function CourseSelect({ courseId, subtypeIds, onChange, idPrefix, error }: { courseId: string; subtypeIds: number[]; onChange: (courseId: string, subtypeIds: number[]) => void; idPrefix: string; error?: string }) {
  const { data: courses } = useQuery<Course[]>('/courses', { active: true });
  const [find, setFind] = useState('');
  const shown = useMemo(() => {
    const t = find.trim().toLowerCase();
    return (courses ?? []).filter((c) => !t || String(c.id) === courseId || c.name.toLowerCase().includes(t) || c.code.toLowerCase().includes(t));
  }, [courses, find, courseId]);
  return <>
    <Field label="Course interested" htmlFor={`${idPrefix}-course`} error={error}>
      <div className="stack" style={{ gap: 6 }}>
        <input className="input" aria-label="Search courses" placeholder="Type to search courses" value={find} onChange={(e) => setFind(e.target.value)} />
        <select id={`${idPrefix}-course`} className="select" value={courseId} onChange={(e) => onChange(e.target.value, [])}>
          <option value="">Undecided</option>{shown.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
      </div>
    </Field>
    <SubtypeChecks courseId={courseId} value={subtypeIds} onChange={(ids) => onChange(courseId, ids)} />
  </>;
}

interface FormState {
  title: Title | ''; student_name: string; gender: Gender | ''; mobile: string; parent_mobile: string;
  education: string; education_other: string; course_id: string; course_subtype_ids: number[];
  source: string; source_other: string; next_follow_up_date: string; status: OpenStatus; remark: string; address: string;
}

const EMPTY: FormState = {
  title: '', student_name: '', gender: '', mobile: '', parent_mobile: '', education: '', education_other: '', course_id: '', course_subtype_ids: [],
  source: '', source_other: '', next_follow_up_date: '', status: 'New', remark: '', address: '',
};

function fromEnquiry(e: Enquiry): FormState {
  const edu = splitOption(e.education_qualification, EDUCATION_OPTIONS);
  const src = splitOption(e.source, SOURCE_OPTIONS);
  return {
    title: e.title ?? '', student_name: e.student_name, gender: e.gender ?? '', mobile: e.mobile, parent_mobile: e.parent_mobile ?? '',
    education: edu.choice, education_other: edu.custom, course_id: e.course ? String(e.course.id) : '', course_subtype_ids: e.course_subtypes.map((x) => x.id),
    source: src.choice, source_other: src.custom, next_follow_up_date: e.next_follow_up_date ?? '',
    status: e.status === 'Converted' || e.status === 'Not Interested' ? 'New' : e.status, remark: e.remark ?? '', address: e.address ?? '',
  };
}

function toInput(f: FormState): EnquiryInput {
  return {
    title: f.title || null, student_name: cleanName(f.student_name), gender: f.gender || null,
    mobile: normalizeMobile(f.mobile) ?? f.mobile, parent_mobile: f.parent_mobile.trim() ? normalizeMobile(f.parent_mobile) ?? f.parent_mobile : null,
    education_qualification: joinOption(f.education, f.education_other), source: joinOption(f.source, f.source_other),
    course_id: f.course_id ? Number(f.course_id) : null, course_subtype_ids: f.course_id ? f.course_subtype_ids : [],
    next_follow_up_date: f.next_follow_up_date || null, status: f.status, remark: f.remark.trim() || null, address: f.address.trim() || null,
  };
}

function validate(f: FormState, isNew: boolean, minFollowUp: string): Record<string, string> {
  const err: Record<string, string> = {};
  if (isNew && !f.title) err.title = 'Choose Mr., Mrs. or Miss';
  const n = nameError(f.student_name);
  if (n) err.student_name = n;
  const m = mobileError(f.mobile, true);
  if (m) err.mobile = m;
  const pm = mobileError(f.parent_mobile, false);
  if (pm) err.parent_mobile = pm;
  if (f.education === OTHER) {
    const e = otherError(f.education_other, 'qualification', 200);
    if (e) err.education_qualification = e;
  }
  if (f.source === OTHER) {
    const e = otherError(f.source_other, 'enquiry source', 160);
    if (e) err.source = e;
  }
  if (f.next_follow_up_date && f.next_follow_up_date < minFollowUp) err.next_follow_up_date = 'The follow-up date can’t be before the enquiry date.';
  return err;
}

function EnquiryForm({ initial, enquiry, onSubmit, submitLabel, cancelTo }: {
  initial: FormState; enquiry?: Enquiry; onSubmit: (f: FormState) => Promise<void>; submitLabel: string; cancelTo: string;
}) {
  const [form, setForm] = useState(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const today = iso(new Date());
  const enquiryDate = enquiry?.enquiry_date ?? today;
  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => {
    setForm((f) => ({ ...f, [key]: value }));
    if (errors[key as string]) setErrors((e) => ({ ...e, [key]: '' }));
  };
  const setTitle = (t: Title | '') => {
    setForm((f) => ({ ...f, title: t, gender: t ? GENDER_BY_TITLE[t] : f.gender }));
    setErrors((e) => ({ ...e, title: '', gender: '' }));
  };
  const check = (key: string, msg: string) => setErrors((e) => ({ ...e, [key]: msg }));

  const save = async () => {
    if (busy) return;
    const err = validate(form, !enquiry, enquiryDate);
    setErrors(err);
    if (Object.values(err).some(Boolean)) {
      setError('Check the highlighted fields.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await onSubmit(form);
    } catch (e) {
      const fields = (e as { fields?: Record<string, string> }).fields ?? {};
      setErrors({ ...fields, ...(fields.reference ? { source: fields.reference } : {}) });
      setError(errText(e));
      setBusy(false);
    }
  };

  return <section className="panel"><div className="panel__body">
    <div className="form-grid">
      <Field label="Title" required={!enquiry} htmlFor="en-title" error={errors.title}>
        <select id="en-title" className="select" value={form.title} onChange={(e) => setTitle(e.target.value as Title | '')}>
          <option value="">Select</option>{TITLES.map((t) => <option key={t}>{t}</option>)}
        </select>
      </Field>
      <Field label="Student full name" required htmlFor="en-name" error={errors.student_name} hint="Letters only (English or Marathi).">
        <input id="en-name" className="input" maxLength={160} autoComplete="off" value={form.student_name}
          onChange={(e) => set('student_name', e.target.value)} onBlur={() => form.student_name && check('student_name', nameError(form.student_name))} />
      </Field>
      <Field label="Gender" htmlFor="en-gender" error={errors.gender} hint={form.title ? `Selected from the title (${form.title}).` : 'Choose a title to set it.'}>
        <select id="en-gender" className="select" value={form.gender} disabled={!!form.title} onChange={(e) => set('gender', e.target.value as Gender | '')}>
          <option value="">Not set</option><option>Male</option><option>Female</option>
        </select>
      </Field>
      <Field label="Student mobile number" required htmlFor="en-phone" error={errors.mobile}>
        <input id="en-phone" className="input" type="tel" inputMode="numeric" maxLength={16} autoComplete="off" value={form.mobile}
          onChange={(e) => set('mobile', e.target.value)} onBlur={() => form.mobile && check('mobile', mobileError(form.mobile, true))} />
      </Field>
      <Field label="Parent / relative WhatsApp number" htmlFor="en-parent" error={errors.parent_mobile}>
        <input id="en-parent" className="input" type="tel" inputMode="numeric" maxLength={16} autoComplete="off" value={form.parent_mobile}
          onChange={(e) => set('parent_mobile', e.target.value)} onBlur={() => check('parent_mobile', mobileError(form.parent_mobile, false))} />
      </Field>
      <Field label="Education qualification" htmlFor="en-edu" error={form.education === OTHER ? undefined : errors.education_qualification}>
        <select id="en-edu" className="select" value={form.education} onChange={(e) => set('education', e.target.value)}>
          <option value="">Select</option>{EDUCATION_OPTIONS.map((o) => <option key={o}>{o}</option>)}
        </select>
      </Field>
      {form.education === OTHER && <Field label="Other qualification" required htmlFor="en-edu-other" error={errors.education_qualification}>
        <input id="en-edu-other" className="input" maxLength={200} value={form.education_other} onChange={(e) => set('education_other', e.target.value)} />
      </Field>}
      <CourseSelect idPrefix="en" courseId={form.course_id} subtypeIds={form.course_subtype_ids} error={errors.course_id}
        onChange={(c, s) => setForm((f) => ({ ...f, course_id: c, course_subtype_ids: s }))} />
      <Field label="Enquiry date" htmlFor="en-date" hint="Filled in automatically.">
        <input id="en-date" className="input" type="date" value={enquiryDate} readOnly disabled />
      </Field>
      <Field label="Enquiry source" htmlFor="en-src" error={form.source === OTHER ? undefined : errors.source}>
        <select id="en-src" className="select" value={form.source} onChange={(e) => set('source', e.target.value)}>
          <option value="">Select</option>{SOURCE_OPTIONS.map((o) => <option key={o}>{o}</option>)}
        </select>
      </Field>
      {form.source === OTHER && <Field label="Other source" required htmlFor="en-src-other" error={errors.source}>
        <input id="en-src-other" className="input" maxLength={160} value={form.source_other} onChange={(e) => set('source_other', e.target.value)} />
      </Field>}
      {enquiry?.status === 'Not Interested' ? <p className="muted" style={{ margin: 0, fontSize: 13 }}>Closed as Not Interested ({enquiry.lost_reason}). The Admin can reopen it to set a status or a follow-up date.</p> : <>
      <Field label="Follow-up date" htmlFor="en-follow" error={errors.next_follow_up_date}>
        <input id="en-follow" className="input" type="date" min={enquiryDate} value={form.next_follow_up_date} onChange={(e) => set('next_follow_up_date', e.target.value)} />
      </Field>
      <Field label="Enquiry status" htmlFor="en-status" error={errors.status}>
        <select id="en-status" className="select" value={form.status} onChange={(e) => set('status', e.target.value as OpenStatus)}>
          {OPEN_STATUSES.map((s) => <option key={s}>{s}</option>)}
        </select>
      </Field></>}
      <Field label="Remarks / notes" htmlFor="en-remark" error={errors.remark} className="span-2">
        <textarea id="en-remark" className="textarea" maxLength={2000} value={form.remark} onChange={(e) => set('remark', e.target.value)} />
      </Field>
      <Field label="Address" htmlFor="en-address" error={errors.address} className="span-2">
        <textarea id="en-address" className="textarea" maxLength={2000} value={form.address} onChange={(e) => set('address', e.target.value)} />
      </Field>
      {enquiry && (enquiry.guardian_name || enquiry.email) && <p className="muted span-2" style={{ margin: 0, fontSize: 13 }}>
        Saved before the form changed: {enquiry.guardian_name && <>guardian <b>{enquiry.guardian_name}</b></>}{enquiry.guardian_name && enquiry.email && ', '}{enquiry.email && <>email <b>{enquiry.email}</b></>}. Kept as it is.
      </p>}
    </div>
    {error && <p className="field__error" role="alert">{error}</p>}
  </div><div className="panel__foot">
    <Link className="btn btn-secondary" to={cancelTo}>Cancel</Link>
    <button className="btn btn-primary" disabled={busy} onClick={save}>{busy && <span className="spinner" />}{busy ? 'Saving…' : submitLabel}</button>
  </div></section>;
}

export function NewEnquiry() {
  const { toast } = useApp();
  const nav = useNavigate();
  const key = useRef(newKey()); // one key per filled-in form: a double click or a retried request saves one enquiry
  const submit = async (f: FormState) => {
    const e = await write(api<Enquiry>('/enquiries', { method: 'POST', body: toInput(f), idempotencyKey: key.current }));
    key.current = newKey();
    toast('success', e.replayed ? 'Enquiry already saved' : 'Enquiry saved', e.code);
    nav(`/enquiries/${e.code}`, { replace: true });
  };
  return <>
    <PageHeader title="New enquiry" sub="Save an enquiry before confirming admission." crumbs={[["Enquiries", "/enquiries"], ["New enquiry"]]} />
    <EnquiryForm initial={EMPTY} onSubmit={submit} submitLabel="Save enquiry" cancelTo="/enquiries" />
  </>;
}

export function EditEnquiry() {
  const { id } = useParams();
  const { toast } = useApp();
  const nav = useNavigate();
  const { data: enquiry, error, loading } = useQuery<Enquiry>(`/enquiries/${id}`);
  if (error?.status === 404) return <NotFound what="enquiry" />;
  if (error) return <LoadError error={error} />;
  if (loading || !enquiry) return <SkeletonRows rows={6} cols={2} />;
  const initial = fromEnquiry(enquiry);
  const submit = async (f: FormState) => {
    const body = changes(toInput(initial), toInput(f));
    if (!Object.keys(body).length) {
      toast('info', 'Nothing changed');
      nav(`/enquiries/${enquiry.code}`);
      return;
    }
    await write(api<Enquiry>(`/enquiries/${enquiry.code}`, { method: 'PATCH', body }));
    toast('success', 'Enquiry updated', enquiry.code);
    nav(`/enquiries/${enquiry.code}`, { replace: true });
  };
  return <>
    <PageHeader title={`Edit ${enquiry.code}`} sub={`${enquiry.student_name} · enquiry of ${date(enquiry.enquiry_date)}`} crumbs={[["Enquiries", "/enquiries"], [enquiry.code, `/enquiries/${enquiry.code}`], ["Edit"]]} />
    {enquiry.status === 'Converted' || enquiry.student_code
      ? <div className="callout warning"><span>This enquiry is converted to an admission and can’t be changed. Correct the <Link to={`/students/${enquiry.student_code}`}>student record</Link> instead.</span></div>
      : <EnquiryForm key={enquiry.updated_at} initial={initial} enquiry={enquiry} onSubmit={submit} submitLabel="Save changes" cancelTo={`/enquiries/${enquiry.code}`} />}
  </>;
}

/* ------------------------------------------------------------------ detail */

function HistoryEntry({ a }: { a: EnquiryActivity }) {
  const facts = [a.contact_mode, a.outcome, a.lost_reason && `Reason: ${a.lost_reason}`, a.next_follow_up_date && a.kind !== 'MESSAGE' && `Next follow-up ${date(a.next_follow_up_date)}`].filter(Boolean);
  return <li className={`enq-history__item ${a.kind === 'FOLLOW_UP' ? 'is-contact' : ''}`}>
    <div className="row-between"><strong>{a.action}</strong><span className="muted" style={{ fontSize: 12 }}>{dateTime(a.contacted_at ?? a.at)}{a.by && ` · ${a.by.name}`}</span></div>
    {a.kind !== 'MESSAGE' && <div style={{ fontSize: 13 }}>{a.old_status && a.old_status !== a.status ? `${a.old_status} → ${a.status}` : a.status}{facts.length > 0 && ` · ${facts.join(' · ')}`}</div>}
    {a.note && <p>{a.note}</p>}
    {a.contacted_at && Math.abs(+new Date(a.at) - +new Date(a.contacted_at)) > 10 * 60_000 && <small className="muted">Saved {dateTime(a.at)}</small>}
  </li>;
}

export function EnquiryDetail() {
  const { id } = useParams();
  const { can, role } = useApp();
  const nav = useNavigate();
  const { data: enquiry, error, loading } = useQuery<Enquiry>(`/enquiries/${id}`);
  const { data: activity } = useQuery<EnquiryActivity[]>(`/enquiries/${id}/activities`);
  const dialogs = useEnquiryDialogs(enquiry, () => nav('/enquiries', { replace: true }));
  if (error?.status === 404) return <NotFound what="enquiry" />;
  if (error) return <LoadError error={error} />;
  if (loading || !enquiry) return <SkeletonRows rows={4} cols={3} />;
  const open = isOpen(enquiry);
  const closed = enquiry.status === 'Not Interested';
  const row = (label: string, value: ReactNode) => <p><strong>{label}:</strong> {value || '—'}</p>;
  return <>
    <PageHeader title={`${enquiry.title ? `${enquiry.title} ` : ''}${enquiry.student_name} · ${enquiry.code}`} sub={`Status: ${enquiry.status} · Responsible: ${enquiry.handling_staff?.name ?? '—'}`} crumbs={[["Enquiries", "/enquiries"], [enquiry.code]]}
      actions={<>
        {(open || closed) && can('enquiries.edit') && <Link className="btn btn-secondary" to={`/enquiries/${enquiry.code}/edit`}><Pencil /> Edit</Link>}
        {(open || closed) && can('enquiries.delete') && <button className="btn btn-secondary" onClick={() => dialogs.show('delete')}><Trash2 /> Delete</button>}
        {closed && role === 'Admin' && <button className="btn btn-primary" onClick={() => dialogs.show('reopen')}><RotateCcw /> Reopen</button>}
        {enquiry.student_code ? <Link className="btn btn-primary" to={`/students/${enquiry.student_code}`}><CheckCircle2 /> View student</Link>
          : open && can('students.create') ? <Link className="btn btn-primary" to={`/students/new?enquiry=${enquiry.code}`}>Convert to admission</Link> : null}
      </>} />
    <div className="two-col"><Panel title="Activity history" sub="Newest first">
      <ol className="enq-history">{activity?.map((a, i) => <HistoryEntry key={i} a={a} />)}</ol>
    </Panel>
    <div className="stack">
      <Panel title="Follow up">
        <div className="stack">
          {closed ? <p style={{ margin: 0 }}><strong>Reason for not taking admission:</strong> {enquiry.lost_reason}</p>
            : open ? <div className="row-between"><span>Next follow-up</span><FollowUpDate e={enquiry} /></div> : <p className="muted" style={{ margin: 0 }}>Admission is confirmed. No follow-up is needed.</p>}
          {open && can('students.create') && <button className="btn btn-primary" onClick={() => dialogs.show('follow')}><PhoneCall /> Record follow-up</button>}
          <div className="row">
            <a className="btn btn-secondary" style={{ flex: 1 }} href={`tel:+91${enquiry.mobile}`}><Phone /> Call</a>
            <button className="btn btn-whatsapp" style={{ flex: 1 }} onClick={() => dialogs.show('whatsapp')}><MessageCircle /> WhatsApp</button>
          </div>
        </div>
      </Panel>
      <Panel title="Enquiry details">
      {row('Student mobile', enquiry.mobile)}
      {row('Parent / relative WhatsApp', enquiry.parent_mobile && <a href={`tel:+91${enquiry.parent_mobile}`}>{enquiry.parent_mobile}</a>)}
      {row('Gender', enquiry.gender)}
      {row('Education', enquiry.education_qualification)}
      {row('Course', `${enquiry.course?.name ?? 'Undecided'}${enquiry.course_subtypes?.length ? ` · ${enquiry.course_subtypes.map((x) => x.name).join(', ')}` : ''}`)}
      {row('Enquiry date', date(enquiry.enquiry_date))}
      {row('Enquiry source', optionLabel(enquiry.source, SOURCE_OPTIONS))}
      {row('Follow-up date', enquiry.next_follow_up_date && date(enquiry.next_follow_up_date))}
      {row('Remarks', enquiry.remark)}
      {row('Address', enquiry.address)}
      {enquiry.guardian_name && row('Guardian (older record)', enquiry.guardian_name)}
      {enquiry.email && row('Email (older record)', enquiry.email)}
      {row('Created', dateTime(enquiry.created_at))}
      </Panel>
    </div></div>
    {dialogs.node}
  </>;
}
