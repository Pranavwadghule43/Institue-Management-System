import { useEffect, useState, type CSSProperties } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { FileDown, FileSpreadsheet, FileText, Printer } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { BarChart, Legend, type Series } from '../../components/BarChart';
import { EnquiryFilterBar, useEnquiryFilters } from '../../components/EnquiryFilters';
import { PrintArea } from '../../components/PrintDocs';
import { Empty, LoadError, PageHeader, Panel, SkeletonRows, Tabs } from '../../components/ui';
import { api, download, useQuery } from '../../api/client';
import type { Course, EnquiryReport, TimeSlot } from '../../api/types';
import { VIEW_LABELS, isView } from '../../lib/enquiry';
import { count, date, dateTime, iso } from '../../lib/format';

const REPORTS = [
  { value: 'monthly', label: 'Monthly trends' }, { value: 'course', label: 'Course-wise' }, { value: 'status', label: 'Status summary' },
  { value: 'staff', label: 'Staff-wise' }, { value: 'source', label: 'Enquiry source' }, { value: 'batch', label: 'Batch-wise' },
  { value: 'follow-ups-today', label: 'Today’s follow-ups' }, { value: 'follow-ups-overdue', label: 'Overdue follow-ups' },
] as const;
type Slug = (typeof REPORTS)[number]['value'];
const TREND: Series[] = [{ key: 'enquiries', name: 'Enquiries', color: 'var(--series-1)' }, { key: 'admissions', name: 'Admissions in month', color: 'var(--series-3)' }];
const CONVERSION: Series[] = [{ key: 'conversion', name: 'Conversion %', color: 'var(--series-2)' }];
const DOC_MAX_ROWS = 1000;

type Cell = string | number | null | undefined;
const show = (v: Cell, type: EnquiryReport['columns'][number]['type']) =>
  v === null || v === undefined || v === '' ? '—' : type === 'date' ? date(String(v)) : type === 'pct' ? `${v}%` : type === 'days' ? (v ? String(v) : '—') : type === 'int' ? count(Number(v)) : String(v);
const numeric = (type: string) => type === 'int' || type === 'pct' || type === 'days';

export default function EnquiryReports() {
  const { toast } = useApp();
  const [params, setParams] = useSearchParams();
  const asked = params.get('report');
  const slug: Slug = REPORTS.some((r) => r.value === asked) ? (asked as Slug) : 'monthly';
  const filters = useEnquiryFilters();
  const followUps = slug.startsWith('follow-ups');
  const query = { ...filters.query, ...(followUps ? { view: '' } : {}) };
  const { data, error, loading, reload } = useQuery<EnquiryReport>(`/enquiry-reports/${slug}`, query);
  const { data: courses } = useQuery<Course[]>('/courses');
  const { data: staff } = useQuery<{ id: number; name: string }[]>('/directory/staff');
  const { data: slots } = useQuery<TimeSlot[]>(query.batch_id ? '/time-slots' : null);
  const [busy, setBusy] = useState<'' | 'xlsx' | 'pdf' | 'print'>('');
  const [printing, setPrinting] = useState<EnquiryReport>();

  const label = (r: EnquiryReport) => {
    const v = r.filters;
    const name = (list: { id: number; name: string }[] | undefined, id: Cell) => list?.find((x) => x.id === Number(id))?.name ?? id;
    return [
      `Enquiries ${v.created_from ? date(String(v.created_from)) : 'from the start'} to ${v.created_to ? date(String(v.created_to)) : 'today'}`,
      !followUps && isView(String(v.view ?? '')) && VIEW_LABELS[v.view as keyof typeof VIEW_LABELS], v.status && `Status: ${v.status}`, v.course_id && `Course: ${name(courses, v.course_id)}`,
      v.source && `Source: ${v.source}`, v.staff_id && `Staff: ${name(staff, v.staff_id)}`, v.batch_id && `Batch: ${name(slots, v.batch_id)}`,
      (v.follow_up_from || v.follow_up_to) && `Follow-up ${v.follow_up_from ? date(String(v.follow_up_from)) : 'any'} to ${v.follow_up_to ? date(String(v.follow_up_to)) : 'any'}`,
    ].filter(Boolean).join(' · ');
  };
  const all = async () => {
    const r = await api<EnquiryReport>(`/enquiry-reports/${slug}/export`, { query });
    if (r.items.length > DOC_MAX_ROWS) throw new Error(`${r.items.length} rows. PDF and print hold up to ${DOC_MAX_ROWS}: narrow the filters or use Excel.`);
    return r;
  };
  const run = async (kind: 'xlsx' | 'pdf' | 'print') => {
    setBusy(kind);
    try {
      if (kind === 'xlsx') await download(`/enquiry-reports/${slug}/export.xlsx`, query);
      else if (kind === 'print') setPrinting(await all());
      else {
        const r = await all();
        const { docToPdf, saveFile } = await import('../../lib/pdf');
        saveFile(await docToPdf(<ReportDoc r={r} filters={label(r)} />, `enquiry-report-${slug}-${iso(new Date())}.pdf`));
      }
    } catch (e) {
      toast('error', 'Export failed', errText(e));
    } finally {
      setBusy('');
    }
  };
  useEffect(() => {
    if (!printing) return;
    const done = () => setPrinting(undefined);
    window.addEventListener('afterprint', done, { once: true });
    window.print();
    return () => window.removeEventListener('afterprint', done);
  }, [printing]);

  const empty = data && !data.items.length;
  return (
    <>
      <PageHeader title="Enquiry reports" sub="Enquiries, follow-ups and conversions. Conversion counts real admissions linked to an enquiry." crumbs={[['Enquiries', '/enquiries'], ['Reports']]}
        actions={<>
          <button className="btn btn-secondary" disabled={!!busy || !data} onClick={() => run('print')}>{busy === 'print' ? <span className="spinner" /> : <Printer />} Print</button>
          <button className="btn btn-secondary" disabled={!!busy || !data} onClick={() => run('pdf')}>{busy === 'pdf' ? <span className="spinner" /> : <FileDown />} PDF</button>
          <button className="btn btn-primary" disabled={!!busy || !data} onClick={() => run('xlsx')}>{busy === 'xlsx' ? <span className="spinner" /> : <FileSpreadsheet />} Excel</button>
        </>} />
      <Tabs value={slug} tabs={REPORTS.map((r) => ({ value: r.value, label: r.label }))} onChange={(v) => setParams((p) => { const n = new URLSearchParams(p); n.set('report', v); return n; }, { replace: true })} />
      <Panel flush title={data?.name ?? 'Report'} sub={data?.note ?? undefined}>
        <EnquiryFilterBar filters={filters} viewPicker={!followUps} />
        {error ? <LoadError error={error} retry={reload} /> : loading || !data ? <SkeletonRows rows={6} cols={6} /> : empty ? (
          <Empty icon={<FileText />} title="Nothing to show" body={followUps ? 'No follow-ups here. Good work.' : 'No enquiries match these filters.'} />
        ) : <>
          {slug === 'monthly' && (
            <div className="enq-charts">
              <div><div className="row-between"><strong>Enquiries and admissions</strong><Legend series={TREND} /></div>
                <BarChart ariaLabel="Enquiries and admissions per month" mode="grouped" series={TREND} height={220} whole format={(v) => count(v)}
                  data={data.items.map((r) => ({ label: String(r.month), values: { enquiries: Number(r.enquiries), admissions: Number(r.admissions) } }))} /></div>
              <div><div className="row-between"><strong>Conversion %</strong><Legend series={CONVERSION} /></div>
                <BarChart ariaLabel="Conversion percentage per month" mode="grouped" series={CONVERSION} height={220} format={(v) => `${v}%`}
                  data={data.items.map((r) => ({ label: String(r.month), values: { conversion: Number(r.conversion) } }))} /></div>
            </div>
          )}
          <div className="table-wrap">
            <table className="table">
              <thead><tr>{data.columns.map((c) => <th key={c.key} className={numeric(c.type) ? 'ta-r' : ''}>{c.label}</th>)}</tr></thead>
              <tbody>{data.items.map((r, i) => (
                <tr key={i}>{data.columns.map((c) => (
                  <td key={c.key} className={`${numeric(c.type) ? 'ta-r num' : ''} ${c.key === 'last_note' ? 'enq-note' : ''}`}>
                    {c.key === 'code' ? <Link className="id" to={`/enquiries/${r.code}`}>{r.code}</Link> : show(r[c.key], c.type)}
                  </td>))}</tr>))}</tbody>
              {Object.keys(data.totals).length > 0 && <tfoot><tr>{data.columns.map((c, i) => <td key={c.key} className={numeric(c.type) ? 'ta-r num' : ''}>{i === 0 ? 'Total' : c.key in data.totals ? show(data.totals[c.key], c.type) : ''}</td>)}</tr></tfoot>}
            </table>
          </div>
          {data.items.length < data.total && <p className="muted" style={{ padding: 14 }}>Showing the first {data.items.length} of {data.total}. Excel, PDF and print hold every row.</p>}
        </>}
      </Panel>
      {printing && <PrintArea><ReportDoc r={printing} filters={label(printing)} /></PrintArea>}
    </>
  );
}

/** A4 landscape pages for PDF and print, drawn by the browser so Marathi text is shaped correctly. */
function ReportDoc({ r, filters }: { r: EnquiryReport; filters: string }) {
  const per = r.slug.startsWith('follow-ups') ? 14 : 24;
  const pages: EnquiryReport['items'][] = [];
  for (let i = 0; i < Math.max(r.items.length, 1); i += per) pages.push(r.items.slice(i, i + per));
  const cell: CSSProperties = { border: '1px solid #999', padding: '3px 5px 5px', verticalAlign: 'top', fontSize: 10.5, lineHeight: 1.4, wordBreak: 'break-word' };
  const at = (type: string): CSSProperties => ({ ...cell, textAlign: numeric(type) ? 'right' : 'left' });
  const total = { fontWeight: 700, background: '#f5f5f5' };
  return <div className="doc-set">{pages.map((rows, p) => (
    <div key={p} className="doc doc--a4l" style={{ padding: '8mm' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, marginBottom: 6 }}>
        <div><b style={{ fontSize: 16 }}>{r.name}</b><div style={{ fontSize: 10.5 }}>{filters}</div></div>
        <span style={{ fontSize: 10, whiteSpace: 'nowrap' }}>{r.items.length} rows · page {p + 1} of {pages.length}</span>
      </div>
      <table style={{ width: '100%', borderCollapse: 'collapse' }}>
        <thead><tr>{r.columns.map((c) => <th key={c.key} style={{ ...at(c.type), background: '#eee' }}>{c.label}</th>)}</tr></thead>
        <tbody>
          {rows.map((row, i) => <tr key={i}>{r.columns.map((c) => <td key={c.key} style={at(c.type)}>{show(row[c.key], c.type)}</td>)}</tr>)}
          {p === pages.length - 1 && !!r.items.length && Object.keys(r.totals).length > 0 && (
            <tr>{r.columns.map((c, i) => <td key={c.key} style={{ ...at(c.type), ...total }}>{i === 0 ? 'Total' : c.key in r.totals ? show(r.totals[c.key], c.type) : ''}</td>)}</tr>
          )}
        </tbody>
      </table>
      {!rows.length && <p style={{ fontSize: 12 }}>Nothing matches these filters.</p>}
      {p === pages.length - 1 && r.note && <p style={{ fontSize: 9.5, margin: '6px 0 0' }}>{r.note}</p>}
      <div style={{ fontSize: 9, marginTop: 6, color: '#555' }}>Generated {dateTime(r.generated_at)} by {r.generated_by}</div>
    </div>))}</div>;
}
