import { useEffect, useRef, useState } from 'react';
import { Image as ImageIcon, MessageCircle, Pencil, Plus, Trash2, Upload, X } from 'lucide-react';
import { errText, useApp } from '../../app/AppContext';
import { useTemplatePicture } from '../../components/EnquiryActions';
import { Badge, Empty, Field, LoadError, Modal, PageHeader, Panel, SkeletonRows, Switch, useDebounced } from '../../components/ui';
import { api, useQuery, write } from '../../api/client';
import type { MessageTemplate, TemplateList } from '../../api/types';
import { ago } from '../../lib/format';

/** Admin only: the WhatsApp texts staff can choose for an enquiry. */
export default function MessageTemplates() {
  const { toast } = useApp();
  const { data, error, loading, reload } = useQuery<TemplateList>('/message-templates', { include_inactive: true });
  const [edit, setEdit] = useState<MessageTemplate | 'new' | null>(null);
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
      <PageHeader title="WhatsApp templates" sub="Messages staff can open in WhatsApp for an enquiry. IMS never sends them by itself." crumbs={[['Enquiries', '/enquiries'], ['WhatsApp templates']]}
        actions={<button className="btn btn-primary" onClick={() => setEdit('new')}><Plus /> New template</button>} />
      {error ? <LoadError error={error} retry={reload} /> : loading || !data ? <SkeletonRows rows={4} cols={3} /> : !data.items.length ? (
        <section className="panel"><Empty icon={<MessageCircle />} title="No templates yet" body="Write the first message in English or Marathi." action={<button className="btn btn-secondary" onClick={() => setEdit('new')}><Plus /> New template</button>} /></section>
      ) : (
        <div className="tpl-grid">
          {data.items.map((t) => (
            <Panel key={t.id} title={t.name} sub={`Changed ${ago(t.updated_at)}${t.updated_by ? ` by ${t.updated_by.name}` : ''}`}
              actions={<><Switch on={t.is_active} onChange={() => void toggle(t)} label={`${t.name} active`} /><button className="btn btn-ghost btn-sm" onClick={() => setEdit(t)}><Pencil /> Edit</button></>}>
              <div className="row" style={{ marginBottom: 10, flexWrap: 'wrap' }}>
                <Badge tone={t.is_active ? 'success' : 'neutral'} dot>{t.is_active ? 'Active' : 'Inactive'}</Badge>
                {t.body_en && <Badge tone="info">English</Badge>}{t.body_mr && <Badge tone="info">मराठी</Badge>}{t.image && <Badge tone="accent" icon={<ImageIcon />}>Picture</Badge>}
              </div>
              <p className="tpl-text">{t.body_en ?? t.body_mr}</p>
            </Panel>
          ))}
        </div>
      )}
      {edit && data && <TemplateForm template={edit === 'new' ? undefined : edit} placeholders={data.placeholders} max={data.body_max} close={() => setEdit(null)} />}
    </>
  );
}

const MAX_SIDE = 1600;
/** Redraws the picture: smaller, upright, and without the hidden data of the camera (place, device). */
async function preparePicture(file: File): Promise<File> {
  if (!/^image\/(png|jpeg|webp)$/.test(file.type)) throw new Error('Choose a JPG or PNG picture.');
  const img = await createImageBitmap(file).catch(() => { throw new Error('This picture can’t be read.'); });
  const scale = Math.min(1, MAX_SIDE / Math.max(img.width, img.height));
  const c = Object.assign(document.createElement('canvas'), { width: Math.round(img.width * scale), height: Math.round(img.height * scale) });
  const g = c.getContext('2d')!;
  g.fillStyle = '#fff';
  g.fillRect(0, 0, c.width, c.height);
  g.drawImage(img, 0, 0, c.width, c.height);
  const blob = await new Promise<Blob | null>((r) => c.toBlob(r, 'image/jpeg', 0.88));
  if (!blob) throw new Error('This picture can’t be read.');
  return new File([blob], `${file.name.replace(/\.[^.]+$/, '') || 'picture'}.jpg`, { type: 'image/jpeg' });
}

function TemplateForm({ template, placeholders, max, close }: { template?: MessageTemplate; placeholders: string[]; max: number; close: () => void }) {
  const { toast } = useApp();
  const [f, setF] = useState({ name: template?.name ?? '', body_en: template?.body_en ?? '', body_mr: template?.body_mr ?? '', is_active: template?.is_active ?? true });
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
      const body = { name: f.name.trim(), body_en: f.body_en.trim() || null, body_mr: f.body_mr.trim() || null, is_active: f.is_active };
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
        <div><h2>{template ? 'Edit template' : 'New template'}</h2><p>Click a field name to insert it. It is filled in for each enquiry.</p></div>
        <button className="icon-btn" style={{ marginLeft: 'auto' }} onClick={close} disabled={busy} aria-label="Close"><X /></button>
      </div>
      <div className="modal__body">
        <div className="stack">
          <Field label="Template name" required htmlFor="tpl-name" error={errors.name}><input id="tpl-name" className="input" maxLength={120} value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
          <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>{placeholders.map((p) => <button type="button" key={p} className="chip" onClick={() => insert(p)}>{`{${p}}`}</button>)}</div>
          <div className="form-grid">
            {(['body_en', 'body_mr'] as const).map((k) => (
              <div key={k} className="stack" style={{ gap: 8 }}>
                <Field label={k === 'body_en' ? 'English message' : 'Marathi message (मराठी)'} htmlFor={`tpl-${k}`} error={errors[k]} hint={`${f[k].length} / ${max}`}>
                  <textarea ref={area[k]} id={`tpl-${k}`} lang={k === 'body_en' ? 'en' : 'mr'} className="textarea" rows={8} maxLength={max} value={f[k]} onFocus={() => setLang(k)} onChange={(e) => setF({ ...f, [k]: e.target.value })} />
                </Field>
                <Preview body={f[k]} />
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
function Preview({ body }: { body: string }) {
  const text = useDebounced(body.trim(), 400);
  const [out, setOut] = useState<{ text?: string; error?: string }>({});
  useEffect(() => {
    if (!text) return setOut({});
    let live = true;
    api<{ text: string }>('/message-templates/preview', { method: 'POST', body: { body: text } })
      .then((r) => live && setOut({ text: r.text }))
      .catch((e) => live && setOut({ error: (e as { fields?: Record<string, string> }).fields?.body ?? errText(e) }));
    return () => { live = false; };
  }, [text]);
  if (!out.text && !out.error) return null;
  return out.error ? <p className="field__error" role="alert">{out.error}</p> : <div className="wa-bubble" aria-label="Preview with sample data">{out.text}</div>;
}
