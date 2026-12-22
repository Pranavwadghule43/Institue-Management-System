import { useEffect, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowDown, ArrowUp, BadgeIndianRupee, Ban, BookOpen, Briefcase, CalendarDays, ChevronRight, ClipboardCheck, ClipboardList, Cpu, FileDown, FileSpreadsheet,
  FileText, GraduationCap, History, IndianRupee, Layers, LineChart, MessageSquareText, PieChart, Printer, Receipt, RotateCcw, Search, ShieldCheck,
  TrendingUp, UserCog, Users, Wallet, type LucideIcon,
} from 'lucide-react';
import { errText, useApp } from '../app/AppContext';
import { Empty, LoadError, PageHeader, Pagination, SkeletonRows, pager, useDebounced, usePage } from '../components/ui';
import { PrintArea } from '../components/PrintDocs';
import { DOC_MAX_ROWS, ReportDoc, numeric, show, type Cell, type ColType, type SummaryItem } from '../components/ReportDoc';
import { api, download, useQuery } from '../api/client';
import type { Course, TimeSlot } from '../api/types';
import { SOURCE_OPTIONS } from '../lib/enquiry';
import { PAY_MODES } from '../lib/payModes';
import { count, date, iso } from '../lib/format';
import NotFound from './NotFound';
import { STATUSES, statusLabel } from '../lib/lifecycle';

interface Col { key: string; label: string; type: ColType }
interface ReportMeta { slug: string; name: string; group: string; description: string; note: string | null; columns: Col[]; filters: string[]; exports: string[] }
interface ReportRows extends ReportMeta {
  items: Record<string, Cell>[]; totals: Record<string, string>; summary: SummaryItem[]; total: number; generated_at: string;
  applied_filters: Record<string, string | number>;
}
interface ReportData extends ReportRows { page: number; page_size: number; pages: number }
interface ExportData extends ReportRows { filter_text: string; generated_by: string }

const ICONS: Record<string, LucideIcon> = {
  'student-list': Users, 'course-wise': BookOpen, 'batch-wise': Layers, 'fee-collection': IndianRupee, 'fee-by-course': BookOpen, 'fee-by-mode': PieChart, 'pending-fee': BadgeIndianRupee,
  'payment-history': History, 'daily-collection': CalendarDays, expense: Receipt, 'service-income': Briefcase, 'daily-cash': Wallet,
  'monthly-income': TrendingUp, pnl: LineChart, 'staff-collection': UserCog, 'staff-activity': ClipboardList, 'deleted-records': ShieldCheck,
  'daily-service': CalendarDays, 'monthly-service': TrendingUp, 'service-revenue': BadgeIndianRupee, 'customer-history': Users,
  'pending-jobs': ClipboardList, 'completed-jobs': ClipboardCheck, 'staff-service': UserCog, 'service-payment': Wallet, 'cancelled-bills': Ban,
  'service-profit': LineChart, admissions: GraduationCap, 'admissions-course': BookOpen, 'admissions-batch': Layers, 'admissions-source': PieChart,
  'admissions-staff': UserCog, 'student-status': Users, 'computer-utilization': Cpu, 'course-performance': TrendingUp,
};
const GROUPS = ['Admissions & batches', 'Students & fees', 'Finance', 'Staff & audit', 'Services'];
// Module 02 enquiry reports live on their own screen (shared enquiry filters); the Reports page links to them, never copies them.
const ENQUIRY_REPORTS: [string, string, string][] = [
  ['monthly', 'Monthly enquiries and conversion', 'Enquiry cohort conversion and admissions per month'],
  ['status', 'Enquiry status summary', 'New, Pending, Follow-Up, Not Interested and confirmed admissions'],
  ['course', 'Course-wise enquiries', 'Enquiries per course asked for, with conversions'],
  ['source', 'Enquiry source', 'Enquiries and conversions per recorded source'],
  ['staff', 'Staff-wise enquiries', 'Responsible staff, enquiries created, follow-ups and admissions confirmed'],
  ['course-change', 'Interested vs admitted course', 'Course asked for next to the course joined'],
  ['follow-ups-today', 'Today’s follow-ups', 'Follow-ups due today'], ['follow-ups-overdue', 'Overdue follow-ups', 'Follow-ups past their date'],
  ['follow-ups-upcoming', 'Upcoming follow-ups', 'Follow-ups planned for later dates'],
  ['follow-up-history', 'Follow-up history', 'Every recorded follow-up, as saved'],
  ['follow-up-activity', 'Follow-up activity', 'Follow-ups and unique enquiries per person'],
];

export function ReportsCenter() {
  const { can } = useApp();
  const [q, setQ] = useState('');
  const { data, error } = useQuery<ReportMeta[]>('/reports');
  const match = (text: string) => !q || text.toLowerCase().includes(q.toLowerCase());
  const list = (data ?? []).filter((r) => match(r.name + r.description));
  const enquiry = can('students.view') ? ENQUIRY_REPORTS.filter(([, name, desc]) => match(name + desc)) : [];
  return (
    <>
      <PageHeader
        title="Reports"
        sub="View on screen with filters, print, or export to Excel and PDF."
        crumbs={[['Reports']]}
        actions={<div className="input-group" style={{ width: 280 }}><Search /><input className="input" placeholder="Find a report…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Find a report" /></div>}
      />
      {error ? <LoadError error={error} /> : !data ? <SkeletonRows rows={6} cols={2} /> : list.length + enquiry.length === 0 ? (
        <section className="panel"><Empty icon={<FileText />} title="No report matches" body="Try “admission”, “batch”, “fee” or “service”." /></section>
      ) : (
        <div className="report-groups">
          {!!enquiry.length && (
            <section className="panel">
              <div className="panel__head"><h2>Enquiries & follow-ups</h2><span className="muted" style={{ fontSize: 12 }}>{enquiry.length} reports</span></div>
              {enquiry.map(([slug, name, desc]) => (
                <Link key={slug} to={`/enquiries/reports?report=${slug}`} className="report-link">
                  <span className="ri"><MessageSquareText /></span><span><strong>{name}</strong><small>{desc}</small></span><ChevronRight className="go" />
                </Link>
              ))}
            </section>
          )}
          {GROUPS.map((g) => {
            const items = list.filter((r) => r.group === g);
            if (!items.length) return null;
            return (
              <section className="panel" key={g}>
                <div className="panel__head"><h2>{g}</h2><span className="muted" style={{ fontSize: 12 }}>{items.length} reports</span></div>
                {items.map((r) => {
                  const Icon = ICONS[r.slug] ?? FileText;
                  return (
                    <Link key={r.slug} to={`/reports/${r.slug}`} className="report-link">
                      <span className="ri"><Icon /></span>
                      <span><strong>{r.name}</strong><small>{r.description}</small></span>
                      <ChevronRight className="go" />
                    </Link>
                  );
                })}
              </section>
            );
          })}
        </div>
      )}
    </>
  );
}

/* ----------------------------------------------------------------- one report */

// Every filter the registry knows. Only those a report lists in `filters` are shown and sent.
const KEYS = ['date_from', 'date_to', 'course_id', 'time_slot_id', 'student_status', 'staff_id', 'source', 'kind', 'part', 'batch_state', 'seats_state',
  'payment_mode', 'fee_status', 'job_status', 'q'] as const;
type Key = (typeof KEYS)[number];
const CHOICES: Partial<Record<Key, [string, [string, string][]]>> = {
  student_status: ['All statuses', STATUSES.map((s): [string, string] => [s, statusLabel(s)])],
  source: ['All sources', [...SOURCE_OPTIONS.map((s): [string, string] => [s, s]), ['Other', 'Any typed source'], ['Not recorded', 'Not recorded']]],
  kind: ['Any duration', [['single', 'Single hour'], ['double', 'Double hour'], ['custom', 'Other timing']]],
  part: ['Any time of day', [['Morning', 'Morning'], ['Afternoon', 'Afternoon'], ['Evening', 'Evening'], ['Night', 'Night']]],
  batch_state: ['Active, inactive and ended', [['active', 'Active'], ['inactive', 'Inactive'], ['ended', 'Ended']]],
  seats_state: ['Free and full', [['free', 'Seats free'], ['full', 'Full'], ['over', 'Over capacity']]],
  payment_mode: ['All payment modes', PAY_MODES.map((m): [string, string] => [m, m])],
  fee_status: ['Any fee state', [['Overdue', 'Overdue'], ['Due Today', 'Due today'], ['Due Tomorrow', 'Due tomorrow'], ['On Track', 'On track']]],
  job_status: ['Any open status', [['Pending', 'Pending'], ['In Process', 'In process'], ['On Hold', 'On hold']]],
};
const NAMES: Partial<Record<Key, string>> = {
  course_id: 'Course', time_slot_id: 'Batch', student_status: 'Student status', staff_id: 'Staff', source: 'Enquiry source', kind: 'Duration',
  part: 'Time of day', batch_state: 'Batch state', seats_state: 'Seats', payment_mode: 'Payment mode', fee_status: 'Fee state', job_status: 'Job status',
};

const today = () => iso(new Date());
const PRESETS: [string, () => [string, string]][] = [
  ['Today', () => [today(), today()]],
  ['This month', () => { const d = new Date(); return [iso(new Date(d.getFullYear(), d.getMonth(), 1)), today()]; }],
  ['This year', () => [`${new Date().getFullYear()}-01-01`, today()]],
  ['Last 30 days', () => [iso(new Date(Date.now() - 29 * 86400000)), today()]],
];

export function ReportViewer() {
  const { slug } = useParams();
  const { toast } = useApp();
  const [params, setParams] = useSearchParams();
  const f = Object.fromEntries(KEYS.map((k) => [k, params.get(k) ?? ''])) as Record<Key, string>;
  const sort = params.get('sort') ?? '';
  const dir = params.get('dir') === 'desc' ? 'desc' : 'asc';
  const set = (change: Record<string, string>) => setParams((p) => {
    const next = new URLSearchParams(p);
    Object.entries(change).forEach(([k, v]) => (v ? next.set(k, v) : next.delete(k)));
    return next;
  }, { replace: true });
  const rangeError = f.date_from && f.date_to && f.date_to < f.date_from ? 'The end date can’t be before the start date.' : '';
  // one query for the screen, Excel, PDF and print, so all four show the same rows; an impossible range is not sent
  const query: Record<string, string> = Object.fromEntries(Object.entries({ ...f, date_to: rangeError ? '' : f.date_to, sort, dir: sort ? dir : '' }).filter(([, v]) => v));
  const [page, setPage] = usePage([JSON.stringify(query), slug]);
  const { data, error, loading, reload } = useQuery<ReportData>(`/reports/${slug}`, { ...query, page, page_size: 25 });
  const has = (k: Key) => !!data?.filters.includes(k);
  const { data: courses } = useQuery<Course[]>(data && has('course_id') ? '/courses' : null);
  const { data: slots } = useQuery<TimeSlot[]>(data && has('time_slot_id') ? '/time-slots' : null, f.course_id ? { course_id: f.course_id } : {});
  const { data: staff } = useQuery<{ id: number; name: string }[]>(data && has('staff_id') ? '/directory/staff' : null);
  const [busy, setBusy] = useState<'' | 'xlsx' | 'pdf' | 'print'>('');
  const [printing, setPrinting] = useState<ExportData>();

  // the search box types freely; the address follows a moment later
  const [text, setText] = useState(f.q);
  const typed = useDebounced(text);
  const sent = useRef(f.q);
  useEffect(() => { if (typed.trim() !== sent.current) { sent.current = typed.trim(); set({ q: typed.trim() }); } }, [typed]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (f.q !== sent.current) { sent.current = f.q; setText(f.q); } }, [f.q]);
  useEffect(() => {
    if (!printing) return;
    const done = () => setPrinting(undefined);
    window.addEventListener('afterprint', done, { once: true });
    window.print();
    return () => window.removeEventListener('afterprint', done);
  }, [printing]);

  if (error?.status === 404) return <NotFound what="report" />;
  if (error && !data) return <LoadError error={error} retry={reload} />;
  if (loading || !data) return <SkeletonRows rows={10} cols={5} />;
  const dated = has('date_from');
  const period = (r: ReportRows) => (dated ? `${date(String(r.applied_filters.date_from))} – ${date(String(r.applied_filters.date_to))}` : 'Current position');
  const filtered = KEYS.some((k) => f[k]) || !!sort;
  const label = (r: ExportData) => [period(r), r.filter_text,
    sort ? `Sorted by ${r.columns.find((c) => c.key === sort)?.label ?? sort} (${dir === 'desc' ? 'descending' : 'ascending'})` : '',
  ].filter(Boolean).join(' · ');
  const all = async () => {
    const r = await api<ExportData>(`/reports/${slug}/export`, { query });
    if (r.items.length > DOC_MAX_ROWS) throw new Error(`${r.items.length} rows. PDF and print hold up to ${DOC_MAX_ROWS}: narrow the filters or use Excel.`);
    return r;
  };
  const perPage = (r: ReportMeta) => (r.columns.length > 10 ? 14 : 22);
  const run = async (kind: 'xlsx' | 'pdf' | 'print') => {
    setBusy(kind);
    try {
      if (kind === 'xlsx') await download(`/reports/${slug}/export.xlsx`, query);
      else if (kind === 'print') setPrinting(await all());
      else {
        const r = await all();
        const { docToPdf, saveFile } = await import('../lib/pdf');
        saveFile(await docToPdf(<ReportDoc r={r} filters={label(r)} perPage={perPage(r)} />, `${slug}-${today()}.pdf`));
      }
    } catch (e) {
      toast('error', 'Export failed', errText(e));
    } finally {
      setBusy('');
    }
  };
  const sortBy = (key: string) => set({ sort: key, dir: sort === key && dir === 'asc' ? 'desc' : 'asc' });
  const pick = (k: Key, options: [string, string][], first: string, onChange?: (v: string) => void) => (
    <select key={k} className="select" aria-label={NAMES[k]} value={f[k]} onChange={(e) => (onChange ? onChange(e.target.value) : set({ [k]: e.target.value }))}>
      <option value="">{first}</option>{options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select>
  );
  const link = (key: string, row: Record<string, Cell>) => {
    const v = row[key];
    if (key === 'code' && slug === 'admissions' && v) return <Link className="id" to={`/students/${v}`}>{v}</Link>;
    if (key === 'enquiry' && v) return <Link className="id" to={`/enquiries/${v}`}>{v}</Link>;
    return null;
  };

  return (
    <>
      <PageHeader
        title={data.name}
        sub={data.description}
        crumbs={[['Reports', '/reports'], [data.name]]}
        actions={
          <>
            <button className="btn btn-secondary" disabled={!!busy || !!rangeError} onClick={() => run('print')}>{busy === 'print' ? <span className="spinner" /> : <Printer />} Print</button>
            <button className="btn btn-secondary" disabled={!!busy || !!rangeError} onClick={() => run('pdf')}>{busy === 'pdf' ? <span className="spinner" /> : <FileDown />} PDF</button>
            <button className="btn btn-primary" disabled={!!busy || !!rangeError} onClick={() => run('xlsx')}>{busy === 'xlsx' ? <span className="spinner" /> : <FileSpreadsheet />} Excel</button>
          </>
        }
      />
      {data.note && <div className="callout info" style={{ marginBottom: 14 }}><FileText /> <span>{data.note}</span></div>}
      {data.summary.length > 0 && (
        <div className="enq-cards" aria-label="Summary">
          {data.summary.map((s) => <div key={s.label} className="enq-card"><span>{s.label}</span><strong>{typeof s.value === 'number' ? count(s.value) : s.value}</strong>{s.hint && <small>{s.hint}</small>}</div>)}
        </div>
      )}
      <section className="panel">
        <div className="table-toolbar enquiry-filters">
          {has('q') && <div className="input-group"><Search /><input className="input" aria-label="Search" placeholder={/^(admissions|student-list|customer-history)/.test(data.slug) ? 'Name, ID or mobile' : 'Search'} value={text} onChange={(e) => setText(e.target.value)} /></div>}
          {dated && <>
            <label className="enquiry-filters__date">From <input className="input" type="date" aria-label="From date" value={f.date_from} max={f.date_to || undefined} onChange={(e) => set({ date_from: e.target.value })} /></label>
            <label className="enquiry-filters__date">to <input className="input" type="date" aria-label="To date" value={f.date_to} min={f.date_from || undefined} onChange={(e) => set({ date_to: e.target.value })} /></label>
            <select className="select" aria-label="Quick period" value="" onChange={(e) => { const p = PRESETS.find(([n]) => n === e.target.value); if (p) { const [a, b] = p[1](); set({ date_from: a, date_to: b }); } }}>
              <option value="">Quick period…</option>{PRESETS.map(([n]) => <option key={n}>{n}</option>)}
            </select>
          </>}
          {has('course_id') && pick('course_id', (courses ?? []).map((c) => [String(c.id), c.name]), 'All courses', (v) => set({ course_id: v, time_slot_id: '' }))}
          {has('time_slot_id') && pick('time_slot_id', (slots ?? []).map((s) => [String(s.id), `${s.name}${s.course && !f.course_id ? ` · ${s.course.name}` : ''}`]), 'All batches')}
          {has('staff_id') && pick('staff_id', (staff ?? []).map((s) => [String(s.id), s.name]), 'All staff')}
          {(Object.keys(CHOICES) as Key[]).filter(has).map((k) => pick(k, CHOICES[k]![1], CHOICES[k]![0]))}
          {filtered && <button className="btn btn-ghost btn-sm" onClick={() => { setText(''); sent.current = ''; setParams({}, { replace: true }); }}><RotateCcw /> Reset filters</button>}
          <span className="muted" style={{ marginLeft: 'auto', fontSize: 12.5 }}>{period(data)} · {count(data.total)} rows</span>
        </div>
        {rangeError && <p className="field__error" role="alert" style={{ padding: '8px 16px 0' }}>{rangeError}</p>}
        {data.items.length === 0 ? (
          <Empty icon={<FileText />} title="No data for these filters" body={dated ? 'Choose a longer period or reset the filters.' : 'Change or reset the filters.'} />
        ) : (
          <>
            <div className="table-wrap">
              <table className="table">
                <thead><tr>{data.columns.map((c) => (
                  <th key={c.key} className={numeric(c.type) ? 'ta-r' : ''} aria-sort={sort === c.key ? (dir === 'asc' ? 'ascending' : 'descending') : undefined}>
                    <button type="button" className="th-sort" onClick={() => sortBy(c.key)} title={`Sort by ${c.label}`}>
                      {c.label}{sort === c.key && (dir === 'asc' ? <ArrowUp size={12} /> : <ArrowDown size={12} />)}
                    </button>
                  </th>))}</tr></thead>
                <tbody>
                  {data.items.map((row, i) => (
                    <tr key={i}>
                      {data.columns.map((c) => (
                        <td key={c.key} className={numeric(c.type) ? 'ta-r num' : ''} style={c.type === 'money' ? { fontWeight: 600 } : undefined}>{link(c.key, row) ?? show(row[c.key], c.type)}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
                {Object.keys(data.totals).length > 0 && (
                  <tfoot>
                    <tr>{data.columns.map((c, k) => <td key={c.key} className={numeric(c.type) ? 'ta-r num' : ''}>{k === 0 ? 'Total' : data.totals[c.key] !== undefined ? show(data.totals[c.key], 'money') : ''}</td>)}</tr>
                  </tfoot>
                )}
              </table>
            </div>
            <Pagination {...pager(data, setPage)} noun="rows" />
          </>
        )}
      </section>
      {printing && <PrintArea><ReportDoc r={printing} filters={label(printing)} perPage={perPage(printing)} /></PrintArea>}
    </>
  );
}
