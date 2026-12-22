import { useState } from 'react';
import type { ApiClient } from '../api';
import { describeError } from '../lib/errors';
import { SOURCE_LABELS } from '../lib/wording';
import BatteryWarning from './BatteryWarning';

const SOURCES = ['MQTT', 'SERIAL', 'RECORDED_REAL', 'HTTP', 'REPLAY'] as const;
const DEVICE_SOURCES = new Set(['MQTT', 'SERIAL', 'HTTP', 'BLUETOOTH']);

export interface SourceControlProps {
  client: ApiClient;
  source: string;
  canControl: boolean;
  /** Public-recordings-only mode: sensor sources are not offered. */
  demoOnly: boolean;
  onChanged: (s: string) => void;
}

export default function SourceControl({ client, source, canControl, demoOnly, onChanged }: SourceControlProps) {
  const [error, setError] = useState<string | null>(null);
  const change = async (next: string) => {
    setError(null);
    const prev = source;
    onChanged(next);
    try { await client.setSource(next); } catch (e) { onChanged(prev); setError(describeError(e, 'Switching the data source')); }
  };
  return (
    <div className="source-control">
      <div className="field-inline">
        <label htmlFor="source-select">Data source</label>
        <select id="source-select" className="select-plain" value={source} disabled={!canControl} onChange={(e) => change(e.target.value)}>
          {source && !(SOURCES as readonly string[]).includes(source) && <option value={source}>{SOURCE_LABELS[source] ?? source}</option>}
          {SOURCES.map((s) => (
            <option key={s} value={s} disabled={s === 'REPLAY' || (demoOnly && DEVICE_SOURCES.has(s))}>
              {SOURCE_LABELS[s]}{s === 'REPLAY' ? ' (start one below)' : ''}
            </option>
          ))}
        </select>
      </div>
      {!canControl && <p className="field-help">Your role can watch but not change the source.</p>}
      {demoOnly && <p className="field-help">Public recordings only: sensor sources are off because nobody is being screened.</p>}
      <BatteryWarning />
      {error && <p className="form-error" role="alert">{error}</p>}
    </div>
  );
}
