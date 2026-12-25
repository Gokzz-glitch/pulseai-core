import { lazy, Suspense, useEffect, useMemo, useState } from 'react';
import { ApiError, createApi, type Api } from './api';
import AppHeader from './components/AppHeader';
import ConsentStep from './components/ConsentStep';
import Dashboard from './components/Dashboard';
import Guard from './components/Guard';
import PatientStep from './components/PatientStep';
import SafetyBanner from './components/SafetyBanner';
import SignIn from './components/SignIn';
import { useDocumentTitle } from './hooks/useDocumentTitle';
import { useMotion } from './hooks/useMotion';
import type { Subject } from './lib/subject';
import { STATUS_LINE } from './lib/wording';

const Decor = lazy(() => import('./components/Decor'));

type Boot = { status: 'probing' } | { status: 'down' } | { status: 'ready'; authRequired: boolean };
const SIGN_OUT_NOTICE: Record<string, string> = {
  expired: 'Your session expired. Sign in again.',
  unauthorized: 'Your session ended. Sign in again.',
};

export interface AppProps { api?: Api }

/**
 * Screens, in order: backend probe -> sign-in (only if the backend asks) -> consent -> person details -> dashboard.
 * The screen is derived from state, so losing consent (403) or the session (401) sends the user back by itself,
 * and everything about the person lives only in this component's memory.
 */
export default function App({ api: injected }: AppProps) {
  const api = useMemo(() => injected ?? createApi(), [injected]);
  const { client, session } = api;
  const motion = useMotion();

  const [boot, setBoot] = useState<Boot>({ status: 'probing' });
  const [forceAuth, setForceAuth] = useState(false);
  const [auth, setAuth] = useState(session.current);
  const [signInNotice, setSignInNotice] = useState<string | undefined>();
  const [consent, setConsent] = useState<{ id: string; noticeVersion: string } | null>(null);
  const [consentNotice, setConsentNotice] = useState<string | undefined>();
  const [subject, setSubject] = useState<Subject | null>(null);
  const [endError, setEndError] = useState<string | null>(null);
  const [probeRound, setProbeRound] = useState(0);

  // Probe /api/health: it is open and says whether sign-in is needed. While the backend is down, retry every 3 s.
  useEffect(() => {
    let cancelled = false;
    let retry: ReturnType<typeof setTimeout> | undefined;
    client.health().then(
      (h) => { if (!cancelled) setBoot({ status: 'ready', authRequired: h.auth_required === true }); },
      () => {
        if (cancelled) return;
        setBoot({ status: 'down' });
        retry = setTimeout(() => setProbeRound((n) => n + 1), 3000);
      },
    );
    return () => { cancelled = true; if (retry) clearTimeout(retry); };
  }, [client, probeRound]);

  useEffect(() => {
    const offAuth = api.hooks.on('authNeeded', () => setForceAuth(true));
    const offConsent = api.hooks.on('consentRequired', () => {
      setConsent(null); setSubject(null);
      setConsentNotice('Consent is required. It may have been withdrawn or may have expired. Please review the notice and accept again.');
    });
    const unsub = session.subscribe((s, reason) => {
      setAuth(s);
      if (s.status === 'anonymous') {
        // Whoever signs in next must not inherit the previous person's consent or details.
        setConsent(null); setSubject(null); setEndError(null); setConsentNotice(undefined);
        setSignInNotice(reason ? SIGN_OUT_NOTICE[reason] : undefined);
      } else {
        setSignInNotice(undefined);
      }
    });
    return () => { unsub(); offAuth(); offConsent(); };
  }, [api, session]);
  useEffect(() => () => session.dispose(), [session]);

  const authRequired = boot.status === 'ready' && (boot.authRequired || forceAuth);
  const signedIn = auth.status === 'authenticated';
  const role = signedIn ? auth.role : null;
  const readOnly = role === 'viewer';

  const withdrawAnd = async (after: () => Promise<void> | void) => {
    if (consent) {
      try { await client.withdrawConsent(consent.id); }
      catch (e) {
        // 404 means it is already gone. Anything else: say so and stay, rather than pretend it was withdrawn.
        if (!(e instanceof ApiError && e.status === 404)) {
          setEndError(e instanceof ApiError && e.isNetwork ? 'Consent could not be withdrawn: cannot reach the backend. The session is still open.' : 'Consent could not be withdrawn. The session is still open.');
          return;
        }
      }
    }
    setEndError(null);
    await after();
  };
  const endSession = () => withdrawAnd(() => { setConsent(null); setSubject(null); setConsentNotice(undefined); });
  const signOut = () => withdrawAnd(() => session.logout());

  let step: 'boot' | 'signin' | 'consent' | 'patient' | 'dashboard';
  if (boot.status !== 'ready') step = 'boot';
  else if (authRequired && !signedIn) step = 'signin';
  else if (readOnly) step = 'dashboard';
  else if (!consent) step = 'consent';
  else if (!subject) step = 'patient';
  else step = 'dashboard';

  const TITLES = { boot: 'Connecting', signin: 'Sign in', consent: 'Consent', patient: 'Person details', dashboard: 'Dashboard' } as const;
  useDocumentTitle(TITLES[step]);

  return (
    <div className="app-shell">
      {motion.allowed && <Guard fallback={null}><Suspense fallback={null}><Decor /></Suspense></Guard>}
      <a className="skip-link" href="#main">Skip to main content</a>
      <div className="app-wrapper">
        <SafetyBanner />
        <AppHeader
          user={signedIn ? { username: auth.username, role: auth.role } : null}
          motion={motion}
          onSignOut={signedIn ? signOut : undefined}
          onEndSession={step === 'dashboard' && consent ? endSession : undefined}
        />
        <main id="main" tabIndex={-1} className="app-main">
          {step === 'boot' && (
            boot.status === 'down'
              ? <section className="step-card" aria-labelledby="boot-title">
                  <h2 id="boot-title" className="step-title">Backend not reachable</h2>
                  <p className="step-lead form-error" role="alert">The dashboard cannot reach the PulseAI backend. It keeps trying every few seconds.</p>
                  <button type="button" className="btn" onClick={() => setProbeRound((n) => n + 1)}>Try now</button>
                </section>
              : <p role="status" className="step-lead">Connecting to the backend...</p>
          )}
          {step === 'signin' && <SignIn notice={signInNotice} onSubmit={(u, p) => session.login(u, p)} />}
          {step === 'consent' && <ConsentStep client={client} notice={consentNotice} onAccepted={(c) => { setConsent(c); setConsentNotice(undefined); }} />}
          {step === 'patient' && consent && <PatientStep client={client} consentId={consent.id} onRegistered={setSubject} onDemo={() => setSubject({ kind: 'demo' })} />}
          {step === 'dashboard' && <Dashboard client={client} session={signedIn ? session : null} role={role} subject={subject} motion={motion.allowed} endError={endError} />}
        </main>
        <footer className="app-footer">
          {STATUS_LINE} Single-lead AF spot-check: clinician review required, not for emergencies. Everything runs on the backend you operate; fonts are bundled.{' '}
          <a href="/licences.txt" target="_blank" rel="noopener">Licences of the open-source parts (new tab)</a>
        </footer>
      </div>
    </div>
  );
}
