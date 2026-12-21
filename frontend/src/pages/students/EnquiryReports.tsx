import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { FileDown, FileSpreadsheet, FileText, Printer } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { BarChart, Legend, type Series } from '../../components/BarChart';
import { EnquiryFilterBar, useEnquiryFilters } from '../../components/EnquiryFilters';
import { PrintArea } from '../../components/PrintDocs';
import { DOC_MAX_ROWS, ReportDoc, numeric, show } from '../../components/ReportDoc';
import { Empty, LoadError, PageHeader, Panel, SkeletonRows, Tabs } from '../../components/ui';
import { api, download, useQuery } from '../../api/client';
import type { Course, EnquiryReport, TimeSlot } from '../../api/types';
import { VIEW_LABELS, isView } from '../../lib/enquiry';
import { count, date, iso } from '../../lib/format';

const REPORTS = [
  { value: 'monthly', label: 'Monthly trends' }, { value: 'course', label: 'Course-wise' }, { value: 'status', label: 'Status summary' },
  { value: 'staff', label: 'Staff-wise' }, { value: 'source', label: 'Enquiry source' }, { value: 'batch', label: 'Batch-wise' },
  { value: 'course-change', label: 'Interested vs admitted' },
  { value: 'follow-ups-today', label: 'Today’s follow-ups' }, { value: 'follow-ups-overdue', label: 'Overdue follow-ups' },
  { value: 'follow-ups-upcoming', label: 'Upcoming follow-ups' }, { value: 'follow-up-history', label: 'Follow-up history' },
  { value: 'follow-up-activity', label: 'Follow-up activity' },
] as const;
type Slug = (typeof REPORTS)[number]['value'];
const TREND: Series[] = [{ key: 'enquiries', name: 'Enquiries', color: 'var(--series-1)' }, { key: 'admissions', name: 'Admissions in month', color: 'var(--series-3)' }];
const CONVERSION: Series[] = [{ key: 'conversion', name: 'Conversion %', color: 'var(--series-2)' }];
type Cell = string | number | null | undefined;
// follow-up history and activity: the period filter selects the dates of the follow-ups (backend: by_contact_date)
const BY_CONTACT_DATE: readonly string[] = ['follow-up-history', 'follow-up-activity'];
const LISTS: readonly string[] = ['follow-ups-today', 'follow-ups-overdue', 'follow-ups-upcoming', 'follow-up-history'];

export default function EnquiryReports() {
  const { toast } = useApp();
  const [params, setParams] = useSearchParams();
  const asked = params.get('report');
  const slug: Slug = REPORTS.some((r) => r.value === asked) ? (asked as Slug) : 'monthly';
  const filters = useEnquiryFilters();
  const followUps = slug.startsWith('follow-up');
  const byContact = BY_CONTACT_DATE.includes(slug);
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
      `${r.by_contact_date ? 'Follow-ups' : 'Enquiries'} ${v.created_from ? date(String(v.created_from)) : 'from the start'} to ${v.created_to ? date(String(v.created_to)) : 'today'}`,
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
        saveFile(await docToPdf(<ReportDoc r={r} filters={label(r)} perPage={LISTS.includes(slug) ? 14 : 24} />, `enquiry-report-${slug}-${iso(new Date())}.pdf`));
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
        <EnquiryFilterBar filters={filters} viewPicker={!followUps} dateLabel={byContact ? 'Follow-ups from' : undefined} />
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
                    {c.key === 'code' ? <Link className="id" to={`/enquiries/${r.code}`}>{r.code}</Link> : show(r[c.key] as Cell, c.type)}
                  </td>))}</tr>))}</tbody>
              {Object.keys(data.totals).length > 0 && <tfoot><tr>{data.columns.map((c, i) => <td key={c.key} className={numeric(c.type) ? 'ta-r num' : ''}>{i === 0 ? 'Total' : c.key in data.totals ? show(data.totals[c.key], c.type) : ''}</td>)}</tr></tfoot>}
            </table>
          </div>
          {data.items.length < data.total && <p className="muted" style={{ padding: 14 }}>Showing the first {data.items.length} of {data.total}. Excel, PDF and print hold every row.</p>}
        </>}
      </Panel>
      {printing && <PrintArea><ReportDoc r={printing} filters={label(printing)} perPage={LISTS.includes(printing.slug) ? 14 : 24} /></PrintArea>}
    </>
  );
}
