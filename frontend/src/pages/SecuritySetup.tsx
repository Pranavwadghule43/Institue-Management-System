/* Security screens shown instead of the app right after sign-in.
   SEC-05 — a temporary password (new staff, or reset by the Admin) must be replaced first; the server enforces it
   (403 on every other endpoint).
   2 Dec 2026: the one-time recovery keys are gone. A forgotten Admin password is reset with an emailed link (sign-in page →
   Forgot password?); the Admin resets Staff passwords (Staff Management → Reset password). */
import { useState } from 'react';
import { AlertCircle, KeyRound, LogOut } from 'lucide-react';
import logo from '../assets/logo.png';
import { api } from '../api/client';
import { errText, useApp } from '../app/AppContext';
import { Field } from '../components/ui';
import { INSTITUTE } from '../lib/whatsapp';

export function Frame({ title, sub, icon, children, signOutButton = true }: { title: string; sub: string; icon: React.ReactNode; children: React.ReactNode; signOutButton?: boolean }) {
  const { signOut, user } = useApp();
  return (
    <div className="signin">
      <div className="signin__band" aria-hidden />
      <main className="signin__main">
        <div className="signin__card security-setup">
          <img className="signin__logo" src={logo} alt={INSTITUTE} />
          <div className="security-setup__head">
            <span className="security-setup__icon">{icon}</span>
            <div>
              <h1>{title}</h1>
              <p>{sub}</p>
            </div>
          </div>
          {children}
          {signOutButton && (
            <button type="button" className="btn btn-ghost btn-block" style={{ marginTop: 8 }} onClick={signOut}>
              <LogOut /> Sign out ({user.username})
            </button>
          )}
        </div>
      </main>
      <footer className="signin__foot">
        <span>{INSTITUTE}</span>
        <span>Security</span>
      </footer>
    </div>
  );
}

export function ForcedPasswordChange() {
  const { refreshMe, toast } = useApp();
  const [f, setF] = useState({ current: '', next: '', again: '' });
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (f.next.length < 10) return setErr('New password must be at least 10 characters.');
    if (f.next !== f.again) return setErr('New passwords don’t match.');
    setErr('');
    setBusy(true);
    try {
      await api('/auth/change-password', { method: 'POST', body: { current_password: f.current, new_password: f.next } });
      toast('success', 'Password changed', 'Use your new password from now on.');
      await refreshMe();
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Frame title="Choose your own password" sub="You signed in with a temporary password. Replace it before you continue." icon={<KeyRound />}>
      <form className="stack" style={{ gap: 12 }} onSubmit={save} noValidate>
        {err && <div className="callout danger" role="alert"><AlertCircle /><span>{err}</span></div>}
        <Field label="Temporary password" htmlFor="fp0">
          <input id="fp0" type="password" className="input" autoComplete="current-password" value={f.current} onChange={(e) => setF({ ...f, current: e.target.value })} autoFocus />
        </Field>
        <Field label="New password" htmlFor="fp1" hint="At least 10 characters; not your username or a common password.">
          <input id="fp1" type="password" className="input" autoComplete="new-password" value={f.next} onChange={(e) => setF({ ...f, next: e.target.value })} />
        </Field>
        <Field label="Repeat new password" htmlFor="fp2">
          <input id="fp2" type="password" className="input" autoComplete="new-password" value={f.again} onChange={(e) => setF({ ...f, again: e.target.value })} />
        </Field>
        <button className="btn btn-primary btn-lg btn-block" disabled={busy || !f.current || !f.next || !f.again}>
          {busy && <span className="spinner" />} Save and continue
        </button>
      </form>
    </Frame>
  );
}
