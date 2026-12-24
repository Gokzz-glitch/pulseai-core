import { lazy, memo, Suspense, useEffect, useState } from 'react';
import { type ApiClient, type AuthSession, type ReplayCatalogue, type Role } from '../api';
import { useLiveData } from '../hooks/useLiveData';
import { useNow } from '../hooks/useNow';
import { connectionView } from '../lib/connection';
import { DEVICE_LABELS } from '../lib/wording';
import type { Subject } from '../lib/subject';
import ConnectionStatus from './ConnectionStatus';
import EcgChartBase from './EcgChart';
import FhirPanel from './FhirPanel';
import Guard from './Guard';
import ReplayPanel from './ReplayPanel';
import ResultPanel from './ResultPanel';
import SourceControl from './SourceControl';

const HeartPulse = lazy(() => import('./HeartPulse'));
const EcgChart = memo(EcgChartBase);

export interface DashboardProps {
  client: ApiClient;
  session: AuthSession | null;
  /** Role from sign-in. With auth disabled (development) the API is open and every control is offered. */
  role: Role | null;
  subject: Subject | null;
  motion: boolean;
  endError?: string | null;
}

function SubjectCard({ subject }: { subject: Subject | null }) {
  if (!subject) return <p className="subject-card" data-testid="subject-card">Viewing the current session (read-only). No person details are shown.</p>;
  if (subject.kind === 'demo') return <p className="subject-card" data-testid="subject-card">Public recordings only: nobody is being screened.</p>;
  return (
    <p className="subject-card" data-testid="subject-card">
      Session{subject.label ? ` ${subject.label}` : ''}: age {subject.ageYears}, implanted device: {DEVICE_LABELS[subject.device].toLowerCase()}.
      {subject.eligibilityConfirmed === false && ' Eligibility was not confirmed by the backend.'}
    </p>
  );
}

export default function Dashboard({ client, session, role, subject, motion, endError }: DashboardProps) {
  const [data, live] = useLiveData(client, session, true);
  const [catalogue, setCatalogue] = useState<ReplayCatalogue | null>(null);
  const now = useNow(1000);
  const canControl = role === null || role === 'operator' || role === 'admin';

  useEffect(() => {
    let cancelled = false;
    client.replayCatalogue().then((c) => { if (!cancelled && c?.records) setCatalogue(c); }).catch(() => { /* no catalogue: the panel stays hidden */ });
    return () => { cancelled = true; };
  }, [client]);

  const conn = connectionView(data.socket, data.backendUp, data.lastUpdatedAt, now);
  const category = data.prediction?.category;
  const review = category === 'POSSIBLE_AF';

  return (
    <div className="dashboard">
      <h2 className="sr-only">Spot-check dashboard</h2>
      {endError && <p className="form-error" role="alert">{endError}</p>}
      <SubjectCard subject={subject} />
      <ConnectionStatus socket={data.socket} backendUp={data.backendUp} lastUpdatedAt={data.lastUpdatedAt} now={now} />

      <div className="main-grid">
        <div className="left-col">
          <section className="glass ecg-panel" aria-labelledby="ecg-title">
            <div className="panel-header">
              <div className="panel-title-group">
                <h3 className="panel-title" id="ecg-title">Live ECG</h3>
                <p className="panel-title-big">Source: {data.source || 'unknown'}</p>
              </div>
              <span className={`badge ${data.leadsOff ? 'badge-rose' : 'badge-emerald'}`} data-testid="leads-badge">
                <span aria-hidden="true">{data.leadsOff ? '✕' : '✓'}</span> {data.leadsOff ? 'Leads off' : 'Leads connected'}
              </span>
            </div>

            <SourceControl client={client} source={data.source} canControl={canControl} demoOnly={subject?.kind === 'demo'} onChanged={live.setSource} />

            <EcgChart ecg={data.ecg} review={review} fresh={conn.fresh} source={data.source} heartRate={data.prediction?.heart_rate_bpm}
                      leadsOff={data.leadsOff} notLiveReason={conn.overlay} motion={motion} />

            <div className="dt-overlay">
              {motion && (
                <Guard fallback={null}>
                  <Suspense fallback={null}>
                    <HeartPulse bpm={data.prediction?.heart_rate_bpm || 72} review={review} />
                  </Suspense>
                </Guard>
              )}
              <div className="dt-info">
                <p className="dt-label">Heart rate (latest strip)</p>
                <p className="dt-value" data-testid="heart-rate">{typeof data.prediction?.heart_rate_bpm === 'number' ? <>{Math.round(data.prediction.heart_rate_bpm)} <span className="dt-unit">bpm</span></> : 'not measured'}</p>
              </div>
            </div>
          </section>

          {catalogue && catalogue.records.length > 0 && (
            <ReplayPanel client={client} catalogue={catalogue} replay={data.replay} prediction={data.prediction} canControl={canControl}
                         onStarted={(r) => { live.reset({ source: 'REPLAY', replay: r, diagnostic: { status: `Replaying ${r.record}...` } }); }} />
          )}
        </div>

        <div className="right-col">
          <ResultPanel prediction={data.prediction} predictionAt={data.predictionAt} refusal={data.refusal} fresh={conn.fresh} now={now} />
          <FhirPanel report={data.diagnostic} />
        </div>
      </div>
    </div>
  );
}
