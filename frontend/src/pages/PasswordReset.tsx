import { useEffect, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { AlertCircle, ArrowLeft, CheckCircle2, Eye, EyeOff, MailCheck } from 'lucide-react';
import logo from '../assets/logo.png';
import { errText } from '../app/AppContext';
import { api, ApiError } from '../api/client';
import { Field } from '../components/ui';
import { INSTITUTE } from '../lib/whatsapp';
import { cleanIdentifier, MIN_PASSWORD_LENGTH, newPasswordIssue, resetTokenFrom } from '../lib/passwordReset';

/* 21 Dec 2026 — forgotten password by email (replaces the recovery key). Three public screens beside the sign-in page:
   Forgot password (username or registered email) → Email sent → Reset password (from the emailed link) → success → sign-in.
   The answer never says whether an account exists; the link works once and expires; the token stays in the # part of the
   address, so it never reaches a server log. */

function Card({ children, label }: { children: React.ReactNode; label: string }) {
  return (
    <div className="signin">
      <div className="signin__band" aria-hidden />
      <main className="signin__main">
        <section className="signin__card forgot" aria-label={label}>
          <img className="signin__logo" src={logo} alt={INSTITUTE} />
          {children}
        </section>
      </main>
      <footer className="signin__foot">
        <span>{INSTITUTE}</span>
        <span>Password reset</span>
      </footer>
    </div>
  );
}

function Back() {
  return <Link className="btn btn-ghost btn-sm" to="/login" style={{ alignSelf: 'flex-start' }}><ArrowLeft /> Back to sign-in</Link>;
}

export function ForgotPassword() {
  const nav = useNavigate();
  const [identifier, setIdentifier] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const value = cleanIdentifier(identifier);
    if (!value) return setError('Enter your username or the email address on your account.');
    setBusy(true);
    setError('');
    try {
      await api('/auth/password-reset/request', { method: 'POST', body: { identifier: value } });
      nav('/forgot-password/sent', { replace: true });
    } catch (err) {
      setError(errText(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card label="Forgot password">
      <Back />
      <h2>Forgot password</h2>
      <p className="muted" style={{ margin: 0 }}>Enter your username or the email address registered on your account. We’ll email you a link to choose a new password.</p>
      <form className="stack" style={{ gap: 12 }} onSubmit={submit} noValidate>
        {error && <div className="callout danger" role="alert"><AlertCircle /><span>{error}</span></div>}
        <Field label="Username or email" htmlFor="fp-id">
          <input id="fp-id" className="input" autoComplete="username" value={identifier} onChange={(e) => setIdentifier(e.target.value)} autoFocus />
        </Field>
        <button className="btn btn-primary btn-block" disabled={busy}>{busy && <span className="spinner" />} Send reset link</button>
      </form>
      <div className="forgot__staff">
        <strong>No email address on your account?</strong>
        <span>Staff: ask the Admin to add one or to reset your password (Staff page). Admin: ask whoever runs the server.</span>
      </div>
    </Card>
  );
}

export function ResetEmailSent() {
  return (
    <Card label="Check your email">
      <div className="security-setup__head">
        <span className="security-setup__icon"><MailCheck /></span>
        <div>
          <h2>Check your email</h2>
          <p>If an account matches and has an email address, we’ve sent it a link to reset the password. Check your inbox and spam folder.</p>
        </div>
      </div>
      <p className="muted" style={{ margin: 0 }}>The link works once and expires soon. Nothing arrived? Wait a few minutes, then ask again.</p>
      <Link className="btn btn-primary btn-block" to="/login">Back to sign-in</Link>
      <Link className="btn btn-ghost btn-block" to="/forgot-password">Send another link</Link>
    </Card>
  );
}

export function ResetPassword() {
  const nav = useNavigate();
  const { search } = useLocation();
  const token = resetTokenFrom(search);
  const [state, setState] = useState<'checking' | 'ready' | 'invalid' | 'done'>(token ? 'checking' : 'invalid');
  const [f, setF] = useState({ next: '', again: '' });
  const [show, setShow] = useState(false);
  const [error, setError] = useState('');
  const [fields, setFields] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!token) return;
    let live = true;
    api('/auth/password-reset/check', { method: 'POST', body: { token } })
      .then(() => live && setState('ready'))
      .catch((err) => {
        if (!live) return;
        if (err instanceof ApiError && err.code === 'RESET_LINK_INVALID') setState('invalid');
        else { setState('ready'); setError(errText(err)); }
      });
    return () => { live = false; };
  }, [token]);

  useEffect(() => {
    if (state !== 'done') return;
    const t = setTimeout(() => nav('/login', { replace: true }), 5000);
    return () => clearTimeout(t);
  }, [state, nav]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const issue = newPasswordIssue(f.next, f.again);
    if (issue) return setError(issue);
    setBusy(true);
    setError('');
    setFields({});
    try {
      await api('/auth/password-reset/confirm', { method: 'POST', body: { token, new_password: f.next, confirm_password: f.again } });
      setF({ next: '', again: '' });
      setState('done');
    } catch (err) {
      if (err instanceof ApiError && err.code === 'RESET_LINK_INVALID') setState('invalid');
      else { setError(errText(err)); if (err instanceof ApiError) setFields(err.fields); }
    } finally {
      setBusy(false);
    }
  };

  if (state === 'checking') {
    return <Card label="Reset password"><div className="denied"><span className="spinner" aria-label="Checking the link" /></div></Card>;
  }
  if (state === 'invalid') {
    return (
      <Card label="Reset link not valid">
        <h2>This link can’t be used</h2>
        <div className="callout danger" role="alert"><AlertCircle /><span>This reset link is invalid, already used or expired. Ask for a new one.</span></div>
        <Link className="btn btn-primary btn-block" to="/forgot-password">Send a new link</Link>
        <Link className="btn btn-ghost btn-block" to="/login">Back to sign-in</Link>
      </Card>
    );
  }
  if (state === 'done') {
    return (
      <Card label="Password changed">
        <div className="callout success" role="status"><CheckCircle2 /><span>Your password was changed. For your safety you were signed out everywhere. Sign in with the new password.</span></div>
        <Link className="btn btn-primary btn-block" to="/login" replace>Go to sign-in</Link>
        <p className="muted" style={{ margin: 0, fontSize: 13 }}>Taking you to the sign-in page…</p>
      </Card>
    );
  }
  return (
    <Card label="Reset password">
      <h2>Choose a new password</h2>
      <form className="stack" style={{ gap: 12 }} onSubmit={submit} noValidate>
        {error && <div className="callout danger" role="alert"><AlertCircle /><span>{error}</span></div>}
        <Field label="New password" htmlFor="rp-n" error={fields.new_password} hint={`At least ${MIN_PASSWORD_LENGTH} characters; not your username or a common password.`}>
          <div className="input-group">
            <input id="rp-n" type={show ? 'text' : 'password'} className="input" style={{ paddingLeft: 12, paddingRight: 44 }} autoComplete="new-password" value={f.next}
              onChange={(e) => setF({ ...f, next: e.target.value })} autoFocus />
            <button type="button" className="icon-btn sm pw-toggle" onClick={() => setShow((s) => !s)} aria-label={show ? 'Hide password' : 'Show password'}>
              {show ? <EyeOff /> : <Eye />}
            </button>
          </div>
        </Field>
        <Field label="Repeat new password" htmlFor="rp-a" error={fields.confirm_password}>
          <input id="rp-a" type={show ? 'text' : 'password'} className="input" autoComplete="new-password" value={f.again} onChange={(e) => setF({ ...f, again: e.target.value })} />
        </Field>
        <button className="btn btn-primary btn-block" disabled={busy || !f.next || !f.again}>{busy && <span className="spinner" />} Set new password</button>
      </form>
    </Card>
  );
}
