/* Module 02: what can be done with one enquiry (record a follow-up, WhatsApp, delete, reopen), used by the list and the
   enquiry page. Buttons are hidden by permission for convenience; the API checks every action again. */
import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { CheckCircle2, Download, Eye, Image as ImageIcon, MessageCircle, Pencil, Phone, PhoneCall, RotateCcw, Share2, Trash2, UserPlus, X } from 'lucide-react';
import { errText, useApp } from '../app/AppContext';
import { Confirm, Field, Menu, Modal, Segmented } from './ui';
import { api, apiBlob, useQuery, write } from '../api/client';
import type { Enquiry, EnquiryStatus, MessageTemplate, TemplateList } from '../api/types';
import { date, iso } from '../lib/format';
import { CONTACT_MODES, LOST_REASONS, OPEN_STATUSES, OTHER, OUTCOMES, followUpErrors, joinOption } from '../lib/enquiry';
import { saveFile } from '../lib/pdf';
import { waLink } from '../lib/whatsapp';

export const isOpen = (e: Enquiry) => e.status !== 'Converted' && e.status !== 'Not Interested' && !e.student_code;
const fullName = (e: Enquiry) => `${e.title ? `${e.title} ` : ''}${e.student_name}`;
const telLink = (n: string) => `tel:+91${n}`;
const localNow = () => {
  const d = new Date();
  return `${iso(d)}T${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
};
const plusDays = (n: number) => {
  const d = new Date();
  d.setDate(d.getDate() + n);
  return iso(d);
};

/* ------------------------------------------------------------------ record follow-up */

interface StaffName { id: number; name: string; role: string }

export function FollowUpDialog({ enquiry: e, close, startStatus }: { enquiry: Enquiry; close: () => void; startStatus?: EnquiryStatus }) {
  const { user, toast } = useApp();
  const { data: staff } = useQuery<StaffName[]>('/directory/staff');
  const [f, setF] = useState(() => ({
    contacted: localNow(), mode: 'Call' as (typeof CONTACT_MODES)[number], outcome: startStatus === 'Not Interested' ? 'Not interested' : '',
    status: startStatus ?? (e.status === 'New' ? 'Follow-Up' : e.status), note: '', next: '', staff: String(user.id), reason: '', reasonOther: '',
  }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF((x) => ({ ...x, [k]: v }));
  const lost = f.status === 'Not Interested';
  const setStatus = (status: EnquiryStatus) => setF((x) => ({ ...x, status, outcome: status === 'Not Interested' ? 'Not interested' : x.outcome === 'Not interested' ? '' : x.outcome }));
  const setOutcome = (outcome: string) => setF((x) => ({
    ...x, outcome, status: outcome === 'Not interested' ? 'Not Interested' : x.status === 'Not Interested' ? 'Follow-Up' : x.status,
  }));

  const save = async () => {
    if (busy) return;
    const err = followUpErrors(f, iso(new Date()), localNow());
    setErrors(err);
    if (Object.keys(err).length) return;
    setBusy(true);
    try {
      await write(api<Enquiry>(`/enquiries/${e.code}/followups`, {
        method: 'POST',
        body: {
          status: f.status, contacted_at: new Date(f.contacted).toISOString(), contact_mode: f.mode, outcome: f.outcome || null, note: f.note.trim() || null,
          lost_reason: lost ? joinOption(f.reason, f.reasonOther) : null, next_follow_up_date: lost ? null : f.next || null, handling_staff_id: Number(f.staff),
        },
      }));
      toast('success', lost ? 'Enquiry closed' : 'Follow-up saved', lost ? `${e.code} is marked Not Interested` : f.next ? `Next follow-up ${date(f.next)}` : e.code);
      close();
    } catch (x) {
      setErrors((x as { fields?: Record<string, string> }).fields ?? {});
      toast('error', 'Follow-up not saved', errText(x));
      setBusy(false);
    }
  };

  return (
    <Modal open onClose={busy ? () => {} : close} size="lg">
      <div className="modal__head">
        <div className="modal__icon primary"><PhoneCall /></div>
        <div><h2>Record follow-up</h2><p>{fullName(e)} · {e.code}{e.next_follow_up_date && ` · was due ${date(e.next_follow_up_date)}`}</p></div>
      </div>
      <div className="modal__body">
        <div className="form-grid">
          <Field label="Date and time of contact" required htmlFor="fu-at" error={errors.contacted_at}>
            <input id="fu-at" className="input" type="datetime-local" min={`${e.enquiry_date}T00:00`} max={localNow()} value={f.contacted} onChange={(x) => set('contacted', x.target.value)} />
          </Field>
          <Field label="Contacted by"><Segmented block value={f.mode} onChange={(v) => set('mode', v)} options={CONTACT_MODES.map((m) => ({ value: m, label: m }))} /></Field>
          <Field label="Outcome" htmlFor="fu-outcome">
            <select id="fu-outcome" className="select" value={f.outcome} onChange={(x) => setOutcome(x.target.value)}>
              <option value="">Select</option>{OUTCOMES.map((o) => <option key={o}>{o}</option>)}
            </select>
          </Field>
          <Field label="Status" required htmlFor="fu-status">
            <select id="fu-status" className="select" value={f.status} onChange={(x) => setStatus(x.target.value as EnquiryStatus)}>
              {[...OPEN_STATUSES, 'Not Interested'].map((s) => <option key={s}>{s}</option>)}
            </select>
          </Field>
          {lost && (
            <Field label="Reason for not taking admission" required htmlFor="fu-reason" error={errors.lost_reason} className="span-2">
              <div className="stack" style={{ gap: 8 }}>
                <select id="fu-reason" className="select" value={f.reason} onChange={(x) => set('reason', x.target.value)}>
                  <option value="">Select</option>{LOST_REASONS.map((r) => <option key={r}>{r}</option>)}
                </select>
                {f.reason === OTHER && <input className="input" aria-label="Other reason" maxLength={200} placeholder="Type the reason" value={f.reasonOther} onChange={(x) => set('reasonOther', x.target.value)} />}
              </div>
            </Field>
          )}
          <Field label="Remarks" htmlFor="fu-note" error={errors.note} className="span-2">
            <textarea id="fu-note" className="textarea" maxLength={2000} placeholder="What was discussed" value={f.note} onChange={(x) => set('note', x.target.value)} />
          </Field>
          {!lost && (
            <Field label="Next follow-up date" htmlFor="fu-next" error={errors.next_follow_up_date} hint={f.next ? undefined : 'Without a date there will be no reminder.'}>
              <div className="stack" style={{ gap: 8 }}>
                <input id="fu-next" className="input" type="date" min={iso(new Date())} value={f.next} onChange={(x) => set('next', x.target.value)} />
                <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
                  {([['Tomorrow', 1], ['In 3 days', 3], ['In 7 days', 7]] as const).map(([label, n]) => (
                    <button key={n} type="button" className={`chip ${f.next === plusDays(n) ? 'is-active' : ''}`} onClick={() => set('next', plusDays(n))}>{label}</button>
                  ))}
                </div>
              </div>
            </Field>
          )}
          <Field label="Responsible Admin / Staff" htmlFor="fu-staff" error={errors.handling_staff_id}>
            <select id="fu-staff" className="select" value={f.staff} onChange={(x) => set('staff', x.target.value)}>
              {(staff ?? [{ id: user.id, name: user.name, role: '' }]).map((s) => <option key={s.id} value={s.id}>{s.name}{s.role && ` (${s.role})`}</option>)}
            </select>
          </Field>
        </div>
      </div>
      <div className="modal__foot">
        <button className="btn btn-secondary" onClick={close} disabled={busy}>Cancel</button>
        <button className="btn btn-primary" onClick={save} disabled={busy}>{busy && <span className="spinner" />}{lost ? 'Close enquiry' : 'Save follow-up'}</button>
      </div>
    </Modal>
  );
}

/* ------------------------------------------------------------------ WhatsApp */

/** The picture of a template as a local file (it needs the sign-in, so a plain image address can't show it). */
export function useTemplatePicture(t: MessageTemplate | undefined) {
  const [pic, setPic] = useState<{ key: string; file: File; url: string }>();
  const key = t?.image ? `${t.id}/${t.image.version}` : '';
  useEffect(() => {
    if (!t?.image) return;
    let live = true;
    let url = '';
    apiBlob(`/message-templates/${t.id}/image`).then((blob) => {
      if (!live) return;
      url = URL.createObjectURL(blob);
      setPic({ key, url, file: new File([blob], `${t.name.replace(/[^\p{L}\p{M}\p{N} _-]/gu, '') || 'picture'}.${blob.type === 'image/png' ? 'png' : 'jpg'}`, { type: blob.type }) });
    }).catch(() => {});
    return () => {
      live = false;
      if (url) URL.revokeObjectURL(url);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return pic?.key === key ? pic : undefined;
}

export function EnquiryWhatsApp({ enquiry: e, close }: { enquiry: Enquiry; close: () => void }) {
  const { toast, can } = useApp();
  const { data: list, error } = useQuery<TemplateList>('/message-templates', { category: 'enquiry_follow_up' }); // Module 08: enquiry templates only
  const [to, setTo] = useState<'student' | 'parent'>('student');
  const [tid, setTid] = useState('');
  const [lang, setLang] = useState<'en' | 'mr'>('en');
  const t = useMemo(() => list?.items.find((x) => String(x.id) === tid), [list, tid]);
  const use = t ? (lang === 'mr' ? (t.body_mr ? 'mr' : 'en') : t.body_en ? 'en' : 'mr') : lang;
  const { data: made, error: renderError } = useQuery<{ text: string; missing: string[] }>(t ? `/message-templates/${t.id}/render` : null, { enquiry: e.code, language: use });
  const [text, setText] = useState('');
  // only a different text replaces what was typed (the same answer comes again after every save)
  useEffect(() => { if (made) setText(made.text); }, [made?.text]); // eslint-disable-line react-hooks/exhaustive-deps
  const pic = useTemplatePicture(t);
  const number = (to === 'student' ? e.mobile : e.parent_mobile) ?? '';
  const canShare = !!pic && typeof navigator.share === 'function' && !!navigator.canShare?.({ files: [pic.file] });
  // The message goes out of IMS here: from now on only the person at the phone knows whether it was sent.
  const log = (channel: 'whatsapp' | 'device_share') =>
    write(api(`/enquiries/${e.code}/messages`, { method: 'POST', body: { recipient: to, template_id: t?.id ?? null, language: t ? use : null, channel } })).catch(() => {});
  const share = async () => {
    if (!pic) return;
    try {
      await navigator.share({ files: [pic.file], text });
      void log('device_share');
    } catch (x) {
      if ((x as Error).name !== 'AbortError') toast('error', 'This device could not share the picture', 'Download it and attach it in WhatsApp.');
    }
  };

  return (
    <Modal open onClose={close} size="lg">
      <div className="modal__head">
        <div className="modal__icon success"><MessageCircle /></div>
        <div><h2>WhatsApp message</h2><p>{fullName(e)} · {e.code}</p></div>
        <button className="icon-btn" style={{ marginLeft: 'auto' }} onClick={close} aria-label="Close"><X /></button>
      </div>
      <div className="modal__body">
        <div className="form-grid">
          <Field label="Send to">
            <Segmented block value={to} onChange={setTo} options={[{ value: 'student', label: `Student ${e.mobile}` }, ...(e.parent_mobile ? [{ value: 'parent' as const, label: `Parent ${e.parent_mobile}` }] : [])]} />
          </Field>
          <Field label="Template" htmlFor="wa-template" error={error ? errText(error) : undefined}
            hint={list && !list.items.length ? (can('templates.manage') ? <>No active template yet. <Link to="/enquiries/templates">Add one</Link></> : 'No active template yet. Type your own message or ask the Admin to add one.') : undefined}>
            <select id="wa-template" className="select" value={tid} onChange={(x) => { setTid(x.target.value); if (!x.target.value) setText(''); }}>
              <option value="">Own message</option>{list?.items.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
            </select>
          </Field>
          {t && t.body_en && t.body_mr && <Field label="Language"><Segmented block value={use} onChange={setLang} options={[{ value: 'en', label: 'English' }, { value: 'mr', label: 'मराठी' }]} /></Field>}
          <Field label="Message" htmlFor="wa-text" className="span-2" error={renderError ? errText(renderError) : undefined} hint="You can change the text before you open WhatsApp.">
            <textarea id="wa-text" className="textarea" rows={7} maxLength={2000} value={text} onChange={(x) => setText(x.target.value)} />
          </Field>
        </div>
        {t && !!made?.missing.length && <div className="callout warning" style={{ marginTop: 12 }}><span>Not filled in for this enquiry: {made.missing.join(', ')}. Check the text.</span></div>}
        {t?.image && (
          <div className="wa-picture">
            {pic ? <img src={pic.url} alt={`Picture of ${t.name}`} /> : <span className="skeleton" style={{ width: 120, height: 120 }} />}
            <div>
              <strong><ImageIcon size={15} /> Picture</strong>
              <p className="muted">A WhatsApp link can carry text only, so add the picture yourself: {canShare ? 'share it from this device, or ' : ''}download it and attach it in the chat.</p>
              <div className="row" style={{ flexWrap: 'wrap' }}>
                {canShare && <button className="btn btn-secondary btn-sm" onClick={share}><Share2 /> Share picture and text</button>}
                <button className="btn btn-secondary btn-sm" disabled={!pic} onClick={() => pic && saveFile(pic.file)}><Download /> Download picture</button>
              </div>
            </div>
          </div>
        )}
        <p className="muted" style={{ fontSize: 12.5, margin: '12px 0 0' }}>IMS only opens WhatsApp. You press Send there, so the history shows “WhatsApp opened”, not “sent”.</p>
      </div>
      <div className="modal__foot">
        <button className="btn btn-secondary" onClick={close}>Close</button>
        {text.trim() && number
          ? <a className="btn btn-whatsapp" href={waLink(number, text.trim())} target="_blank" rel="noreferrer" onClick={() => void log('whatsapp')}><MessageCircle /> Open WhatsApp</a>
          : <button className="btn btn-whatsapp" disabled><MessageCircle /> Open WhatsApp</button>}
      </div>
    </Modal>
  );
}

/* ------------------------------------------------------------------ delete / reopen */

export function DeleteEnquiry({ enquiry: e, close, done }: { enquiry: Enquiry; close: () => void; done?: () => void }) {
  const { toast } = useApp();
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const remove = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await api(`/enquiries/${e.code}`, { method: 'DELETE', body: { reason: reason.trim() } });
      toast('success', 'Enquiry deleted', e.code);
      done?.(); // leave the enquiry's own page before its queries refetch
      close();
      await write(Promise.resolve());
    } catch (x) {
      toast('error', 'Could not delete', errText(x));
      setBusy(false);
    }
  };
  return (
    <Confirm open onClose={close} onConfirm={remove} busy={busy} disabled={reason.trim().length < 5} tone="danger" icon={<Trash2 />}
      title={`Delete enquiry ${e.code}?`} confirmLabel="Delete enquiry" body="It disappears from lists, counts and exports. The record, its history and the audit log are kept.">
      <Field label="Reason" required htmlFor="del-reason" hint="At least 5 characters. Saved in the audit log.">
        <textarea id="del-reason" className="textarea" maxLength={1000} value={reason} onChange={(x) => setReason(x.target.value)} autoFocus />
      </Field>
    </Confirm>
  );
}

export function ReopenEnquiry({ enquiry: e, close }: { enquiry: Enquiry; close: () => void }) {
  const { toast } = useApp();
  const [reason, setReason] = useState('');
  const [next, setNext] = useState('');
  const [busy, setBusy] = useState(false);
  const save = async () => {
    if (busy) return;
    setBusy(true);
    try {
      await write(api(`/enquiries/${e.code}/reopen`, { method: 'POST', body: { reason: reason.trim(), next_follow_up_date: next || null } }));
      toast('success', 'Enquiry reopened', e.code);
      close();
    } catch (x) {
      toast('error', 'Could not reopen', errText(x));
      setBusy(false);
    }
  };
  return (
    <Confirm open onClose={close} onConfirm={save} busy={busy} disabled={reason.trim().length < 5} icon={<RotateCcw />} title={`Reopen enquiry ${e.code}?`} confirmLabel="Reopen enquiry"
      body={`Closed as Not Interested: ${e.lost_reason}. It becomes active again with the status Follow-Up.`}>
      <div className="stack">
        <Field label="Why is it reopened" required htmlFor="ro-reason" hint="At least 5 characters. Shown in the history.">
          <textarea id="ro-reason" className="textarea" maxLength={1000} value={reason} onChange={(x) => setReason(x.target.value)} autoFocus />
        </Field>
        <Field label="Next follow-up date" htmlFor="ro-next"><input id="ro-next" className="input" type="date" min={iso(new Date())} value={next} onChange={(x) => setNext(x.target.value)} /></Field>
      </div>
    </Confirm>
  );
}

/* ------------------------------------------------------------------ actions of one enquiry */

type Dialog = 'follow' | 'lost' | 'whatsapp' | 'delete' | 'reopen';

/** Status of an open enquiry as a dropdown: one choice saves it; Not Interested asks for the reason first. */
export function QuickStatus({ enquiry: e, onLost }: { enquiry: Enquiry; onLost: () => void }) {
  const { can, toast } = useApp();
  const [busy, setBusy] = useState(false);
  if (!isOpen(e) || !can('students.create')) return <>{e.status}{e.lost_reason && <div className="muted" style={{ fontSize: 12 }}>{e.lost_reason}</div>}</>;
  const change = async (status: string) => {
    if (status === 'Not Interested') return onLost();
    setBusy(true);
    try {
      // the responsible person stays the same: only the status changes
      await write(api(`/enquiries/${e.code}/followups`, { method: 'POST', body: { status, ...(e.handling_staff ? { handling_staff_id: e.handling_staff.id } : {}) } }));
      toast('success', 'Status updated', `${e.code}: ${status}`);
    } catch (x) {
      toast('error', 'Status not changed', errText(x));
    } finally {
      setBusy(false);
    }
  };
  return (
    <select className="select enq-status" aria-label={`Status of ${e.code}`} value={e.status} disabled={busy} onChange={(x) => void change(x.target.value)}>
      {[...OPEN_STATUSES, 'Not Interested'].map((s) => <option key={s}>{s}</option>)}
    </select>
  );
}

export function useEnquiryDialogs(e: Enquiry | undefined, onDeleted?: () => void) {
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const close = () => setDialog(null);
  const node = !e || !dialog ? null
    : dialog === 'follow' ? <FollowUpDialog enquiry={e} close={close} />
    : dialog === 'lost' ? <FollowUpDialog enquiry={e} close={close} startStatus="Not Interested" />
    : dialog === 'whatsapp' ? <EnquiryWhatsApp enquiry={e} close={close} />
    : dialog === 'reopen' ? <ReopenEnquiry enquiry={e} close={close} />
    : <DeleteEnquiry enquiry={e} close={close} done={onDeleted} />;
  return { show: setDialog, node };
}

export function RowActions({ enquiry: e, show }: { enquiry: Enquiry; show: (d: Dialog) => void }) {
  const { can, role } = useApp();
  const nav = useNavigate();
  const open = isOpen(e);
  return (
    <div className="enquiry-actions">
      {open && can('students.create') && <button className="btn btn-secondary btn-sm" onClick={() => show('follow')} aria-label={`Record follow-up for ${e.code}`}><PhoneCall /> Follow-up</button>}
      <a className="icon-btn sm" href={telLink(e.mobile)} aria-label={`Call ${e.student_name}`} title={`Call ${e.mobile}`}><Phone /></a>
      <button className="icon-btn sm" style={{ color: '#1fa855' }} onClick={() => show('whatsapp')} aria-label={`WhatsApp ${e.student_name}`} title="WhatsApp message"><MessageCircle /></button>
      <Menu>
        <button className="menu__item" onClick={() => nav(`/enquiries/${e.code}`)}><Eye /> View</button>
        {e.parent_mobile && <a className="menu__item" href={telLink(e.parent_mobile)}><Phone /> Call parent {e.parent_mobile}</a>}
        {(open || e.status === 'Not Interested') && can('enquiries.edit') && <button className="menu__item" onClick={() => nav(`/enquiries/${e.code}/edit`)}><Pencil /> Edit</button>}
        {open && can('students.create') && <button className="menu__item" onClick={() => nav(`/students/new?enquiry=${e.code}`)}><UserPlus /> Convert to admission</button>}
        {e.student_code && <button className="menu__item" onClick={() => nav(`/students/${e.student_code}`)}><CheckCircle2 /> Open student {e.student_code}</button>}
        {e.status === 'Not Interested' && role === 'Admin' && <button className="menu__item" onClick={() => show('reopen')}><RotateCcw /> Reopen</button>}
        {!e.student_code && e.status !== 'Converted' && can('enquiries.delete') && <button className="menu__item danger" onClick={() => show('delete')}><Trash2 /> Delete</button>}
      </Menu>
    </div>
  );
}
