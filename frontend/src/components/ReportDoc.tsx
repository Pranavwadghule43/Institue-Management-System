/* Module 05: one PDF / print layout for every report (enquiry reports and the report registry). A4 landscape pages drawn by
   the browser, so Marathi text is shaped correctly; lib/pdf.ts turns the same pages into a PDF file. Moved from
   EnquiryReports (Module 02) so both report screens print the same way. */
import type { CSSProperties } from 'react';
import { count, date, dateTime, money } from '../lib/format';

export type ColType = 'text' | 'int' | 'pct' | 'date' | 'days' | 'datetime' | 'money';
export interface DocColumn { key: string; label: string; type: ColType }
export type Cell = string | number | null | undefined;
export interface SummaryItem { label: string; value: string | number; hint?: string }
export interface DocData {
  name: string; columns: DocColumn[]; items: Record<string, Cell>[]; totals: Record<string, string | number>; note?: string | null;
  generated_at: string; generated_by: string; summary?: SummaryItem[];
}

/** PDF and print hold up to this many rows; Excel holds 10,000. */
export const DOC_MAX_ROWS = 1000;

export const numeric = (type: ColType) => type === 'int' || type === 'pct' || type === 'days' || type === 'money';

export function show(v: Cell, type: ColType): string {
  if (v === null || v === undefined || v === '') return '—';
  switch (type) {
    case 'date': return date(String(v));
    case 'datetime': return dateTime(String(v));
    case 'pct': return `${v}%`;
    case 'days': return v ? String(v) : '—';
    case 'int': return count(Number(v));
    case 'money': return money(v);
    default: return String(v);
  }
}

export function ReportDoc({ r, filters, perPage = 24 }: { r: DocData; filters: string; perPage?: number }) {
  const pages: DocData['items'][] = [];
  for (let i = 0; i < Math.max(r.items.length, 1); i += perPage) pages.push(r.items.slice(i, i + perPage));
  const cell: CSSProperties = { border: '1px solid #999', padding: '3px 5px 5px', verticalAlign: 'top', fontSize: 10.5, lineHeight: 1.4, wordBreak: 'break-word' };
  const at = (type: ColType): CSSProperties => ({ ...cell, textAlign: numeric(type) ? 'right' : 'left' });
  const total = { fontWeight: 700, background: '#f5f5f5' };
  return <div className="doc-set">{pages.map((rows, p) => (
    <div key={p} className="doc doc--a4l" style={{ padding: '8mm' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12, marginBottom: 6 }}>
        <div><b style={{ fontSize: 16 }}>{r.name}</b><div style={{ fontSize: 10.5 }}>{filters}</div></div>
        <span style={{ fontSize: 10, whiteSpace: 'nowrap' }}>{r.items.length} rows · page {p + 1} of {pages.length}</span>
      </div>
      {p === 0 && !!r.summary?.length && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 18px', fontSize: 10.5, margin: '0 0 6px' }}>
          {r.summary.map((s) => <span key={s.label}>{s.label}: <b>{typeof s.value === 'number' ? count(s.value) : s.value}</b></span>)}
        </div>
      )}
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
