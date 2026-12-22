export interface EcgView { pts: number[]; min: number; max: number }

/**
 * Last ~2000 samples thinned to about 500 points, on an axis fitted to the signal. Sources send raw
 * units (ADC counts, mV, 1000 units/mV), so the axis is fitted, not calibrated, and carries no tick labels.
 */
export function fitEcgView(ecg: number[]): EcgView {
  const tail = ecg.length > 2000 ? ecg.slice(-2000) : ecg;
  const step = tail.length > 600 ? 4 : 1;
  const pts = step === 1 ? tail : tail.filter((_, i) => i % step === 0);
  if (pts.length === 0) return { pts, min: -10, max: 150 };
  const sorted = [...pts].sort((x, y) => x - y);
  const lo = sorted[Math.floor(0.005 * (sorted.length - 1))];
  const hi = sorted[Math.ceil(0.995 * (sorted.length - 1))];
  const pad = Math.max((hi - lo) * 0.12, 1e-6);
  return { pts, min: lo - pad, max: hi + pad };
}

/** Cheap fingerprint to tell whether a polled buffer holds new samples. */
export function ecgSignature(ecg: number[] | undefined): string {
  if (!ecg || ecg.length === 0) return '';
  const tail = ecg.slice(-6).join(',');
  return `${ecg.length}:${ecg[0]}:${tail}`;
}

/** Text alternative for the canvas: what it shows, not every sample. Updated with the data, not announced. */
export function ecgAltText({ ecg, fresh, source, heartRate, leadsOff }: { ecg: number[]; fresh: boolean; source: string; heartRate?: number | null; leadsOff: boolean }): string {
  if (ecg.length === 0) return 'Live ECG trace: no signal received yet.';
  const parts = [`Single-lead ECG trace, most recent seconds, source ${source || 'unknown'}.`];
  if (typeof heartRate === 'number') parts.push(`Latest strip heart rate about ${Math.round(heartRate)} beats per minute.`);
  if (leadsOff) parts.push('Electrodes report leads off.');
  if (!fresh) parts.push('The trace is not live: it shows the last data received.');
  parts.push('The vertical axis is fitted to the signal and is not calibrated.');
  return parts.join(' ');
}

