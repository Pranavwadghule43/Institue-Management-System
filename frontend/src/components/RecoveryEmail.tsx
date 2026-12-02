/* 2 Dec 2026 — the Admin's recovery email: the only address that receives password reset links (Gmail SMTP).
   Changing it needs the current password; both the old and the new address are told. "Send test email" proves delivery
   (the database step that removes the old recovery keys waits for one successful test). */
import { useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, Mail, Send } from 'lucide-react';
import { api } from '../api/client';
import type { RecoveryEmail } from '../api/types';
import { errText, useApp } from '../app/AppContext';
import { Field, Modal } from './ui';

export function RecoveryEmailDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { toast, refreshMe } = useApp();
  const [info, setInfo] = useState<RecoveryEmail | null>(null);
  const [f, setF] = useState({ email: '', password: '' });
  const [errs, setErrs] = useState<{ email?: string; current_password?: string; form?: string }>({});
  const [busy, setBusy] = useState<'' | 'save' | 'test'>('');

  useEffect(() => {
    if (!open) return;
    setF({ email: '', password: '' });
    setErrs({});
    api<RecoveryEmail>('/auth/recovery-email').then((r) => { setInfo(r); setF((x) => ({ ...x, email: r.email ?? '' })); })
      .catch((e) => setErrs({ form: errText(e) }));
  }, [open]);

  const save = async () => {
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(f.email.trim())) return setErrs({ email: 'Enter a valid email address' });
    if (!f.password) return setErrs({ current_password: 'Enter your current password' });
    setBusy('save');
    setErrs({});
    try {
      const r = await api<{ email: string }>('/auth/recovery-email', { method: 'PUT', body: { email: f.email.trim(), current_password: f.password } });
      setInfo((x) => (x ? { ...x, email: r.email } : x));
      setF({ email: r.email, password: '' });
      toast('success', 'Recovery email saved', 'A confirmation was emailed to it. Use “Send test email” to check delivery.');
      await refreshMe();
    } catch (e) {
      const fields = (e as { fields?: Record<string, string> }).fields ?? {};
      setErrs(Object.keys(fields).length ? fields : { form: errText(e) });
    } finally {
      setBusy('');
    }
  };

  const test = async () => {
    setBusy('test');
    setErrs({});
    try {
      const r = await api<{ sent_to: string }>('/auth/recovery-email/test', { method: 'POST' });
      toast('success', 'Test email sent', `Check the inbox of ${r.sent_to} (and the spam folder).`);
    } catch (e) {
      setErrs({ form: errText(e) });
    } finally {
      setBusy('');
    }
  };

  const changed = (info?.email ?? '') !== f.email.trim().toLowerCase();
  return (
    <Modal open={open} onClose={busy ? () => {} : onClose}>
      <div className="modal__head">
        <div className="modal__icon primary"><Mail /></div>
        <div>
          <h2>Recovery email</h2>
          <p>If you forget your password, “Forgot password?” on the sign-in page emails a reset link to this address only. The link works once, for {info?.link_minutes ?? 15} minutes.</p>
        </div>
      </div>
      <div className="modal__body stack" style={{ gap: 12 }}>
        {errs.form && <div className="callout danger" role="alert"><AlertCircle /><span>{errs.form}</span></div>}
        {info && !info.email_configured && (
          <div className="callout warning"><AlertCircle /><span>Email sending isn’t set up on the server yet (SMTP settings). Reset links can’t be sent until it is.</span></div>
        )}
        {info?.email && !changed && <div className="callout success"><CheckCircle2 /><span>Reset links go to <strong>{info.email}</strong>.</span></div>}
        <Field label="Email address" htmlFor="re-e" error={errs.email}>
          <input id="re-e" type="email" className="input" autoComplete="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} />
        </Field>
        {changed && (
          <Field label="Your current password" htmlFor="re-p" error={errs.current_password} hint="Needed to change where reset links go.">
            <input id="re-p" type="password" className="input" autoComplete="current-password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} />
          </Field>
        )}
      </div>
      <div className="modal__foot">
        <button className="btn btn-secondary" onClick={onClose} disabled={!!busy}>Close</button>
        {info?.email && !changed && (
          <button className="btn btn-secondary" onClick={test} disabled={!!busy || !info.email_configured}>
            {busy === 'test' ? <span className="spinner" /> : <Send />} Send test email
          </button>
        )}
        {changed && (
          <button className="btn btn-primary" onClick={save} disabled={!!busy || !f.email.trim()}>
            {busy === 'save' && <span className="spinner" />} Save email
          </button>
        )}
      </div>
    </Modal>
  );
}
