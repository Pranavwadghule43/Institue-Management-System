import { useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  Archive, BookOpen, CalendarClock, CalendarDays, Clock, History, FileText, IndianRupee, MessageCircle, Pencil, Phone, Printer, ReceiptText, UserCog, UserMinus, UserX,
} from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import {
  Badge, Confirm, Drawer, Empty, FeeStateBadge, Field, InstBadge, LoadError, Menu, PageHeader, Panel, Progress, SkeletonRows, StatusDot, Tabs,
} from '../../components/ui';
import { ApiError, api, useQuery, write } from '../../api/client';
import type { FeeSummary, Payment, Ref, StatusEvent, Student, TimeSlot } from '../../api/types';
import { date, dateTime, iso, money, n, relDays, toDate, toPaise } from '../../lib/format';
import { feeReminderText } from '../../lib/whatsapp';
import { TemplateMessage } from '../../components/TemplateMessage';
import NotFound from '../NotFound';
import { PlanEditor, planError, type PlanRow } from '../../components/PlanEditor';
import { LifecycleDialog } from '../../components/LifecycleDialog';
import { SubtypeChecks } from '../../components/SubtypeChecks';
import { eligibleTimeSlots } from '../../lib/schedule';
import { BatchOptions } from '../../components/BatchOptions';
import { PhotoPicker, StudentPhoto, useStudentPhoto, type PickedPhoto } from '../../components/StudentPhoto';
import { EDUCATION_OPTIONS, OTHER, TITLES, joinOption, optionLabel, splitOption, type Gender, type Title } from '../../lib/enquiry';
import { studentErrors, withGender, withTitle, type StudentFields } from '../../lib/admission';
import { canChangeBatch, canRemoveFromBatch, nextStatuses, statusLabel } from '../../lib/lifecycle';
import { cleanName, normalizeMobile } from '../../lib/validation';

type Tab = 'overview' | 'fees' | 'receipts' | 'lifecycle' | 'activity';
interface Activity { at: string; type: string; title: string; by: Ref | null; ref?: string | null; note?: string | null; action?: string; changes?: { field: string; from: unknown; to: unknown }[] }
interface Profile { student: Student; enquiry: { code: string; course: string | null; date: string }; created: { at: string; by: Ref | null };
  last_change: { at: string; by: Ref | null; what: string } | null; holds_seat: boolean; status_history: StatusEvent[]; status_since: string | null;
  fees: FeeSummary | null; payments: Payment[]; receipts: { receipt_no: string; issued_at: string; amount: string }[]; last_reminded_at: string | null; activity: Activity[] }

export default function StudentProfile() {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  const { can, role } = useApp();
  const [tab, setTab] = useState<Tab>('overview');
  const [dialog, setDialog] = useState<'' | 'edit' | 'slot' | 'unbatch' | 'status' | 'archive' | 'plan'>(params.get('edit') ? 'edit' : '');
  const [wa, setWa] = useState(false);
  const { data, error, loading } = useQuery<Profile>(`/students/${id}/profile`);
  if (error?.status === 404) return <NotFound what="student" />;
  if (error) return <LoadError error={error} />;
  if (loading || !data) return <SkeletonRows rows={6} cols={4} />;
  const s = data.student;
  const fees = data.fees;
  const nx = fees?.next_due;
  const closeDialog = () => {
    setDialog('');
    if (params.get('edit')) setParams({});
  };
  const editable = !s.archived;
  const canChangeStatus = can('students.edit') && editable && nextStatuses(s.status, role === 'Admin').length > 0;

  return (
    <>
      <PageHeader title="Student profile" crumbs={[['Students', '/students'], [s.full_name]]} />
      {s.archived && <div className="callout warning" style={{ marginBottom: 16 }}><Archive /> <span>This student is archived (Deleted History). Payments and receipts remain available.</span></div>}

      <section className="panel" style={{ marginBottom: 18 }}>
        <div className="profile-head">
          <StudentPhoto code={s.code} name={s.full_name} version={s.photo_version} />
          <div className="profile-head__meta">
            <h1>
              {s.title && `${s.title} `}{s.full_name} <StatusDot s={statusLabel(s.status)} /> {fees && <FeeStateBadge s={fees.fee_state} />}
            </h1>
            <div className="profile-head__facts">
              <span className="id">{s.code}</span>
              <span><Phone /> {s.mobile}</span>
              <span><BookOpen /> {s.course.code} · {s.batch_removed_at ? 'Not in a batch' : s.time_slot.name}</span>
              {!s.batch_removed_at && <span><Clock /> {s.time_slot.timing}</span>}
              <span><CalendarDays /> Admitted {date(s.admission_date)}</span>
            </div>
          </div>
          <div className="row" style={{ flexWrap: 'wrap' }}>
            {s.status === 'Active' && (can('students.view') || can('reminders.view')) && (
              <button className="btn btn-whatsapp" onClick={() => setWa(true)}>
                <MessageCircle /> {nx && fees ? 'Remind' : 'WhatsApp'}
              </button>
            )}
            {can('fees.collect') && fees && n(fees.balance) > 0 && editable && (
              <Link className="btn btn-primary" to={`/fees/collect?student=${s.code}`}>
                <IndianRupee /> Collect fee
              </Link>
            )}
            {can('students.edit') && editable && (
              <button className="btn btn-secondary" onClick={() => setDialog('edit')}>
                <Pencil /> Edit
              </button>
            )}
            <Menu>
              {canChangeStatus && (
                <button className="menu__item" onClick={() => setDialog('status')}>
                  <UserCog /> Change status
                </button>
              )}
              {can('students.edit') && editable && canChangeBatch(s.status) && (
                <button className="menu__item" onClick={() => setDialog('slot')}>
                  <BookOpen /> {s.batch_removed_at ? 'Put into a batch' : 'Change batch'}
                </button>
              )}
              {can('students.edit') && editable && canRemoveFromBatch(s.status, s.batch_removed_at) && (
                <button className="menu__item" onClick={() => setDialog('unbatch')}>
                  <UserMinus /> Remove from batch
                </button>
              )}
              <button className="menu__item" onClick={() => window.print()}>
                <Printer /> Print profile
              </button>
              {can('students.delete') && editable && (
                <button className="menu__item danger" onClick={() => setDialog('archive')}>
                  <Archive /> Archive student
                </button>
              )}
            </Menu>
          </div>
        </div>
        {fees && (
          <div className="fee-hero">
            <div>
              <span>Net fee</span>
              <strong>{money(fees.net_fee)}</strong>
              {n(fees.discount) > 0 && <div className="muted" style={{ fontSize: 12 }}>after {money(fees.discount)} discount</div>}
            </div>
            <div>
              <span>Paid</span>
              <strong style={{ color: 'var(--success-700)' }}>{money(fees.total_paid)}</strong>
              <div className="row" style={{ gap: 8, marginTop: 4 }}>
                <Progress value={fees.paid_pct} tone="success" />
                <span className="muted num" style={{ fontSize: 12 }}>{fees.paid_pct}%</span>
              </div>
            </div>
            <div>
              <span>Balance</span>
              <strong style={{ color: n(fees.balance) ? 'var(--danger-700)' : undefined }}>{money(fees.balance)}</strong>
            </div>
            <div>
              <span>Next due</span>
              {nx ? (
                <>
                  <strong>{money(nx.amount)}</strong>
                  <div style={{ fontSize: 12, fontWeight: 600, color: fees.fee_state === 'Overdue' ? 'var(--danger-700)' : 'var(--ink-3)' }}>
                    {date(nx.due_date)} · {relDays(nx.due_date)}
                  </div>
                </>
              ) : (
                <strong style={{ color: 'var(--success-700)' }}>Fully paid</strong>
              )}
            </div>
          </div>
        )}
      </section>

      <section className="panel">
        <div style={{ padding: '0 8px' }}>
          <Tabs
            value={tab}
            onChange={setTab}
            tabs={[
              { value: 'overview', label: 'Overview' },
              ...(fees ? [{ value: 'fees' as Tab, label: 'Fees & payments', count: data.payments.length }, { value: 'receipts' as Tab, label: 'Receipts', count: data.receipts.length }] : []),
              { value: 'lifecycle', label: 'Lifecycle', count: data.status_history.length },
              { value: 'activity', label: 'Activity' },
            ]}
          />
        </div>

        {tab === 'overview' && (
          <div className="panel__body">
            <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))' }}>
              <Panel title="Personal details">
                <dl className="kv-list">
                  {s.guardian_name && <><dt>Father / guardian</dt><dd>{s.guardian_name}</dd></>}
                  <dt>Date of birth</dt>
                  <dd>{date(s.dob)}</dd>
                  <dt>Title</dt>
                  <dd>{s.title ?? '—'}</dd>
                  <dt>Gender</dt>
                  <dd>{s.gender ?? '—'}</dd>
                  <dt>Student mobile</dt>
                  <dd className="num">{s.mobile}</dd>
                  <dt>Parent mobile</dt>
                  <dd className="num">{s.parent_mobile || <span className="muted">—</span>}</dd>
                  <dt>WhatsApp</dt>
                  <dd className="num">{s.whatsapp_number && s.whatsapp_number !== s.mobile ? s.whatsapp_number : <span className="muted">Same as mobile</span>}</dd>
                  <dt>Education</dt>
                  <dd>{optionLabel(s.education_qualification, EDUCATION_OPTIONS)}</dd>
                  {s.email && <><dt>Email</dt><dd>{s.email}</dd></>}
                  <dt>Address</dt>
                  <dd>{s.address}</dd>
                </dl>
              </Panel>
              <Panel title="Enrolment">
                <dl className="kv-list">
                  <dt>Status</dt>
                  <dd>{statusLabel(s.status)}{data.status_since && ` since ${date(data.status_since)}`} <span className="muted">· {data.holds_seat ? 'holds a seat' : 'holds no seat'}</span></dd>
                  <dt>Enquiry</dt>
                  <dd><span className="id">{data.enquiry.code}</span> · {date(data.enquiry.date)}</dd>
                  <dt>Interested course</dt>
                  <dd>{data.enquiry.course ?? 'Undecided'}</dd>
                  <dt>Admitted course</dt>
                  <dd>{s.course.name}</dd>
                  <dt>Admission date</dt>
                  <dd>{date(s.admission_date)}</dd>
                  {s.course_subtypes?.length > 0 && (
                    <>
                      <dt>{s.course_subtypes.length === 1 ? 'Sub-type' : 'Sub-types'}</dt>
                      <dd>{s.course_subtypes.map((x) => x.name).join(', ')}</dd>
                    </>
                  )}
                  <dt>Duration</dt>
                  <dd>{s.course.duration_months ? `${s.course.duration_months} months` : '—'}</dd>
                  {s.batch_removed_at && <><dt>Removed from batch</dt><dd>{dateTime(s.batch_removed_at)}</dd></>}
                  <dt>{s.batch_removed_at ? 'Last batch' : 'Batch'}</dt>
                  <dd>{s.time_slot.name}</dd>
                  <dt>Timing</dt>
                  <dd>{s.time_slot.timing} · {s.time_slot.days}</dd>
                  <dt>Faculty</dt>
                  <dd>{s.time_slot.faculty ?? '—'}</dd>
                  {s.agreed_fee !== null && s.discount !== null && (
                    <>
                      <dt>Agreed fee</dt>
                      <dd className="num">{money(s.agreed_fee)}</dd>
                      <dt>Discount</dt>
                      <dd className="num">{money(s.discount)}</dd>
                    </>
                  )}
                  <dt>Created</dt>
                  <dd>{dateTime(data.created.at)} · {data.created.by?.name ?? 'Not recorded'}</dd>
                  <dt>Last updated</dt>
                  <dd>{data.last_change ? `${dateTime(data.last_change.at)} · ${data.last_change.by?.name ?? 'Not recorded'}` : dateTime(s.updated_at)}</dd>
                </dl>
              </Panel>
            </div>
          </div>
        )}

        {tab === 'fees' && fees && (
          <>
            <div className="panel__head">
              <h2>Installment schedule</h2>
              {can('fees.collect') && editable && n(fees.balance) > 0 && (
                <button className="btn btn-secondary btn-sm" onClick={() => setDialog('plan')}><CalendarClock /> Edit installment plan</button>
              )}
            </div>
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr><th>#</th><th>Due date</th><th className="ta-r">Amount</th><th className="ta-r">Paid</th><th>Status</th></tr>
                </thead>
                <tbody>
                  {fees.schedule.map((r) => (
                    <tr key={r.no}>
                      <td>{r.label}</td>
                      <td>{date(r.due_date)}</td>
                      <td className="ta-r num">{money(r.amount)}</td>
                      <td className="ta-r num">{money(r.paid)}</td>
                      <td><InstBadge s={r.state} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="panel__head" style={{ borderTop: '1px solid var(--line)' }}><h2>Payment history</h2></div>
            <PaymentsTable rows={data.payments} />
          </>
        )}

        {tab === 'receipts' &&
          (data.receipts.length ? (
            <div className="table-wrap">
              <table className="table">
                <tbody>
                  {data.receipts.map((x) => (
                    <tr key={x.receipt_no}>
                      <td>
                        <div className="row">
                          <span className="feed-item__ico money"><ReceiptText /></span>
                          <div>
                            <div className="id" style={{ fontWeight: 600, color: 'var(--ink)' }}>{x.receipt_no}</div>
                            <div className="muted" style={{ fontSize: 12 }}>{dateTime(x.issued_at)}</div>
                          </div>
                        </div>
                      </td>
                      <td className="ta-r num" style={{ fontWeight: 700 }}>{money(x.amount)}</td>
                      <td className="ta-r">
                        <Link className="btn btn-secondary btn-sm" to={`/fees/receipts/${x.receipt_no}`}><Printer /> View / print</Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty icon={<FileText />} title="No receipts yet" body="Receipts appear here after the first fee payment." />
          ))}

        {tab === 'lifecycle' && (
          <>
            {s.status === 'Left' && (
              <div className="callout warning" style={{ margin: 16 }}>
                <History /> <span>Left is a status from before Inactive and Dropout existed. It is never changed automatically. The Admin can correct this student with a reason.</span>
              </div>
            )}
            {data.status_history.length ? (
              <div className="table-wrap">
                <table className="table">
                  <thead><tr><th>Date & time</th><th>From</th><th>To</th><th>Reason</th><th>Changed by</th></tr></thead>
                  <tbody>
                    {data.status_history.map((h, i) => (
                      <tr key={i}>
                        <td>{dateTime(h.at)}</td>
                        <td>{statusLabel(h.from ?? '—')}</td>
                        <td><StatusDot s={statusLabel(h.to ?? '—')} />{h.kind !== 'change' && <div className="muted" style={{ fontSize: 12 }}>{h.kind === 'restore' ? 'Restored' : 'Correction'}</div>}</td>
                        <td style={{ whiteSpace: 'normal' }}>{h.reason ?? <span className="muted">Not recorded</span>}</td>
                        <td>{h.by?.name ?? 'Not recorded'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty icon={<History />} title="No status changes" body={s.status === 'Active' ? `Active since the admission on ${date(s.admission_date)}.` : `${statusLabel(s.status)}. When and why was not recorded.`} />
            )}
          </>
        )}

        {tab === 'activity' && (
          <div className="panel__body">
            <div className="timeline">
              {data.activity.map((a, i) => (
                <div className="tl-item" key={i}>
                  <span className={`tl-item__dot ${a.type === 'payment' ? 'success' : a.type === 'reversal' ? 'danger' : a.type === 'reminder' ? 'info' : 'primary'}`}>
                    {a.type === 'payment' || a.type === 'reversal' ? <IndianRupee /> : a.type === 'reminder' ? <MessageCircle /> : <BookOpen />}
                  </span>
                  <div className="tl-item__title">{a.title}</div>
                  <div className="tl-item__meta">{dateTime(a.at)}{a.by && ` · by ${a.by.name}`}{a.ref && ` · ${a.ref}`}</div>
                  {a.changes?.map((c) => <div className="tl-item__meta" key={c.field}>{c.field}: {String(c.from ?? '—')} → {String(c.to ?? '—')}</div>)}
                  {a.note && <div className="tl-item__note">{a.note}</div>}
                </div>
              ))}
              <div className="tl-item">
                <span className="tl-item__dot primary"><BookOpen /></span>
                <div className="tl-item__title">Admitted to {s.course.code}</div>
                <div className="tl-item__meta">{date(s.admission_date)}</div>
              </div>
            </div>
          </div>
        )}
      </section>

      {wa && (
        <TemplateMessage context="student" code={s.code} name={s.full_name} close={() => setWa(false)}
          categories={[...(nx && fees && can('reminders.view') ? ['fee_reminder' as const] : []), ...(can('students.view') ? ['batch_reminder' as const, 'admission_confirmation' as const] : [])]}
          numbers={{ student: s.whatsapp_number || s.mobile, parent: s.parent_mobile }}
          fallback={nx && fees ? { fee_reminder: feeReminderText(s.full_name, nx.amount, nx.due_date, fees.balance) } : {}} />
      )}
      <EditStudent open={dialog === 'edit'} s={s} onClose={closeDialog} />
      <ChangeSlot open={dialog === 'slot'} s={s} onClose={closeDialog} />
      {fees && <EditPlan open={dialog === 'plan'} s={s} fees={fees} onClose={closeDialog} />}
      <ReasonDialog
        open={dialog === 'archive'}
        onClose={closeDialog}
        title={`Archive ${s.full_name}?`}
        body="The student moves to Deleted History. Payments and receipts are kept."
        required
        confirmLabel="Archive student"
        run={(reason) => api(`/students/${s.code}/archive`, { method: 'POST', body: { reason } })}
      />
      <ReasonDialog
        open={dialog === 'unbatch'}
        onClose={closeDialog}
        title={`Remove ${s.full_name} from the batch?`}
        body={`The student leaves ${s.time_slot.name}. The profile, payments, receipts and history are kept.`}
        required
        confirmLabel="Remove from batch"
        run={(reason) => api(`/students/${s.code}/remove-from-batch`, { method: 'POST', body: { reason } })}
      />
      <LifecycleDialog open={dialog === 'status'} s={s} onClose={closeDialog} />
    </>
  );
}

function ReasonDialog({ open, onClose, title, body, required, confirmLabel, run }: { open: boolean; onClose: () => void; title: string; body: string; required: boolean; confirmLabel: string; run: (reason: string) => Promise<unknown> }) {
  const { toast } = useApp();
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => setReason(''), [open]);
  return (
    <Confirm open={open} onClose={onClose} tone="danger" icon={<UserX />} title={title} body={body} confirmLabel={confirmLabel} busy={busy}
      disabled={required && reason.trim().length < 5}
      onConfirm={async () => {
        setBusy(true);
        try {
          await write(run(reason.trim()));
          toast('success', 'Saved');
          onClose();
        } catch (e) {
          toast('error', errText(e));
        } finally {
          setBusy(false);
        }
      }}>
      <Field label="Reason" required={required} hint={required ? 'Minimum 5 characters — kept in the audit log' : 'Optional'} htmlFor="sreason">
        <textarea id="sreason" className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} />
      </Field>
    </Confirm>
  );
}

function EditStudent({ open, s, onClose }: { open: boolean; s: Student; onClose: () => void }) {
  const { toast } = useApp();
  const init = (): StudentFields & { guardian: string; email: string } => {
    const edu = splitOption(s.education_qualification, EDUCATION_OPTIONS);
    const sameWa = !s.whatsapp_number || s.whatsapp_number === s.mobile;
    return { title: s.title ?? '', name: s.full_name, gender: (s.gender as Gender | null) ?? '', dob: s.dob, phone: s.mobile, parent: s.parent_mobile ?? '', sameWa,
      whatsapp: sameWa ? '' : s.whatsapp_number!, address: s.address, education: edu.choice, educationOther: edu.custom, guardian: s.guardian_name ?? '', email: s.email ?? '' };
  };
  const [f, setF] = useState(init);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  // sub-types are only sent when changed, so an edit never drops one that was made inactive later
  const [subs, setSubs] = useState<number[] | null>(null);
  const [photo, setPhoto] = useState<PickedPhoto | null>();  // undefined = not touched, null = remove
  const stored = useStudentPhoto(s.code, open ? s.photo_version : null);
  useEffect(() => () => { if (photo) URL.revokeObjectURL(photo.url); }, [photo]);
  useEffect(() => {
    if (open) {
      setF(init());
      setSubs(null);
      setPhoto(undefined);
      setErrs({});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((x) => ({ ...x, [k]: v }));
  const save = async () => {
    if (busy) return;
    // Only what changed is checked and sent, so an older value the new rules would refuse never blocks another edit.
    const mobile = normalizeMobile(f.phone) ?? f.phone;
    const after: Record<string, unknown> = {
      full_name: cleanName(f.name), title: f.title || null, gender: f.gender || null, dob: f.dob, mobile, parent_mobile: normalizeMobile(f.parent) ?? (f.parent.trim() || null),
      whatsapp_number: f.sameWa ? mobile : normalizeMobile(f.whatsapp) ?? f.whatsapp, address: f.address.trim(), education_qualification: joinOption(f.education, f.educationOther),
      guardian_name: f.guardian.trim() || null, email: f.email.trim() || null,
    };
    const before: Record<string, unknown> = { ...s, whatsapp_number: s.whatsapp_number ?? s.mobile };
    const body = Object.fromEntries(Object.entries(after).filter(([k, v]) => v !== (before[k] ?? null)));
    if (subs !== null) body.course_subtype_ids = subs;
    const found = studentErrors(f, iso(new Date()));
    const apiName: Record<string, string> = { name: 'full_name', gender: 'gender', dob: 'dob', phone: 'mobile', parent: 'parent_mobile', whatsapp: 'whatsapp_number', address: 'address', education: 'education_qualification' };
    const problems = Object.fromEntries(Object.entries(found).map(([k, v]) => [apiName[k], v]).filter(([k]) => k in body || (k === 'education_qualification' && f.education === OTHER)));
    setErrs(problems);
    if (Object.keys(problems).length) return;
    setBusy(true);
    try {
      if (Object.keys(body).length) await api(`/students/${s.code}`, { method: 'PATCH', body });
      if (photo) {
        const form = new FormData();
        form.append('photo', photo.file);
        await api(`/students/${s.code}/photo`, { method: 'PUT', body: form });
      } else if (photo === null && s.photo_version) await api(`/students/${s.code}/photo`, { method: 'DELETE' });
      await write(Promise.resolve()); // reload what is on screen
      toast('success', 'Student updated');
      onClose();
    } catch (e) {
      setErrs((e as { fields?: Record<string, string> }).fields ?? {});
      toast('error', errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Drawer open={open} onClose={onClose} title="Edit student" sub={`${s.code} · course and fees can’t be changed here`}
      foot={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={busy} onClick={save}>{busy && <span className="spinner" />}Save changes</button></>}>
      <div className="form-grid">
        <PhotoPicker url={photo ? photo.url : photo === null ? undefined : stored} name={f.name} onChange={setPhoto} error={errs.photo} />
        <Field label="Title" error={errs.title} htmlFor="e-title"><select id="e-title" className="select" value={f.title} onChange={(e) => setF((x) => withTitle(x, e.target.value as Title | ''))}><option value="">Select</option>{TITLES.map((t) => <option key={t}>{t}</option>)}</select></Field>
        <Field label="Full name" required error={errs.full_name} htmlFor="e-name"><input id="e-name" className="input" value={f.name} onChange={(e) => set('name', e.target.value)} /></Field>
        <Field label="Date of birth" required error={errs.dob} htmlFor="e-dob"><input id="e-dob" type="date" className="input" max={iso(new Date())} value={f.dob} onChange={(e) => set('dob', e.target.value)} /></Field>
        <Field label="Gender" error={errs.gender} htmlFor="e-gen"><select id="e-gen" className="select" value={f.gender} onChange={(e) => setF((x) => withGender(x, e.target.value as Gender))}>{!f.gender && <option value="">Select</option>}<option>Male</option><option>Female</option></select></Field>
        <Field label="Student mobile" required error={errs.mobile} htmlFor="e-m"><input id="e-m" className="input num" value={f.phone} onChange={(e) => set('phone', e.target.value)} /></Field>
        <Field label="Parent mobile" error={errs.parent_mobile} htmlFor="e-pm"><input id="e-pm" className="input num" value={f.parent} onChange={(e) => set('parent', e.target.value)} /></Field>
        <Field label="WhatsApp number" error={errs.whatsapp_number} htmlFor="e-wa">
          <input id="e-wa" className="input num" disabled={f.sameWa} value={f.sameWa ? f.phone : f.whatsapp} onChange={(e) => set('whatsapp', e.target.value)} />
          <label className="check" style={{ marginTop: 2 }}><input type="checkbox" checked={f.sameWa} onChange={(e) => set('sameWa', e.target.checked)} /> Same as student mobile</label>
        </Field>
        <Field label="Education qualification" error={errs.education_qualification} htmlFor="e-edu">
          <select id="e-edu" className="select" value={f.education} onChange={(e) => set('education', e.target.value)}><option value="">Select</option>{EDUCATION_OPTIONS.map((o) => <option key={o}>{o}</option>)}</select>
          {f.education === OTHER && <input className="input" style={{ marginTop: 6 }} aria-label="Other qualification" placeholder="Type the qualification" maxLength={200} value={f.educationOther} onChange={(e) => set('educationOther', e.target.value)} />}
        </Field>
        {s.guardian_name && <Field label="Father / guardian" hint="From an older record" error={errs.guardian_name} htmlFor="e-g"><input id="e-g" className="input" value={f.guardian} onChange={(e) => set('guardian', e.target.value)} /></Field>}
        {s.email && <Field label="Email" hint="From an older record" error={errs.email} htmlFor="e-em"><input id="e-em" className="input" value={f.email} onChange={(e) => set('email', e.target.value)} /></Field>}
        <Field label="Address" required className="span-2" error={errs.address} htmlFor="e-addr"><textarea id="e-addr" className="textarea" rows={2} value={f.address} onChange={(e) => set('address', e.target.value)} /></Field>
        <SubtypeChecks courseId={open ? s.course.id : null} value={subs ?? s.course_subtypes.map((x) => x.id)} onChange={setSubs} error={errs.course_subtype_ids ?? errs.course_subtype_id} />
      </div>
    </Drawer>
  );
}

// 16 Nov (client): change the dates and amounts still to be paid. Money already received stays where it is.
function EditPlan({ open, s, fees, onClose }: { open: boolean; s: Student; fees: FeeSummary; onClose: () => void }) {
  const { toast } = useApp();
  const remaining = (): PlanRow[] => fees.schedule.filter((r) => r.no > 0 && n(r.paid) < n(r.amount)).map((r) => ({
    due: r.due_date, amount: (toPaise(r.amount) - toPaise(r.paid)) / 100,
  }));
  const [rows, setRows] = useState<PlanRow[]>(remaining);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [tried, setTried] = useState(false);
  const [serverErr, setServerErr] = useState('');
  useEffect(() => {
    if (open) {
      setRows(remaining());
      setReason('');
      setTried(false);
      setServerErr('');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const balance = n(fees.balance);
  const settled = fees.schedule.filter((r) => r.no > 0 && n(r.paid) > 0);
  const problem = planError(rows, balance, s.admission_date);
  const save = async () => {
    setTried(true);
    if (problem) return;
    setBusy(true);
    try {
      await write(api(`/students/${s.code}/installment-plan`, { method: 'PUT', body: { installments: rows.map((r) => ({ due_date: r.due, amount: String(r.amount) })), reason: reason.trim() || null } }));
      toast('success', 'Installment plan updated', `${rows.length} ${rows.length === 1 ? 'installment' : 'installments'} · ${money(balance)}`);
      onClose();
    } catch (e) {
      setServerErr(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Drawer open={open} onClose={onClose} title="Edit installment plan" sub={`${s.full_name} · ${money(balance)} still to be paid`}
      foot={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={busy} onClick={save}>{busy && <span className="spinner" />}Save plan</button></>}>
      <div className="stack">
        <p className="muted" style={{ fontSize: 13, margin: 0 }}>
          Total fee stays {money(fees.net_fee)}; {money(fees.total_paid)} already received stays as it is.
          {settled.length > 0 && ` ${settled.length === 1 ? 'Installment 1 keeps' : `Installments 1–${settled.length} keep`} what was paid on ${settled.length === 1 ? 'it' : 'them'}.`}
        </p>
        <PlanEditor rows={rows} onChange={setRows} balance={balance} minDate={s.admission_date} startNo={settled.length + 1} error={(tried && problem) || serverErr || null}
          paidFirst={{ label: 'Already received', amount: n(fees.total_paid), note: 'stays as it is' }} />
        <Field label="Reason" hint="Saved in the audit log" htmlFor="ep-r"><textarea id="ep-r" className="textarea" placeholder="e.g. Parent asked to pay on the 10th" value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </div>
    </Drawer>
  );
}

function ChangeSlot({ open, s, onClose }: { open: boolean; s: Student; onClose: () => void }) {
  const { toast } = useApp();
  const [slot, setSlot] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const { data: slots, error, loading, reload } = useQuery<TimeSlot[]>(open ? '/time-slots' : null, { course_id: s.course.id, active: true, include_completed: false });
  const subtypeIds = s.course_subtypes.length ? s.course_subtypes.map((subtype) => subtype.id) : s.course_subtype ? [s.course_subtype.id] : [];
  const eligible = eligibleTimeSlots(slots, s.course.id, subtypeIds)?.filter((option) => s.batch_removed_at || option.id !== s.time_slot.id);
  const selected = eligible?.some((option) => String(option.id) === slot && !option.is_full) ?? false;
  useEffect(() => {
    setSlot('');
    setReason('');
  }, [open]);
  const save = async () => {
    setBusy(true);
    try {
      await write(api(`/students/${s.code}/change-time-slot`, { method: 'POST', body: { time_slot_id: Number(slot), reason } }));
      toast('success', 'Batch changed');
      onClose();
    } catch (e) {
      toast('error', errText(e));
      if (e instanceof ApiError && e.code === 'BATCH_FULL') reload(); // the student stays in the current batch; show the free seats again
    } finally {
      setBusy(false);
    }
  };
  return (
    <Drawer open={open} onClose={onClose} title={s.batch_removed_at ? 'Put into a batch' : 'Change batch'} sub={`${s.batch_removed_at ? 'Last' : 'Currently'} ${s.time_slot.name} · ${s.time_slot.timing}`}
      foot={<><button className="btn btn-secondary" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={busy || !selected || !!error} onClick={save}>{busy && <span className="spinner" />}Move student</button></>}>
      <div className="stack">
        <Field label="New batch" required htmlFor="cs-slot" hint={error ?
          <button type="button" className="btn btn-ghost btn-sm" onClick={reload}>Could not load batches. Retry</button>
          : loading ? 'Loading batches…' : eligible?.length === 0 ? 'There are no other compatible batches.' : undefined}>
          <select id="cs-slot" className="select" value={selected ? slot : ''} disabled={!eligible?.length || !!error} onChange={(e) => setSlot(e.target.value)}>
            <option value="">Select…</option>
            <BatchOptions slots={eligible} />
          </select>
        </Field>
        <Field label="Reason" htmlFor="cs-r"><textarea id="cs-r" className="textarea" value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </div>
    </Drawer>
  );
}

export function PaymentsTable({ rows, showStudent }: { rows: Payment[]; showStudent?: boolean }) {
  return (
    <div className="table-wrap">
      <table className="table">
        <thead>
          <tr>
            <th>Receipt</th>
            {showStudent && <th>Student</th>}
            <th>Date & time</th>
            <th>Mode</th>
            <th>Collected by</th>
            <th className="ta-r">Amount</th>
            <th>Status</th>
            <th className="ta-r" />
          </tr>
        </thead>
        <tbody>
          {rows.map((x) => (
            <tr key={x.id} style={x.status === 'Reversed' ? { opacity: 0.65 } : undefined}>
              <td className="id">{x.receipt_no}</td>
              {showStudent && (
                <td>
                  <Link to={`/students/${x.student.code}`} style={{ color: 'inherit', fontWeight: 600 }}>{x.student.name}</Link>
                  <div className="muted" style={{ fontSize: 12 }}>{x.student.code}</div>
                </td>
              )}
              <td>{dateTime(toDate(x.received_at))}</td>
              <td>
                <span className="tag">{x.mode_label}</span>
                {x.reference && <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>{x.reference}</div>}
              </td>
              <td>{x.collected_by?.name ?? '—'}</td>
              <td className="ta-r num" style={{ fontWeight: 700, textDecoration: x.status === 'Reversed' ? 'line-through' : undefined }}>{money(x.amount)}</td>
              <td>
                {x.status === 'Valid' ? <Badge tone="success" dot>Valid</Badge> : <Badge tone="danger" dot>{x.replaced_by ? 'Corrected' : 'Reversed'}</Badge>}
                {(x.replaced_by || x.replaces) && <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>{x.replaced_by ? `Replaced by ${x.replaced_by}` : `Replaces ${x.replaces}`}</div>}
              </td>
              <td className="ta-r">
                {x.receipt_no && (
                  <Link className="icon-btn sm" to={`/fees/receipts/${x.receipt_no}`} aria-label="View receipt" data-tip="Receipt">
                    <Printer />
                  </Link>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
