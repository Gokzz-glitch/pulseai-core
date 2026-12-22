import { useRef, useState, type FormEvent } from 'react';
import { ApiError, isConsentRequired, refusalFrom, type ApiClient, type ImplantedDevice, type Refusal } from '../api';
import { useFocusOnMount } from '../hooks/useFocusOnMount';
import { checkLabel, checkSubject, LABEL_MAX, MAX_AGE, MIN_AGE } from '../lib/eligibility';
import type { Subject } from '../lib/subject';
import { DEVICE_LABELS } from '../lib/wording';
import BatteryWarning from './BatteryWarning';
import RefusalNotice from './RefusalNotice';

export interface PatientStepProps {
  client: ApiClient;
  consentId: string;
  onRegistered: (s: Subject) => void;
  onDemo: () => void;
}

const DEVICES: ImplantedDevice[] = ['none', 'pacemaker', 'icd', 'unknown'];

export default function PatientStep({ client, consentId, onRegistered, onDemo }: PatientStepProps) {
  const [age, setAge] = useState('');
  const [device, setDevice] = useState<ImplantedDevice | ''>('');
  const [label, setLabel] = useState('');
  const [errors, setErrors] = useState<{ age?: string; device?: string; label?: string; form?: string }>({});
  const [refusal, setRefusal] = useState<Refusal | null>(null);
  const [busy, setBusy] = useState(false);
  const headingRef = useFocusOnMount<HTMLHeadingElement>();
  const refusalRef = useRef<HTMLHeadingElement>(null);
  const errorSummaryRef = useRef<HTMLDivElement>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setRefusal(null);
    const next: typeof errors = {};
    const ageNum = /^\d{1,3}$/.test(age.trim()) ? Number(age.trim()) : null;
    if (!device) next.device = 'Choose one option.';
    const labelError = checkLabel(label);
    if (labelError) next.label = labelError;

    const check = checkSubject(ageNum, (device || 'none') as ImplantedDevice);
    if ('reason' in check && check.reason === 'age_invalid') next.age = check.message;
    if (Object.keys(next).length) {
      setErrors(next);
      setTimeout(() => errorSummaryRef.current?.focus(), 0);
      return;
    }
    setErrors({});
    if ('reason' in check) { // under 18, over 110 or an implanted device: not sent, not analysed
      setRefusal({ status: 'not_analysed', reason: 'population_not_evaluated', detail: check.message });
      setTimeout(() => refusalRef.current?.focus(), 0);
      return;
    }

    setBusy(true);
    try {
      const res = await client.registerPatient({
        consent_id: consentId, age_years: ageNum as number, implanted_device: device as ImplantedDevice, label: label.trim() || null,
      });
      onRegistered({ kind: 'person', ageYears: ageNum as number, device: device as ImplantedDevice, label: label.trim() || null, eligibilityConfirmed: res?.eligibility_confirmed });
    } catch (err) {
      const r = refusalFrom(err);
      if (r) { setRefusal(r); setTimeout(() => refusalRef.current?.focus(), 0); }
      else if (isConsentRequired(err)) { /* the client hook has already sent the user back to the consent step */ }
      else if (err instanceof ApiError && err.status === 401) { /* back to sign-in via the client hook */ }
      else {
        setErrors({ form: err instanceof ApiError && err.isNetwork ? 'Cannot reach the backend. Nothing was started.' : `The session could not be started (HTTP ${err instanceof ApiError ? err.status : '?'}).` });
        setTimeout(() => errorSummaryRef.current?.focus(), 0);
      }
    } finally {
      setBusy(false);
    }
  };

  const summary = Object.values(errors).filter(Boolean) as string[];

  return (
    <section className="step-card" aria-labelledby="patient-title">
      <h2 id="patient-title" tabIndex={-1} ref={headingRef} className="step-title">About the person being screened</h2>
      <p className="step-lead">The screen has been evaluated only for adults aged {MIN_AGE} to {MAX_AGE} without a pacemaker or implanted defibrillator. Do not enter a name.</p>

      {refusal && <RefusalNotice refusal={refusal} headingRef={refusalRef} />}

      <form onSubmit={submit} noValidate aria-busy={busy}>
        {summary.length > 0 && (
          <div className="error-summary" role="alert" tabIndex={-1} ref={errorSummaryRef}>
            <p className="error-summary-title">Please fix the following</p>
            <ul>{summary.map((s) => <li key={s}>{s}</li>)}</ul>
          </div>
        )}

        <div className="field">
          <label htmlFor="patient-age">Age in years</label>
          <input id="patient-age" name="age" type="text" inputMode="numeric" autoComplete="off" value={age} onChange={(e) => setAge(e.target.value)}
                 aria-invalid={!!errors.age} aria-describedby={errors.age ? 'patient-age-err' : undefined} aria-required="true" />
          {errors.age && <p id="patient-age-err" className="field-error">{errors.age}</p>}
        </div>

        <fieldset className="field" aria-describedby={errors.device ? 'patient-device-err' : 'patient-device-help'}>
          <legend>Implanted heart device</legend>
          <p id="patient-device-help" className="field-help">Pacemaker or implanted defibrillator (ICD). If you are not sure, choose "Not sure".</p>
          {DEVICES.map((d) => (
            <div className="radio" key={d}>
              <input id={`device-${d}`} type="radio" name="device" value={d} checked={device === d} onChange={() => setDevice(d)} />
              <label htmlFor={`device-${d}`}>{DEVICE_LABELS[d]}</label>
            </div>
          ))}
          {errors.device && <p id="patient-device-err" className="field-error">{errors.device}</p>}
        </fieldset>

        <div className="field">
          <label htmlFor="patient-label">Session label (optional)</label>
          <input id="patient-label" name="label" type="text" autoComplete="off" spellCheck={false} value={label} onChange={(e) => setLabel(e.target.value)}
                 aria-invalid={!!errors.label} aria-describedby={`patient-label-help${errors.label ? ' patient-label-err' : ''}`} />
          <p id="patient-label-help" className="field-help">A pseudonym or code, not a name. Up to {LABEL_MAX} letters, digits, spaces, underscores or hyphens.</p>
          {errors.label && <p id="patient-label-err" className="field-error">{errors.label}</p>}
        </div>

        <BatteryWarning id="patient-battery" />

        <div className="btn-row">
          <button type="submit" className="btn btn-primary" disabled={busy} aria-describedby="patient-battery">{busy ? 'Starting...' : 'Start spot-check'}</button>
          <button type="button" className="btn" onClick={onDemo}>Use public recordings only (nobody is being screened)</button>
        </div>
      </form>
    </section>
  );
}
