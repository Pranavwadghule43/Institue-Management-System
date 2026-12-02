/* 2 Dec 2026 — the page an emailed reset link opens: /#/reset-password?token=…
   The token sits after '#', so the browser never sends it to a server; it is moved out of the address bar at once.
   The link works once and only for its 15 minutes. Setting the new password signs out every session. */
import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { AlertCircle, CheckCircle2, Eye, EyeOff, KeyRound } from 'lucide-react';
import logo from '../assets/logo.png';
import { api, getToken } from '../api/client';
import { errText, useApp } from '../app/AppContext';
import { Field } from '../components/ui';
import { INSTITUTE } from '../lib/whatsapp';

type State = 'checking' | 'ready' | 'invalid' | 'done';

export default function ResetPassword() {
  const { signOut } = useApp();
  const [params] = useSearchParams();
  const loc = useLocation();
  const nav = useNavigate();
  // Keep the token in memory only: after reading it, replace the address so it isn't left in history or on screen.
  const [token] = useState(() => params.get('token') ?? (loc.state as { token?: string } | null)?.token ?? '');
  const [state, setState] = useState<State>(token ? 'checking' : 'invalid');
  const [username, setUsername] = useState('');
  const [f, setF] = useState({ next: '', again: '' });
  const [show, setShow] = useState(false);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (params.get('token')) nav('/reset-password', { replace: true, state: { token } });
    if (!token) return;
    api<{ username: string }>('/auth/reset-password/check', { method: 'POST', body: { token } })
      .then((r) => { setUsername(r.username); setState('ready'); })
      .catch(() => setState('invalid'));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (f.next.length < 10) return setErr('New password must be at least 10 characters.');
    if (f.next !== f.again) return setErr('New passwords don’t match.');
    setErr('');
    setBusy(true);
    try {
      await api('/auth/reset-password', { method: 'POST', body: { token, new_password: f.next } });
      if (getToken()) signOut(); // every session was ended on the server
      setState('done');
    } catch (e2) {
      const msg = errText(e2);
      if (/invalid|expired|already been used/i.test(msg)) setState('invalid');
      setErr(msg);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="signin">
      <div className="signin__band" aria-hidden />
      <main className="signin__main">
        <form className="signin__card forgot" onSubmit={submit} noValidate aria-labelledby="rp-title">
          <img className="signin__logo" src={logo} alt={INSTITUTE} />
          <h2 id="rp-title"><KeyRound style={{ width: 18, verticalAlign: '-3px' }} /> Set a new password</h2>
          {state === 'checking' && <div className="row" style={{ gap: 8 }}><span className="spinner" /> Checking your link…</div>}
          {state === 'invalid' && (
            <>
              <div className="callout danger" role="alert"><AlertCircle /><span>This reset link is invalid, has already been used or has expired (links work for 15 minutes). Request a new one from the sign-in page.</span></div>
              <Link className="btn btn-primary btn-block" to="/login">Back to sign-in</Link>
            </>
          )}
          {state === 'done' && (
            <>
              <div className="callout success" role="status"><CheckCircle2 /><span>Password changed. Every device was signed out. Sign in with your new password.</span></div>
              <Link className="btn btn-primary btn-block" to="/login">Go to sign-in</Link>
            </>
          )}
          {state === 'ready' && (
            <div className="stack" style={{ gap: 12 }}>
              <p className="muted" style={{ margin: 0 }}>Account: <strong>{username}</strong></p>
              {err && <div className="callout danger" role="alert"><AlertCircle /><span>{err}</span></div>}
              <Field label="New password" htmlFor="rp-n" hint="At least 10 characters; not your username or a common password.">
                <div className="input-group">
                  <input id="rp-n" className="input" style={{ paddingLeft: 12, paddingRight: 44 }} type={show ? 'text' : 'password'} autoComplete="new-password"
                    value={f.next} onChange={(e) => setF({ ...f, next: e.target.value })} autoFocus />
                  <button type="button" className="icon-btn sm pw-toggle" onClick={() => setShow((s) => !s)} aria-label={show ? 'Hide password' : 'Show password'}>
                    {show ? <EyeOff /> : <Eye />}
                  </button>
                </div>
              </Field>
              <Field label="Confirm new password" htmlFor="rp-a" error={f.again && f.again !== f.next ? 'Passwords don’t match' : undefined}>
                <input id="rp-a" className="input" type={show ? 'text' : 'password'} autoComplete="new-password" value={f.again} onChange={(e) => setF({ ...f, again: e.target.value })} />
              </Field>
              <button className="btn btn-primary btn-lg btn-block" disabled={busy || !f.next || !f.again}>
                {busy && <span className="spinner" />} Save new password
              </button>
            </div>
          )}
        </form>
      </main>
      <footer className="signin__foot">
        <span>{INSTITUTE}</span>
        <span>Password reset</span>
      </footer>
    </div>
  );
}
