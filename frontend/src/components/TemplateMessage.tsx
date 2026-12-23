/* Module 08: a WhatsApp message from a template for a student, a receipt or a service bill.
   The server fills the template in (placeholders, the Admin's footer) for the chosen recipient; staff may edit the text,
   then WhatsApp opens with it. IMS records only "WhatsApp opened" (last four digits of the number), never "sent". */
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { MessageCircle, X } from 'lucide-react';
import { errText, useApp } from '../app/AppContext';
import { Field, Modal, Segmented } from './ui';
import { api, useQuery, write } from '../api/client';
import type { RenderedMessage, TemplateCategory, TemplateList } from '../api/types';
import { waLink, waNumber } from '../lib/whatsapp';

type Recipient = 'student' | 'parent' | 'customer' | 'other';
export interface TemplateMessageProps {
  context: 'student' | 'receipt' | 'bill';
  code: string;
  /** the kinds of message offered here, first = default */
  categories: TemplateCategory[];
  /** who the message is for, as shown in the title */
  name: string;
  /** recorded numbers, to show and to send to without a template */
  numbers: Partial<Record<'student' | 'parent' | 'customer', string | null>>;
  /** own text per category when no template is chosen (e.g. the standard fee reminder) */
  fallback?: Partial<Record<TemplateCategory, string>>;
  close: () => void;
  onOpened?: () => void;
}

const LABEL: Record<Recipient, string> = { student: 'Student', parent: 'Parent', customer: 'Customer', other: 'Other number' };

export function TemplateMessage({ context, code, categories, name, numbers, fallback = {}, close, onOpened }: TemplateMessageProps) {
  const { toast, can } = useApp();
  const [category, setCategory] = useState<TemplateCategory>(categories[0]);
  const { data: list, error } = useQuery<TemplateList>('/message-templates', { category });
  const recipients = useMemo(() => [...(Object.keys(numbers) as Recipient[]).filter((k) => numbers[k as keyof typeof numbers]), 'other' as const], [numbers]);
  const [to, setTo] = useState<Recipient>(recipients[0]);
  const [other, setOther] = useState('');
  const [tid, setTid] = useState('');
  const [lang, setLang] = useState<'en' | 'mr'>('en');
  const [made, setMade] = useState<RenderedMessage | null>(null);
  const [renderError, setRenderError] = useState('');
  const [text, setText] = useState(fallback[categories[0]] ?? '');
  const t = useMemo(() => list?.items.find((x) => String(x.id) === tid), [list, tid]);
  const use = t ? (lang === 'mr' ? (t.body_mr ? 'mr' : 'en') : t.body_en ? 'en' : 'mr') : lang;
  const otherNumber = waNumber(other);

  // first active template of the kind is chosen for the user; "Own message" stays possible
  useEffect(() => { if (list && !tid && list.items.length) setTid(String(list.items[0].id)); }, [list]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!t) { setMade(null); setRenderError(''); return; }
    if (to === 'other' && otherNumber.problem) { setMade(null); return; }
    let live = true;
    api<RenderedMessage>('/communication/render', { method: 'POST', body: { template_id: t.id, context, code, language: use, recipient: to, number: to === 'other' ? other : null } })
      .then((r) => { if (live) { setMade(r); setText(r.text); setRenderError(''); } })
      .catch((e) => { if (live) { setMade(null); setRenderError(errText(e)); } });
    return () => { live = false; };
  }, [t?.id, use, to, to === 'other' ? otherNumber.local : '']); // eslint-disable-line react-hooks/exhaustive-deps

  const raw = to === 'other' ? (otherNumber.problem ? '' : otherNumber.local) : (numbers[to] ?? '');
  const number = t ? (made?.number ?? '') : (waNumber(raw).problem ? '' : waNumber(raw).local);
  const blocked = !text.trim() || !number || (!!t && !made);
  const opened = () => {
    write(api('/communication/opened', { method: 'POST', body: { context, code, category, template_id: t?.id ?? null, language: t ? use : null, recipient: to, number: to === 'other' ? other : null } }))
      .catch((e) => toast('error', 'WhatsApp opened, but IMS could not record it', errText(e)));
    toast('success', 'WhatsApp opened', name);
    onOpened?.();
    close();
  };

  return (
    <Modal open onClose={close} size="lg">
      <div className="modal__head">
        <div className="modal__icon success"><MessageCircle /></div>
        <div><h2>WhatsApp message</h2><p>{name} · {code}</p></div>
        <button className="icon-btn" style={{ marginLeft: 'auto' }} onClick={close} aria-label="Close"><X /></button>
      </div>
      <div className="modal__body">
        <div className="form-grid">
          {categories.length > 1 && (
            <Field label="Message for" htmlFor="tm-category">
              <select id="tm-category" className="select" value={category} onChange={(x) => { const c = x.target.value as TemplateCategory; setCategory(c); setTid(''); setText(fallback[c] ?? ''); }}>
                {categories.map((c) => <option key={c} value={c}>{list?.categories.find((k) => k.value === c)?.label ?? c}</option>)}
              </select>
            </Field>
          )}
          <Field label="Send to">
            <Segmented block value={to} onChange={setTo} options={recipients.map((r) => ({ value: r, label: r === 'other' ? LABEL.other : `${LABEL[r]} ${numbers[r as keyof typeof numbers]}` }))} />
          </Field>
          {to === 'other' && (
            <Field label="WhatsApp number" htmlFor="tm-number" error={other && otherNumber.problem ? 'Enter a valid 10-digit Indian mobile number' : undefined}>
              <input id="tm-number" className="input" inputMode="tel" maxLength={20} value={other} onChange={(x) => setOther(x.target.value)} placeholder="98765 43210" />
            </Field>
          )}
          <Field label="Template" htmlFor="tm-template" error={error ? errText(error) : undefined}
            hint={list && !list.items.length ? (can('templates.manage') ? <>No active template of this kind yet. <Link to="/enquiries/templates">Add one</Link></> : 'No active template of this kind yet. Type your own message or ask the Admin to add one.') : undefined}>
            <select id="tm-template" className="select" value={tid} onChange={(x) => { setTid(x.target.value); if (!x.target.value) setText(fallback[category] ?? ''); }}>
              <option value="">Own message</option>{list?.items.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
            </select>
          </Field>
          {t && t.body_en && t.body_mr && <Field label="Language"><Segmented block value={use} onChange={setLang} options={[{ value: 'en', label: 'English' }, { value: 'mr', label: 'मराठी' }]} /></Field>}
          <Field label="Message" htmlFor="tm-text" className="span-2" error={renderError || undefined} hint="You can change the text before you open WhatsApp.">
            <textarea id="tm-text" className="textarea" rows={8} maxLength={2000} value={text} onChange={(x) => setText(x.target.value)} />
          </Field>
        </div>
        {t && !!made?.missing.length && <div className="callout warning" style={{ marginTop: 12 }}><span>Not filled in for this record: {made.missing.join(', ')}. Check the text.</span></div>}
        <p className="muted" style={{ fontSize: 12.5, margin: '12px 0 0' }}>IMS only opens WhatsApp. You press Send there, so IMS records “WhatsApp opened”, not “sent”. Never add passwords, Aadhaar numbers or documents to a message.</p>
      </div>
      <div className="modal__foot">
        <button className="btn btn-secondary" onClick={close}>Close</button>
        {blocked
          ? <button className="btn btn-whatsapp" disabled><MessageCircle /> Open WhatsApp</button>
          : <a className="btn btn-whatsapp" href={waLink(number, text.trim())} target="_blank" rel="noreferrer" onClick={opened}><MessageCircle /> Open WhatsApp</a>}
      </div>
    </Modal>
  );
}
