import { Link } from 'react-router-dom';
import { Plus } from 'lucide-react';
import { useApp } from '../app/AppContext';
import { LoadError, Panel } from './ui';
import { useQuery } from '../api/client';
import type { EnquirySummary, EnquiryView } from '../api/types';
import { CARDS, VIEW_LABELS } from '../lib/enquiry';

/** The eight enquiry cards. Each opens the list it counts. */
export function EnquiryCards({ cards, active, to = (v) => `/enquiries?view=${v}`, compact }: {
  cards: EnquirySummary['cards'] | undefined; active?: EnquiryView; to?: (v: EnquiryView) => string; compact?: boolean;
}) {
  return (
    <nav className={`enq-cards ${compact ? 'enq-cards--compact' : ''}`} aria-label="Enquiry dashboard">
      {CARDS.map(({ view, hint, tone }) => {
        const n = cards?.[view];
        return (
          <Link key={view} to={to(view)} aria-current={active === view ? 'true' : undefined}
            className={`enq-card ${tone ? `enq-card--${tone}` : ''} ${tone && n ? 'has-work' : ''} ${active === view ? 'is-active' : ''}`}>
            <span>{VIEW_LABELS[view]}</span>
            <strong>{n ?? '—'}</strong>
            {!compact && <small>{hint}</small>}
          </Link>
        );
      })}
    </nav>
  );
}

/** Main dashboard section (takes the place of the former Service desk section). */
export function EnquiryPanel() {
  const { can } = useApp();
  const { data, error, reload } = useQuery<EnquirySummary>('/enquiries/summary');
  return (
    <Panel title="Enquiry dashboard" sub="Follow-ups due and where each enquiry stands" actions={
      <>
        {can('students.create') && <Link to="/enquiries/new" className="btn btn-secondary btn-sm"><Plus /> New enquiry</Link>}
        <Link to="/enquiries" className="btn btn-ghost btn-sm">Open</Link>
      </>
    }>
      {error ? <LoadError error={error} retry={reload} /> : <EnquiryCards cards={data?.cards} compact />}
    </Panel>
  );
}
