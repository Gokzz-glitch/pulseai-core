import { AlertTriangle, CheckCircle2, Info } from 'lucide-react';
import { RESULT_STALE_AFTER_MS, type PredictionPayload, type Refusal } from '../api';
import { agoText } from '../lib/time';
import {
  categoryText, categoryTone, NOT_CLEARANCE_NOTE, REFUSAL_COPY, REFUSAL_FALLBACK, SCORE_NOTE, TWELVE_LEAD_NOTE,
  reasonText, resultAnnouncement,
} from '../lib/wording';
import RefusalNotice from './RefusalNotice';

export interface ResultPanelProps {
  prediction: PredictionPayload | null;
  predictionAt: number | null;
  refusal: Refusal | null;
  /** False while the stream is not live: any result on screen is then labelled as the previous one. */
  fresh: boolean;
  now: number;
}

function ResultAge({ at, fresh, now }: { at: number | null; fresh: boolean; now: number }) {
  const old = at !== null && now - at > RESULT_STALE_AFTER_MS;
  return (
    <p className={`result-age ${old || !fresh ? 'is-stale' : ''}`} data-testid="result-age">
      {old || !fresh ? 'Previous result, received ' : 'Result received '}{agoText(at, now)}
      {(old || !fresh) && '. It may not describe the current signal.'}
    </p>
  );
}

export default function ResultPanel({ prediction, predictionAt, refusal, fresh, now }: ResultPanelProps) {
  const announcement = refusal
    ? `${(REFUSAL_COPY[refusal.reason] ?? REFUSAL_FALLBACK).title}. No rhythm result was produced.`
    : resultAnnouncement(prediction);
  const category = prediction?.category;
  const tone = categoryTone(category);
  const confidence = prediction?.confidence;
  const hr = prediction?.heart_rate_bpm;

  return (
    <section className={`glass result-panel tone-${refusal ? 'none' : tone}`} aria-labelledby="result-title" data-testid="result-panel">
      <div className="panel-header">
        <div className="panel-title-group">
          <h3 className="panel-title" id="result-title">Screen result</h3>
          <p className="panel-title-big">For clinician review</p>
        </div>
      </div>

      {/* Announced politely, and only when the result changes. The ECG trace is never announced. */}
      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="result-announcement">{announcement}</div>

      {refusal ? (
        <RefusalNotice refusal={refusal} />
      ) : !prediction || !category ? (
        <div className="result-body">
          <Info size={28} aria-hidden="true" />
          <p className="result-headline">Waiting for a full strip</p>
          <p className="status-sub">The screen needs a full 30 s strip of clean ECG before it gives a result.</p>
        </div>
      ) : (
        <div className="result-body" data-category={category}>
          {tone === 'review' ? <AlertTriangle size={28} aria-hidden="true" /> : tone === 'neutral' ? <CheckCircle2 size={28} aria-hidden="true" /> : <Info size={28} aria-hidden="true" />}
          <p className="result-headline" data-testid="result-label">{categoryText(prediction)}</p>
          <p className="result-code" data-testid="result-chip">{String(category)}</p>

          {category === 'POSSIBLE_AF' && <p className="result-note result-note-review">{TWELVE_LEAD_NOTE}</p>}
          {category === 'REGULAR_NO_AF' && <p className="result-note">{NOT_CLEARANCE_NOTE}</p>}

          <dl className="result-facts">
            <div><dt>Heart rate</dt><dd>{typeof hr === 'number' ? `${Math.round(hr)} bpm` : 'not measured'}</dd></div>
            <div><dt>AF score</dt><dd>{typeof confidence === 'number' ? confidence.toFixed(2) : 'not scored'}</dd></div>
            {prediction.reason && <div><dt>Reason</dt><dd>{reasonText(prediction.reason)}</dd></div>}
          </dl>
          <p className="result-note-small">{SCORE_NOTE}</p>
          {prediction.eligibility_confirmed === false && <p className="result-note-small">Eligibility of the person was not confirmed (public recording or demo).</p>}
          {prediction.timing_verified === false && <p className="result-note-small">Sample timing was not verified (device sent unframed samples).</p>}
          {prediction.advisory && <p className="status-sub">{prediction.advisory}</p>}
          <ResultAge at={predictionAt} fresh={fresh} now={now} />
        </div>
      )}
    </section>
  );
}
