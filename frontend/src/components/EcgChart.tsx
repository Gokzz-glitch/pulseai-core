import { lazy, Suspense, useMemo } from 'react';
import { ecgAltText, fitEcgView } from '../lib/ecgView';
import Guard from './Guard';

const EcgCanvas = lazy(() => import('./EcgCanvas'));

export interface EcgChartProps {
  ecg: number[];
  review: boolean;
  /** True while data is live and fresh. Otherwise the trace is dimmed and labelled. */
  fresh: boolean;
  source: string;
  heartRate?: number | null;
  leadsOff: boolean;
  /** Why the trace is not live, shown on top of it. */
  notLiveReason?: string;
  motion: boolean;
}

export default function EcgChart(props: EcgChartProps) {
  const { ecg, review, fresh, notLiveReason, motion } = props;
  const view = useMemo(() => fitEcgView(ecg), [ecg]);
  return (
    <Guard fallback={<p className="form-error" role="alert">The ECG trace could not be drawn. Reload the page.</p>}>
      <div className={`chart-container ${fresh ? '' : 'chart-stale'}`} data-testid="ecg-chart" role="img" aria-label={ecgAltText(props)}>
        <div className="chart-grid-overlay" aria-hidden="true" />
        {motion && fresh && <div className="scanline" aria-hidden="true" />}
        <Suspense fallback={null}><EcgCanvas view={view} review={review} /></Suspense>
        {!fresh && <div className="chart-overlay" aria-hidden="true">{notLiveReason || 'Not live'}</div>}
      </div>
    </Guard>
  );
}
