import { useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { CheckCircle2, Eye, FileDown, FileSpreadsheet, Pencil, Plus, RotateCcw, Search, Trash2, UserPlus } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { Confirm, Empty, Field, LoadError, PageHeader, Pagination, Panel, SkeletonRows, pager, useDebounced, usePage } from '../../components/ui';
import { api, download, newKey, useQuery, write, type Page } from '../../api/client';
import type { Course, Enquiry, EnquiryActivity, EnquiryExport, EnquiryInput, EnquiryStatus } from '../../api/types';
import { SubtypeChecks } from '../../components/SubtypeChecks';
import { date, dateTime, iso } from '../../lib/format';
import {
  EDUCATION_OPTIONS, GENDER_BY_TITLE, OPEN_STATUSES, OTHER, SOURCE_OPTIONS, STATUSES, TITLES, changes, joinOption, optionLabel, splitOption,
  type Gender, type Title,
} from '../../lib/enquiry';
import { cleanName, mobileError, nameError, normalizeMobile, otherError } from '../../lib/validation';
import NotFound from '../NotFound';

interface Summary { total: number; by_status: Record<EnquiryStatus, number>; confirmed_admissions: number; by_staff: { staff_id: number; name: string; count: number }[] }
type OpenStatus = (typeof OPEN_STATUSES)[number];

/* ------------------------------------------------------------------ list */

const NO_FILTERS = { status: '' as EnquiryStatus | '', query: '', from: '', to: '', course: '', source: '' };

export function EnquiryDashboard() {
  const { can, toast } = useApp();
  const [f, setF] = useState(NO_FILTERS);
  const set = (k: keyof typeof NO_FILTERS, v: string) => setF((x) => ({ ...x, [k]: v }));
  const q = useDebounced(f.query);
  const rangeError = f.from && f.to && f.to < f.from ? 'The end date can’t be before the start date.' : '';
  const filters = { status: f.status, q, created_from: f.from, created_to: rangeError ? '' : f.to, course_id: f.course, source: f.source };
  const [page, setPage] = usePage([f.status, q, f.from, f.to, f.course, f.source]);
  const { data: sum } = useQuery<Summary>('/enquiries/summary');
  const { data: courses } = useQuery<Course[]>('/courses');
  const { data, error, loading, reload } = useQuery<Page<Enquiry>>('/enquiries', { ...filters, page, page_size: 20 });
  const [exporting, setExporting] = useState<'' | 'xlsx' | 'pdf'>('');
  const canExport = can('students.view') && can('reports.view');
  const filtered = Object.values(f).some(Boolean);

  const exportXlsx = async () => {
    setExporting('xlsx');
    try {
      await download('/enquiries/export.xlsx', filters);
    } catch (err) {
      toast('error', 'Excel export failed', errText(err));
    } finally {
      setExporting('');
    }
  };
  const exportPdf = async () => {
    setExporting('pdf');
    try {
      const out = await api<EnquiryExport>('/enquiries/export', { query: filters });
      if (out.total > PDF_MAX_ROWS) throw new Error(`${out.total} enquiries match. A PDF holds up to ${PDF_MAX_ROWS}: narrow the filters or use Excel.`);
      const courseName = courses?.find((c) => String(c.id) === f.course)?.name;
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
        {canExport && <button className="btn btn-secondary" disabled={!!exporting} onClick={exportXlsx}>{exporting === 'xlsx' ? <span className="spinner" /> : <FileSpreadsheet />} Excel</button>}
        {canExport && <button className="btn btn-secondary" disabled={!!exporting} onClick={exportPdf}>{exporting === 'pdf' ? <span className="spinner" /> : <FileDown />} PDF</button>}
        {can('students.create') && <Link className="btn btn-primary" to="/enquiries/new"><Plus /> New enquiry</Link>}
      </>} />
    <div className="enquiry-kpis">
      <button className="panel" style={{ padding: 20, textAlign: 'left' }} onClick={() => set('status', '')}>Total enquiries<br /><strong>{sum?.total ?? '—'}</strong></button>
      {STATUSES.map((s) => <button className="panel" key={s} style={{ padding: 20, textAlign: 'left' }} onClick={() => set('status', s)}>{`${s} enquiries`}<br /><strong>{sum?.by_status[s] ?? '—'}</strong></button>)}
      <button className="panel" style={{ padding: 20, textAlign: 'left' }} onClick={() => set('status', 'Converted')}>Confirmed admissions<br /><strong>{sum?.confirmed_admissions ?? '—'}</strong></button>
    </div>
    <Panel title="Enquiries" sub="Newest first. Excel and PDF include every enquiry that matches the filters, not only this page.">
      <div className="table-toolbar enquiry-filters">
        <div className="input-group"><Search /><input className="input" aria-label="Search enquiries" placeholder="Name, mobile, parent number or enquiry ID" value={f.query} onChange={(e) => set('query', e.target.value)} /></div>
        <select className="select" aria-label="Enquiry status" value={f.status} onChange={(e) => set('status', e.target.value)}><option value="">All statuses</option>{STATUSES.map((s) => <option key={s}>{s}</option>)}</select>
        <select className="select" aria-label="Course" value={f.course} onChange={(e) => set('course', e.target.value)}><option value="">All courses</option>{courses?.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>
        <select className="select" aria-label="Enquiry source" value={f.source} onChange={(e) => set('source', e.target.value)}><option value="">All sources</option>{SOURCE_OPTIONS.map((s) => <option key={s}>{s}</option>)}</select>
        <label className="enquiry-filters__date">From <input className="input" type="date" aria-label="From date" value={f.from} max={f.to || undefined} onChange={(e) => set('from', e.target.value)} /></label>
        <label className="enquiry-filters__date">To <input className="input" type="date" aria-label="To date" value={f.to} min={f.from || undefined} onChange={(e) => set('to', e.target.value)} /></label>
        {filtered && <button className="btn btn-ghost btn-sm" onClick={() => setF(NO_FILTERS)}><RotateCcw /> Clear filters</button>}
      </div>
      {rangeError && <p className="field__error" role="alert" style={{ padding: '8px 16px 0' }}>{rangeError}</p>}
      {error ? <LoadError error={error} retry={reload} /> : loading ? <SkeletonRows rows={5} cols={7} /> : data!.items.length ? <>
        <div className="table-wrap"><table className="table"><thead><tr><th>Enquiry</th><th>Student</th><th>Course</th><th>Source</th><th>Follow-up</th><th>Status</th><th>Enquiry date</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>{data!.items.map((e) => <tr key={e.code}>
            <td className="id">{e.code}</td>
            <td>{e.title ? `${e.title} ` : ''}{e.student_name}<div className="muted">{e.mobile}{e.parent_mobile && <> · Parent {e.parent_mobile}</>}</div></td>
            <td>{e.course?.name ?? 'Undecided'}{e.course_subtypes?.length ? <div className="muted" style={{ fontSize: 12 }}>{e.course_subtypes.map((x) => x.name).join(', ')}</div> : null}</td>
            <td>{optionLabel(e.source, SOURCE_OPTIONS)}</td>
            <td>{e.next_follow_up_date ? date(e.next_follow_up_date) : '—'}</td>
            <td>{e.status}</td>
            <td>{date(e.enquiry_date)}</td>
            <td><RowActions e={e} /></td>
          </tr>)}</tbody></table></div>
        <Pagination {...pager(data, setPage)} noun="enquiries" />
      </> : <Empty icon={<Search />} title={filtered ? 'No enquiries match these filters' : 'No enquiries yet'} body={filtered ? 'Change or clear the filters.' : 'Create the first enquiry.'}
        action={filtered ? <button className="btn btn-secondary" onClick={() => setF(NO_FILTERS)}><RotateCcw /> Clear filters</button> : undefined} />}
    </Panel>
    <Panel title="Staff-wise enquiry distribution" sub="Current handling staff">
      {sum?.by_staff.map((s) => <div className="row-between" key={s.staff_id} style={{ padding: 8 }}><span>{s.name}</span><strong>{s.count}</strong></div>)}
      {sum && !sum.total && <p className="muted">No enquiries yet.</p>}
    </Panel>
  </>;
}

function RowActions({ e }: { e: Enquiry }) {
  const { can } = useApp();
  const open = e.status !== 'Converted' && !e.student_code;
  const act = (to: string, label: string, icon: ReactNode) =>
    <Link className="btn btn-ghost btn-sm" to={to} aria-label={label} title={label}>{icon}</Link>;
  return <div className="enquiry-actions">
    {act(`/enquiries/${e.code}`, `View ${e.code}`, <Eye />)}
    {open && can('enquiries.edit') && act(`/enquiries/${e.code}/edit`, `Edit ${e.code}`, <Pencil />)}
    {open && can('students.create') && act(`/students/new?enquiry=${e.code}`, `Convert ${e.code} to admission`, <UserPlus />)}
    {e.student_code && act(`/students/${e.student_code}`, `Open student ${e.student_code}`, <CheckCircle2 />)}
  </div>;
}

/* ------------------------------------------------------------------ PDF export (drawn by the browser, so Marathi renders) */

const PDF_MAX_ROWS = 1000;
const PDF_ROWS_PER_PAGE = 16;

function EnquiryPdf({ data, courseName }: { data: EnquiryExport; courseName?: string }) {
  const pages: Enquiry[][] = [];
  for (let i = 0; i < Math.max(data.items.length, 1); i += PDF_ROWS_PER_PAGE) pages.push(data.items.slice(i, i + PDF_ROWS_PER_PAGE));
  const fl = data.filters;
  const period = `${fl.created_from ? date(String(fl.created_from)) : 'Start'} to ${fl.created_to ? date(String(fl.created_to)) : 'today'}`;
  const other = [fl.status && `Status: ${fl.status}`, fl.course_id && `Course: ${courseName ?? fl.course_id}`, fl.source && `Source: ${fl.source}`, fl.q && `Search: ${fl.q}`].filter(Boolean).join(' · ');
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
    status: e.status === 'Converted' ? 'New' : e.status, remark: e.remark ?? '', address: e.address ?? '',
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
      <Field label="Follow-up date" htmlFor="en-follow" error={errors.next_follow_up_date}>
        <input id="en-follow" className="input" type="date" min={enquiryDate} value={form.next_follow_up_date} onChange={(e) => set('next_follow_up_date', e.target.value)} />
      </Field>
      <Field label="Enquiry status" htmlFor="en-status" error={errors.status}>
        <select id="en-status" className="select" value={form.status} onChange={(e) => set('status', e.target.value as OpenStatus)}>
          {OPEN_STATUSES.map((s) => <option key={s}>{s}</option>)}
        </select>
      </Field>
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

export function EnquiryDetail() {
  const { id } = useParams();
  const { can, toast } = useApp();
  const nav = useNavigate();
  const [status, setStatus] = useState<OpenStatus>('Pending');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [reason, setReason] = useState('');
  const [delBusy, setDelBusy] = useState(false);
  const { data: enquiry, error, loading } = useQuery<Enquiry>(`/enquiries/${id}`);
  const { data: activity } = useQuery<EnquiryActivity[]>(`/enquiries/${id}/activities`);
  if (error?.status === 404) return <NotFound what="enquiry" />;
  if (error) return <LoadError error={error} />;
  if (loading || !enquiry) return <SkeletonRows rows={4} cols={3} />;
  const open = enquiry.status !== 'Converted' && !enquiry.student_code;
  const save = async () => {
    setBusy(true);
    try {
      await write(api(`/enquiries/${enquiry.code}/followups`, { method: 'POST', body: { status, note } }));
      setNote('');
      toast('success', 'Enquiry updated');
    } catch (err) {
      toast('error', errText(err));
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    if (delBusy) return;
    setDelBusy(true);
    try {
      await write(api(`/enquiries/${enquiry.code}`, { method: 'DELETE', body: { reason: reason.trim() } }));
      toast('success', 'Enquiry deleted', enquiry.code);
      nav('/enquiries', { replace: true });
    } catch (err) {
      toast('error', 'Could not delete', errText(err));
      setDelBusy(false);
    }
  };
  const row = (label: string, value: ReactNode) => <p><strong>{label}:</strong> {value || '—'}</p>;
  return <>
    <PageHeader title={`${enquiry.title ? `${enquiry.title} ` : ''}${enquiry.student_name} · ${enquiry.code}`} sub={`Status: ${enquiry.status} · Handled by ${enquiry.handling_staff?.name ?? '—'}`} crumbs={[["Enquiries", "/enquiries"], [enquiry.code]]}
      actions={<>
        {open && can('enquiries.edit') && <Link className="btn btn-secondary" to={`/enquiries/${enquiry.code}/edit`}><Pencil /> Edit</Link>}
        {open && can('enquiries.delete') && <button className="btn btn-secondary" onClick={() => { setReason(''); setDeleting(true); }}><Trash2 /> Delete</button>}
        {enquiry.student_code ? <Link className="btn btn-primary" to={`/students/${enquiry.student_code}`}><CheckCircle2 /> View student</Link>
          : can('students.create') ? <Link className="btn btn-primary" to={`/students/new?enquiry=${enquiry.code}`}>Confirm admission</Link> : null}
      </>} />
    <div className="two-col"><Panel title="Enquiry details">
      {row('Student mobile', enquiry.mobile)}
      {row('Parent / relative WhatsApp', enquiry.parent_mobile)}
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
    <Panel title="Follow up"><div className="stack"><select className="select" aria-label="New status" value={status} onChange={(e) => setStatus(e.target.value as OpenStatus)}>{OPEN_STATUSES.map((s) => <option key={s}>{s}</option>)}</select><textarea className="textarea" aria-label="Follow-up notes" placeholder="Follow-up notes" value={note} onChange={(e) => setNote(e.target.value)} /><button className="btn btn-primary" disabled={busy || !open || !can('students.create')} onClick={save}>{busy && <span className="spinner" />}Save update</button></div></Panel></div>
    <Panel title="Activity history">{activity?.map((a, i) => <div key={i} className="row-between" style={{ padding: 10, borderBottom: '1px solid var(--line)' }}><span><strong>{a.action}</strong> · {a.status}{a.note && <span className="muted"> · {a.note}</span>}</span><small>{a.by?.name ?? '—'} · {dateTime(a.at)}</small></div>)}</Panel>
    <Confirm open={deleting} onClose={() => setDeleting(false)} onConfirm={remove} busy={delBusy} disabled={reason.trim().length < 5}
      tone="danger" icon={<Trash2 />} title={`Delete enquiry ${enquiry.code}?`} confirmLabel="Delete enquiry"
      body="It disappears from lists, counts and exports. The record, its history and the audit log are kept.">
      <Field label="Reason" required htmlFor="del-reason" hint="At least 5 characters. Saved in the audit log.">
        <textarea id="del-reason" className="textarea" maxLength={1000} value={reason} onChange={(e) => setReason(e.target.value)} autoFocus />
      </Field>
    </Confirm>
  </>;
}
