import { useEffect, useRef, useState } from 'react';
import { Image as ImageIcon, MessageCircle, Pencil, Plus, Settings2, Trash2, Upload, X } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { useTemplatePicture } from '../../components/EnquiryActions';
import { Badge, Empty, Field, LoadError, Modal, PageHeader, Panel, SkeletonRows, Switch, useDebounced } from '../../components/ui';
import { api, useQuery, write } from '../../api/client';
import type { CommunicationSettings, MessageTemplate, TemplateCategory, TemplateList } from '../../api/types';
import { ago } from '../../lib/format';
import { preparePicture } from '../../lib/picture';

/** Admin only: the WhatsApp texts staff can choose (enquiries, fee reminders, admissions, receipts, batches, service bills). */
export default function MessageTemplates() {
  const { toast } = useApp();
  const [category, setCategory] = useState<TemplateCategory | ''>('');
  const { data, error, loading, reload } = useQuery<TemplateList>('/message-templates', { include_inactive: true, category: category || undefined });
  const [edit, setEdit] = useState<MessageTemplate | 'new' | null>(null);
  const [settings, setSettings] = useState(false);
  const [categories, setCategories] = useState<TemplateList['categories']>([]);
  useEffect(() => { if (data?.categories.length) setCategories(data.categories); }, [data]);
  const label = (c: TemplateCategory) => categories.find((x) => x.value === c)?.label ?? c;
  const toggle = async (t: MessageTemplate) => {
    try {
      await write(api(`/message-templates/${t.id}`, { method: 'PATCH', body: { is_active: !t.is_active } }));
      toast('success', t.is_active ? 'Template switched off' : 'Template switched on', t.name);
    } catch (e) {
      toast('error', errText(e));
    }
  };
  return (
    <>
      <PageHeader title="WhatsApp templates" sub="Messages staff can open in WhatsApp. IMS never sends them by itself and never records them as sent." crumbs={[['Enquiries', '/enquiries'], ['WhatsApp templates']]}
        actions={<><button className="btn btn-secondary" onClick={() => setSettings(true)}><Settings2 /> Footer &amp; contact</button><button className="btn btn-primary" onClick={() => setEdit('new')}><Plus /> New template</button></>} />
      {categories.length > 0 && (
        <div className="row" style={{ marginBottom: 12, flexWrap: 'wrap', gap: 6 }} role="group" aria-label="Category">
          <button type="button" className={`chip${category === '' ? ' is-active' : ''}`} aria-pressed={category === ''} onClick={() => setCategory('')}>All</button>
          {categories.map((c) => <button type="button" key={c.value} className={`chip${category === c.value ? ' is-active' : ''}`} aria-pressed={category === c.value} onClick={() => setCategory(c.value)}>{c.label}</button>)}
        </div>
      )}
      {error ? <LoadError error={error} retry={reload} /> : loading || !data ? <SkeletonRows rows={4} cols={3} /> : !data.items.length ? (
        <section className="panel"><Empty icon={<MessageCircle />} title="No templates yet" body="Write the first message in English or Marathi." action={<button className="btn btn-secondary" onClick={() => setEdit('new')}><Plus /> New template</button>} /></section>
      ) : (
        <div className="tpl-grid">
          {data.items.map((t) => (
            <Panel key={t.id} title={t.name} sub={`Changed ${ago(t.updated_at)}${t.updated_by ? ` by ${t.updated_by.name}` : ''}`}
              actions={<><Switch on={t.is_active} onChange={() => void toggle(t)} label={`${t.name} active`} /><button className="btn btn-ghost btn-sm" onClick={() => setEdit(t)}><Pencil /> Edit</button></>}>
              <div className="row" style={{ marginBottom: 10, flexWrap: 'wrap' }}>
                <Badge tone={t.is_active ? 'success' : 'neutral'} dot>{t.is_active ? 'Active' : 'Inactive'}</Badge>
                <Badge tone="accent">{label(t.category)}</Badge>
                {t.body_en && <Badge tone="info">English</Badge>}{t.body_mr && <Badge tone="info">मराठी</Badge>}{t.image && <Badge tone="accent" icon={<ImageIcon />}>Picture</Badge>}
              </div>
              <p className="tpl-text">{t.body_en ?? t.body_mr}</p>
            </Panel>
          ))}
        </div>
      )}
      {edit && data && <TemplateForm template={edit === 'new' ? undefined : edit} categories={categories} start={category || 'enquiry_follow_up'} max={data.body_max} close={() => setEdit(null)} />}
      {settings && <SettingsForm close={() => setSettings(false)} />}
    </>
  );
}

function TemplateForm({ template, categories, start, max, close }: { template?: MessageTemplate; categories: TemplateList['categories']; start: TemplateCategory; max: number; close: () => void }) {
  const { toast } = useApp();
  const [f, setF] = useState({ name: template?.name ?? '', category: template?.category ?? start, body_en: template?.body_en ?? '', body_mr: template?.body_mr ?? '', is_active: template?.is_active ?? true });
  const placeholders = categories.find((c) => c.value === f.category)?.placeholders ?? [];
  const [lang, setLang] = useState<'body_en' | 'body_mr'>(template && !template.body_en ? 'body_mr' : 'body_en');
  const [picture, setPicture] = useState<{ file: File; url: string }>();
  const [drop, setDrop] = useState(false);
  const [savedId, setSavedId] = useState(template?.id); // a failed picture upload must not create the template twice
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const area = { body_en: useRef<HTMLTextAreaElement>(null), body_mr: useRef<HTMLTextAreaElement>(null) };
  const stored = useTemplatePicture(drop ? undefined : template);
  useEffect(() => () => { if (picture) URL.revokeObjectURL(picture.url); }, [picture]);

  const insert = (p: string) => {
    const el = area[lang].current;
    const text = f[lang];
    const a = el?.selectionStart ?? text.length, b = el?.selectionEnd ?? text.length;
    setF({ ...f, [lang]: `${text.slice(0, a)}{${p}}${text.slice(b)}` });
    requestAnimationFrame(() => { el?.focus(); el?.setSelectionRange(a + p.length + 2, a + p.length + 2); });
  };
  const choose = async (file: File | undefined) => {
    if (!file) return;
    try {
      const ready = await preparePicture(file);
      setPicture({ file: ready, url: URL.createObjectURL(ready) });
      setError('');
    } catch (e) {
      setError(errText(e));
    }
  };
  const save = async () => {
    if (busy) return;
    const err: Record<string, string> = {};
    if (!f.name.trim()) err.name = 'Enter a name';
    if (!f.body_en.trim() && !f.body_mr.trim()) err[lang] = 'Write the message in English or Marathi (or both)';
    setErrors(err);
    if (Object.keys(err).length) return;
    setBusy(true);
    setError('');
    try {
      const body = { name: f.name.trim(), category: f.category, body_en: f.body_en.trim() || null, body_mr: f.body_mr.trim() || null, is_active: f.is_active };
      const t = savedId ? await api<MessageTemplate>(`/message-templates/${savedId}`, { method: 'PATCH', body }) : await api<MessageTemplate>('/message-templates', { method: 'POST', body });
      setSavedId(t.id);
      if (picture) {
        const form = new FormData();
        form.append('file', picture.file);
        await api(`/message-templates/${t.id}/image`, { method: 'POST', body: form });
      } else if (drop) await api(`/message-templates/${t.id}/image`, { method: 'DELETE' });
      await write(Promise.resolve());
      toast('success', 'Template saved', t.name);
      close();
    } catch (e) {
      setErrors((e as { fields?: Record<string, string> }).fields ?? {});
      setError(errText(e));
      setBusy(false);
    }
  };
  const shown = picture?.url ?? stored?.url;

  return (
    <Modal open onClose={busy ? () => {} : close} size="lg">
      <div className="modal__head">
        <div className="modal__icon primary"><MessageCircle /></div>
        <div><h2>{template ? 'Edit template' : 'New template'}</h2><p>Click a field name to insert it. It is filled in for each record. Never write passwords, Aadhaar or document numbers in a template.</p></div>
        <button className="icon-btn" style={{ marginLeft: 'auto' }} onClick={close} disabled={busy} aria-label="Close"><X /></button>
      </div>
      <div className="modal__body">
        <div className="stack">
          <div className="form-grid">
            <Field label="Template name" required htmlFor="tpl-name" error={errors.name}><input id="tpl-name" className="input" maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
            <Field label="Used for" required htmlFor="tpl-category" error={errors.category}>
              <select id="tpl-category" className="select" value={f.category} onChange={(e) => setF({ ...f, category: e.target.value as TemplateCategory })}>
                {categories.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
              </select>
            </Field>
          </div>
          <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>{placeholders.map((p) => <button type="button" key={p} className="chip" onClick={() => insert(p)}>{`{${p}}`}</button>)}</div>
          <div className="form-grid">
            {(['body_en', 'body_mr'] as const).map((k) => (
              <div key={k} className="stack" style={{ gap: 8 }}>
                <Field label={k === 'body_en' ? 'English message' : 'Marathi message (मराठी)'} htmlFor={`tpl-${k}`} error={errors[k]} hint={`${f[k].length} / ${max}`}>
                  <textarea ref={area[k]} id={`tpl-${k}`} lang={k === 'body_en' ? 'en' : 'mr'} className="textarea" rows={8} maxLength={max} value={f[k]} onFocus={() => setLang(k)} onChange={(e) => setF({ ...f, [k]: e.target.value })} />
                </Field>
                <Preview body={f[k]} category={f.category} language={k === 'body_en' ? 'en' : 'mr'} />
              </div>
            ))}
          </div>
          <Field label="Picture (optional)" hint="JPG or PNG. Staff attach it in WhatsApp themselves: a WhatsApp link can carry text only.">
            <div className="row" style={{ flexWrap: 'wrap' }}>
              {shown && <img className="tpl-picture" src={shown} alt="Template picture" />}
              <label className="btn btn-secondary btn-sm"><Upload /> {shown ? 'Change picture' : 'Choose picture'}
                <input type="file" className="sr-only" accept="image/png,image/jpeg" onChange={(e) => { void choose(e.target.files?.[0]); e.target.value = ''; }} />
              </label>
              {shown && <button type="button" className="btn btn-ghost btn-sm" onClick={() => { setPicture(undefined); setDrop(!!template?.image); }}><Trash2 /> Remove</button>}
            </div>
          </Field>
          <label className="row"><Switch on={f.is_active} onChange={(v) => setF({ ...f, is_active: v })} label="Active" /> Active: staff can choose this template</label>
          {error && <p className="field__error" role="alert">{error}</p>}
        </div>
      </div>
      <div className="modal__foot">
        <button className="btn btn-secondary" onClick={close} disabled={busy}>Cancel</button>
        <button className="btn btn-primary" onClick={save} disabled={busy}>{busy && <span className="spinner" />}Save template</button>
      </div>
    </Modal>
  );
}

/** The server fills the text in with sample data, with the same rules as for a real enquiry. */
function Preview({ body, category, language }: { body: string; category: TemplateCategory; language: 'en' | 'mr' }) {
  const text = useDebounced(body.trim(), 400);
  const [out, setOut] = useState<{ text?: string; error?: string }>({});
  useEffect(() => {
    if (!text) return setOut({});
    let live = true;
    api<{ text: string }>('/message-templates/preview', { method: 'POST', body: { body: text, category, language } })
      .then((r) => live && setOut({ text: r.text }))
      .catch((e) => live && setOut({ error: (e as { fields?: Record<string, string> }).fields?.body ?? errText(e) }));
    return () => { live = false; };
  }, [text, category, language]);
  if (!out.text && !out.error) return null;
  return out.error ? <p className="field__error" role="alert">{out.error}</p> : <div className="wa-bubble" aria-label="Preview with sample data">{out.text}</div>;
}

/** Admin only: institute name, contact details and the default footer added to every WhatsApp template message. */
function SettingsForm({ close }: { close: () => void }) {
  const { toast } = useApp();
  const { data, error: loadError, reload } = useQuery<CommunicationSettings>('/communication/settings');
  const [f, setF] = useState<Record<'name' | 'phone' | 'email' | 'whatsapp_footer_en' | 'whatsapp_footer_mr', string> | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (data && !f) setF({ name: data.name ?? '', phone: data.phone ?? '', email: data.email ?? '', whatsapp_footer_en: data.whatsapp_footer_en ?? '', whatsapp_footer_mr: data.whatsapp_footer_mr ?? '' });
  }, [data, f]);
  const save = async () => {
    if (!f || busy) return;
    if (!f.name.trim()) return setErrors({ name: 'Enter the institute name' });
    setBusy(true);
    setError('');
    try {
      const blank = (v: string) => v.trim() || null;
      await write(api('/communication/settings', { method: 'PATCH', body: { name: f.name.trim(), phone: blank(f.phone), email: blank(f.email),
        whatsapp_footer_en: blank(f.whatsapp_footer_en), whatsapp_footer_mr: blank(f.whatsapp_footer_mr) } }));
      toast('success', 'Communication settings saved');
      close();
    } catch (e) {
      setErrors((e as { fields?: Record<string, string> }).fields ?? {});
      setError(errText(e));
      setBusy(false);
    }
  };
  const field = (k: keyof NonNullable<typeof f>) => ({ value: f?.[k] ?? '', onChange: (e: { target: { value: string } }) => f && setF({ ...f, [k]: e.target.value }) });
  return (
    <Modal open onClose={busy ? () => {} : close} size="lg">
      <div className="modal__head">
        <div className="modal__icon primary"><Settings2 /></div>
        <div><h2>Footer &amp; contact</h2><p>Shown in every WhatsApp message made from a template. The footer may use {'{Institute Name}'} and {'{Institute Mobile Number}'}.</p></div>
        <button className="icon-btn" style={{ marginLeft: 'auto' }} onClick={close} disabled={busy} aria-label="Close"><X /></button>
      </div>
      <div className="modal__body">
        {loadError ? <LoadError error={loadError} retry={reload} /> : !f || !data ? <SkeletonRows rows={3} cols={2} /> : (
          <div className="stack">
            <div className="form-grid">
              <Field label="Institute name" required htmlFor="cs-name" error={errors.name}><input id="cs-name" className="input" maxLength={180} {...field('name')} /></Field>
              <Field label="Institute mobile" htmlFor="cs-phone" error={errors.phone}><input id="cs-phone" className="input" inputMode="tel" maxLength={30} {...field('phone')} /></Field>
              <Field label="Institute email" htmlFor="cs-email" error={errors.email}><input id="cs-email" className="input" type="email" maxLength={255} {...field('email')} /></Field>
            </div>
            <div className="form-grid">
              <Field label="English footer" htmlFor="cs-fen" error={errors.whatsapp_footer_en} hint={`${f.whatsapp_footer_en.length} / ${data.footer_max}`}>
                <textarea id="cs-fen" lang="en" className="textarea" rows={3} maxLength={data.footer_max} {...field('whatsapp_footer_en')} />
              </Field>
              <Field label="Marathi footer (मराठी)" htmlFor="cs-fmr" error={errors.whatsapp_footer_mr} hint={`${f.whatsapp_footer_mr.length} / ${data.footer_max}`}>
                <textarea id="cs-fmr" lang="mr" className="textarea" rows={3} maxLength={data.footer_max} {...field('whatsapp_footer_mr')} />
              </Field>
            </div>
            {error && <p className="field__error" role="alert">{error}</p>}
          </div>
        )}
      </div>
      <div className="modal__foot">
        <button className="btn btn-secondary" onClick={close} disabled={busy}>Cancel</button>
        <button className="btn btn-primary" onClick={save} disabled={busy || !f}>{busy && <span className="spinner" />}Save</button>
      </div>
    </Modal>
  );
}
