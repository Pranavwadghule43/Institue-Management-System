import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AlertCircle, ArrowLeft, Eye, EyeOff, MailCheck } from 'lucide-react';
import logo from '../assets/logo.png';
import { errText, useApp } from '../app/AppContext';
import { api, ApiError } from '../api/client';
import { Field } from '../components/ui';
import { INSTITUTE } from '../lib/whatsapp';

/* UX-001 — Staff sign-in. The server checks the password, throttles repeated failures (FR-003)
   and never reveals whether an account exists (M01).
   23 Nov (SEC-03): after repeated wrong passwords the wait grows; the countdown comes from the server.
   Forgot password (2 Dec 2026): the Admin gets a single-use reset link by email (15 minutes); Staff ask the Admin. */
export default function Login() {
  const { signIn } = useApp();
  const nav = useNavigate();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [touched, setTouched] = useState(false);
  const [lockedFor, setLockedFor] = useState(0);
  const [forgot, setForgot] = useState(false);

  useEffect(() => {
    if (lockedFor <= 0) return;
    const t = setTimeout(() => setLockedFor((s) => s - 1), 1000);
    return () => clearTimeout(t);
  }, [lockedFor]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setTouched(true);
    if (busy || lockedFor > 0 || !username.trim() || !password) return;
    setError('');
    setBusy(true);
    try {
      await signIn(username.trim(), password);
      nav('/');
    } catch (err) {
      setError(errText(err));
      if (err instanceof ApiError && err.status === 429) setLockedFor(err.retryAfter > 0 ? Math.min(err.retryAfter, 900) : 60);
    } finally {
      setBusy(false);
    }
  };

  const today = new Date().toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });

  return (
    <div className="signin">
      <div className="signin__band" aria-hidden />
      <main className="signin__main">
        {forgot ? <ForgotPassword onDone={() => setForgot(false)} /> : (
        <form className="signin__card" onSubmit={submit} noValidate>
          <img className="signin__logo" src={logo} alt={INSTITUTE} />
          <div className="signin__heading">
            <h1>Staff sign-in</h1>
            <span>{today}</span>
          </div>

          {error && (
            <div className="callout danger" role="alert" style={{ marginBottom: 16 }}>
              <AlertCircle />
              <span>
                {error}
              </span>
            </div>
          )}

          <div className="stack" style={{ gap: 14 }}>
            <Field label="Username" htmlFor="u" error={touched && !username.trim() ? 'Enter your username' : undefined}>
              <input id="u" className="input" style={{ height: 42 }} autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus />
            </Field>
            <Field label="Password" htmlFor="p" error={touched && !password ? 'Enter your password' : undefined}>
              <div className="input-group">
                <input id="p" className="input" style={{ height: 42, paddingLeft: 12, paddingRight: 44 }} type={show ? 'text' : 'password'} autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
                <button type="button" className="icon-btn sm pw-toggle" onClick={() => setShow((s) => !s)} aria-label={show ? 'Hide password' : 'Show password'}>
                  {show ? <EyeOff /> : <Eye />}
                </button>
              </div>
            </Field>
            <button className="btn btn-primary btn-lg btn-block" disabled={busy || lockedFor > 0}>
              {busy && <span className="spinner" />}
              {busy ? 'Signing in…' : lockedFor > 0 ? `Wait ${lockedFor}s` : 'Sign in'}
            </button>
          </div>
          <p className="signin__help">
            <button type="button" className="link-btn" onClick={() => setForgot(true)}>Forgot password?</button>
          </p>
        </form>
        )}
      </main>
      <footer className="signin__foot">
        <span>{INSTITUTE}</span>
        <span>Sessions end after 30 minutes of inactivity</span>
      </footer>
    </div>
  );
}


/** Admin: registered email -> reset link. The answer is the same for every address, so nothing can be tested here. */
function ForgotPassword({ onDone }: { onDone: () => void }) {
  const [email, setEmail] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState('');
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())) return setError('Enter the email address registered for the Admin account.');
    setBusy(true);
    setError('');
    try {
      const r = await api<{ message: string }>('/auth/forgot-password', { method: 'POST', body: { email: email.trim() } });
      setSent(r.message);
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="signin__card forgot" onSubmit={submit} noValidate aria-labelledby="fp-title">
      <button type="button" className="btn btn-ghost btn-sm" onClick={onDone} style={{ alignSelf: 'flex-start' }}><ArrowLeft /> Back to sign-in</button>
      <h2 id="fp-title">Forgot password</h2>
      {sent ? (
        <div className="stack" style={{ gap: 12 }}>
          <div className="callout success" role="status"><MailCheck /><span>{sent}</span></div>
          <p className="muted" style={{ margin: 0, fontSize: 13 }}>Open the email on this device and follow the link. Didn’t get it? Check the spam folder, wait a minute, then try again.</p>
          <button type="button" className="btn btn-primary btn-block" onClick={onDone}>Back to sign-in</button>
        </div>
      ) : (
        <div className="stack" style={{ gap: 12 }}>
          {error && <div className="callout danger" role="alert"><AlertCircle /><span>{error}</span></div>}
          <Field label="Admin email address" htmlFor="fp-e" hint="We’ll email a reset link to the Admin’s registered address. It works once, for 15 minutes.">
            <input id="fp-e" type="email" className="input" autoComplete="email" inputMode="email" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus />
          </Field>
          <button className="btn btn-primary btn-block" disabled={busy || !email.trim()}>{busy && <span className="spinner" />} Email me a reset link</button>
          <div className="forgot__staff">
            <strong>Staff member?</strong>
            <span>Staff passwords can’t be reset by email. Ask the Admin to reset yours (Administration → Staff → Reset password).</span>
          </div>
        </div>
      )}
    </form>
  );
}
