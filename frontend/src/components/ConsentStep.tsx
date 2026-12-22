import { useEffect, useState } from 'react';
import { ApiError, type ApiClient, type PrivacyNotice } from '../api';
import { useFocusOnMount } from '../hooks/useFocusOnMount';

export interface ConsentStepProps {
  client: ApiClient;
  onAccepted: (consent: { id: string; noticeVersion: string }) => void;
  /** e.g. "Consent is required. It may have been withdrawn or expired." */
  notice?: string;
}

function noticeError(e: unknown): string {
  if (e instanceof ApiError && e.isNetwork) return 'Cannot reach the backend, so the privacy notice could not be loaded.';
  if (e instanceof ApiError && e.status === 404) return 'This backend does not provide a privacy notice (GET /api/privacy/notice). Consent cannot be recorded, so the dashboard stays closed.';
  return 'The privacy notice could not be loaded.';
}

/**
 * Fetches the notice from the backend and shows it in full. Nothing proceeds until the notice has loaded,
 * the box is ticked and the button pressed: if the notice cannot be shown, consent cannot be recorded.
 */
export default function ConsentStep({ client, onAccepted, notice: banner }: ConsentStepProps) {
  const [notice, setNotice] = useState<PrivacyNotice | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [agreed, setAgreed] = useState(false);
  const [optional, setOptional] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [declined, setDeclined] = useState(false);
  const headingRef = useFocusOnMount<HTMLHeadingElement>();

  const [round, setRound] = useState(0);

  useEffect(() => {
    let cancelled = false;
    client.privacyNotice().then(
      (n) => { if (!cancelled) setNotice(n); },
      (e) => { if (!cancelled) setLoadError(noticeError(e)); },
    );
    return () => { cancelled = true; };
  }, [client, round]);
  const retry = () => { setLoadError(null); setRound((n) => n + 1); };

  const accept = async () => {
    if (!notice || !agreed || busy) return;
    setBusy(true); setError(null);
    try {
      const res = await client.createConsent(notice.version, optional);
      onAccepted({ id: res.consent_id, noticeVersion: res.notice_version });
    } catch (e) {
      if (e instanceof ApiError && e.isNetwork) {
        setError('Cannot reach the backend. Consent was not recorded.');
      } else {
        // The server says why (for example the operator has not set the fiduciary name or grievance contact): show it.
        const why = e instanceof ApiError && e.detail ? ` ${e.detail}` : '';
        setError(`Consent was not recorded (HTTP ${e instanceof ApiError ? e.status : '?'}).${why} Try again.`);
      }
    } finally {
      setBusy(false);
    }
  };

  if (declined) {
    return (
      <section className="step-card" aria-labelledby="consent-title">
        <h2 id="consent-title" tabIndex={-1} ref={headingRef} className="step-title">Consent not given</h2>
        <p className="step-lead">Nothing has been recorded and no ECG is shown. You can read the notice again if you change your mind.</p>
        <button type="button" className="btn" onClick={() => { setDeclined(false); setAgreed(false); setOptional([]); }}>Read the notice again</button>
      </section>
    );
  }

  return (
    <section className="step-card" aria-labelledby="consent-title">
      <h2 id="consent-title" tabIndex={-1} ref={headingRef} className="step-title">Consent to a spot-check</h2>
      {banner && <p className="form-notice" role="status">{banner}</p>}
      {loadError ? (
        <div>
          <p className="form-error" role="alert">{loadError}</p>
          <button type="button" className="btn" onClick={retry}>Try again</button>
        </div>
      ) : !notice ? (
        <p role="status">Loading the privacy notice...</p>
      ) : (
        <>
          <div className="consent-notice-text" role="region" aria-labelledby="notice-heading" tabIndex={0} data-testid="consent-notice">
            <h3 id="notice-heading" className="notice-heading">Privacy notice, version {notice.version}</h3>
            {notice.paragraphs.map((p, i) => <p key={i}>{p}</p>)}
          </div>
          <div className="field field-check">
            <input id="consent-agree" type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
            <label htmlFor="consent-agree">The person being screened has read this notice and agrees to a single-lead ECG spot-check as described.</label>
          </div>
          {notice.optionalPurposes.length > 0 && (
            <fieldset className="consent-optional">
              <legend>Optional choices. The check is the same whether or not these are ticked.</legend>
              {notice.optionalPurposes.map((p) => (
                <div className="field field-check" key={p.id}>
                  <input id={`consent-${p.id}`} type="checkbox" checked={optional.includes(p.id)}
                    onChange={(e) => setOptional((cur) => (e.target.checked ? [...cur, p.id] : cur.filter((id) => id !== p.id)))} />
                  <label htmlFor={`consent-${p.id}`}>{p.description}</label>
                </div>
              ))}
            </fieldset>
          )}
          {error && <p className="form-error" role="alert">{error}</p>}
          <div className="btn-row">
            <button type="button" className="btn btn-primary" disabled={!agreed || busy} onClick={accept}>{busy ? 'Recording consent...' : 'Accept and continue'}</button>
            <button type="button" className="btn" onClick={() => setDeclined(true)}>Decline</button>
          </div>
        </>
      )}
    </section>
  );
}
