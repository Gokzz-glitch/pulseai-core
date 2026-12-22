import { useState } from 'react';
import type { ApiClient, PredictionPayload, ReplayCatalogue, ReplayState } from '../api';
import { describeError } from '../lib/errors';
import { agreement, isGoodVerdict, LABEL_SHORT } from '../lib/replay';
import { categoryText } from '../lib/wording';

export interface ReplayPanelProps {
  client: ApiClient;
  catalogue: ReplayCatalogue;
  replay: ReplayState | null;
  prediction: PredictionPayload | null;
  canControl: boolean;
  onStarted: (r: ReplayState) => void;
}

/** Offline demo: public PhysioNet/CinC 2017 recordings through the live pipeline. Not a person; no consent data involved. */
export default function ReplayPanel({ client, catalogue, replay, prediction, canControl, onStarted }: ReplayPanelProps) {
  const [speed, setSpeed] = useState(2);
  const [error, setError] = useState<string | null>(null);
  const category = prediction?.category;
  const done = !!(replay?.record && prediction?.replay_record === replay.record);
  const verdict = done ? agreement(replay?.label, String(category)) : '';
  const labelOf = (l?: string) => LABEL_SHORT[l || ''] || l;

  const start = async (name: string) => {
    setError(null);
    try {
      const body = await client.startReplay(name, speed);
      onStarted({ ...(body as ReplayState), record: name });
    } catch (e) {
      setError(describeError(e, 'Starting the replay'));
    }
  };

  return (
    <section className="glass replay-panel" aria-labelledby="replay-title" data-testid="replay-panel">
      <div className="panel-header">
        <div className="panel-title-group">
          <h3 className="panel-title" id="replay-title">Replay a public recording (offline)</h3>
          <p className="panel-title-big">Same pipeline as the sensor</p>
        </div>
        <div className="field-inline">
          <label htmlFor="replay-speed">Speed</label>
          <select id="replay-speed" className="select-plain" value={speed} onChange={(e) => setSpeed(Number(e.target.value))} disabled={!canControl}>
            <option value={1}>1x</option><option value={2}>2x</option><option value={4}>4x</option>
          </select>
        </div>
      </div>
      {!canControl && <p className="field-help">Your role can watch but not start replays.</p>}
      <div className="replay-grid" role="group" aria-label="Public recordings">
        {catalogue.records.map((r) => (
          <button key={r.name} type="button" className={`replay-btn ${replay?.record === r.name ? 'active' : ''}`} data-record={r.name}
                  aria-pressed={replay?.record === r.name} disabled={!canControl} onClick={() => start(r.name)}>
            <span className="replay-name">{r.name}</span>
            <span className="replay-label">Dataset label: {labelOf(r.label)}</span>
          </button>
        ))}
      </div>
      {error && <p className="form-error" role="alert">{error}</p>}
      <p className="replay-status" data-testid="replay-status">
        {!replay?.record ? 'Pick a recording. Its 30 s strip streams into the live view and is analysed when the strip is full.'
          : !done ? `Replaying ${replay.record} (dataset label: ${labelOf(replay.label)})...`
          : <>Dataset label <strong>{labelOf(replay.label)}</strong> · screen output <strong>{categoryText(prediction)}</strong> · <span data-testid="replay-verdict" className={isGoodVerdict(verdict) ? 'verdict-ok' : 'verdict-warn'}>{verdict}</span></>}
      </p>
      <p className="replay-note">{[catalogue.source, catalogue.licence, catalogue.caveat].filter(Boolean).join('. ')}</p>
    </section>
  );
}
