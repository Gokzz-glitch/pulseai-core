import { useState, type FormEvent } from 'react';
import { useFocusOnMount } from '../hooks/useFocusOnMount';
import { signInErrorText } from '../lib/errors';

export interface SignInProps {
  onSubmit: (username: string, password: string) => Promise<void>;
  /** Why the user is back here, e.g. "Your session ended." */
  notice?: string;
}

export default function SignIn({ onSubmit, notice }: SignInProps) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const headingRef = useFocusOnMount<HTMLHeadingElement>();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    if (!username.trim() || !password) { setError('Enter your username and password.'); return; }
    setBusy(true); setError(null);
    try {
      await onSubmit(username.trim(), password);
    } catch (err) {
      setError(signInErrorText(err));
      setPassword('');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="step-card" aria-labelledby="signin-title">
      <h2 id="signin-title" tabIndex={-1} ref={headingRef} className="step-title">Sign in</h2>
      <p className="step-lead">Sign in with the account your administrator created for you. Your session ends when you close or reload this page.</p>
      {notice && <p className="form-notice" role="status">{notice}</p>}
      <form onSubmit={submit} noValidate aria-busy={busy}>
        <div className="field">
          <label htmlFor="signin-username">Username</label>
          <input id="signin-username" name="username" type="text" autoComplete="username" autoCapitalize="none" spellCheck={false}
                 value={username} onChange={(e) => setUsername(e.target.value)} aria-invalid={!!error} aria-describedby={error ? 'signin-error' : undefined} />
        </div>
        <div className="field">
          <label htmlFor="signin-password">Password</label>
          <input id="signin-password" name="password" type="password" autoComplete="current-password"
                 value={password} onChange={(e) => setPassword(e.target.value)} aria-invalid={!!error} aria-describedby={error ? 'signin-error' : undefined} />
        </div>
        {error && <p id="signin-error" className="form-error" role="alert">{error}</p>}
        <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? 'Signing in...' : 'Sign in'}</button>
      </form>
    </section>
  );
}
