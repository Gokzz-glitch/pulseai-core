import type { Category, ImplantedDevice, PredictionPayload } from '../api';

// Every string a user can read about safety lives here so the audit (and its test) has one place to look.

export const PRODUCT_NAME = 'PulseAI';
export const STATUS_LINE = 'Research prototype. Not a licensed medical device.';

export const SAFETY_BANNER = {
  heading: 'Not a licensed medical device',
  lines: [
    'Research prototype: a single-lead AF spot-check. Clinician review is required for every result.',
    'Not for emergencies, monitoring or alarms. If you feel unwell, contact a clinician or your local emergency number.',
  ],
};

export const BATTERY_WARNING = {
  heading: 'Battery power only',
  text: 'Never attach electrodes to a person while the sensor board is connected to a laptop, a charger, USB or any mains-powered equipment. '
    + 'The hardware is not designed or tested to IEC 60601-1.',
};

export const TWELVE_LEAD_NOTE = 'Possible AF is not a diagnosis. It needs confirmation with a 12-lead ECG read by a clinician.';
export const NOT_CLEARANCE_NOTE = 'This is not a clearance. It does not rule out AF, other rhythm problems or heart disease.';
export const SCORE_NOTE = 'AF score: uncalibrated, not a probability.';

/**
 * The six categories. The backend sends the display text in `classification`; this table is used only
 * when a payload lacks it, and mirrors backend/rhythm.py CATEGORY_TEXT.
 */
export const CATEGORY_TEXT: Record<Category, string> = {
  POSSIBLE_AF: 'Possible atrial fibrillation: confirm with a 12-lead ECG',
  REGULAR_NO_AF: 'Regular rhythm, no AF detected',
  INCONCLUSIVE_HR_LOW: 'Inconclusive: heart rate below 50 bpm',
  INCONCLUSIVE_HR_HIGH: 'Inconclusive: heart rate too high to classify',
  INCONCLUSIVE: 'Inconclusive: rhythm not classified',
  POOR_RECORDING: 'Poor recording: check electrodes and record again',
};

export type Tone = 'review' | 'neutral' | 'caution' | 'none';

export function isKnownCategory(c: unknown): c is Category {
  return typeof c === 'string' && c in CATEGORY_TEXT;
}

export function categoryText(p: Pick<PredictionPayload, 'category' | 'classification'> | null | undefined): string {
  if (!p) return '';
  if (typeof p.classification === 'string' && p.classification) return p.classification;
  return isKnownCategory(p.category) ? CATEGORY_TEXT[p.category] : 'Result not recognised by this dashboard';
}

/** Styling only. Colour is never the sole signal: the text label and an icon always accompany it. */
export function categoryTone(c: unknown): Tone {
  if (c === 'POSSIBLE_AF') return 'review';
  if (c === 'REGULAR_NO_AF') return 'neutral';
  if (isKnownCategory(c)) return 'caution';
  return 'none';
}

const REASON_TEXT: Record<string, string> = {
  // backend/spike_filter.py: a pattern check on the signal, not a pacemaker detector.
  pacing_like_spikes: 'Regular sharp spikes in the signal, as a pacemaker can cause. Ask again about an implanted device and check the electrodes.',
};

export function reasonText(reason: unknown): string {
  if (typeof reason === 'string' && reason in REASON_TEXT) return REASON_TEXT[reason];
  return typeof reason === 'string' && reason ? reason.replace(/_/g, ' ') : '';
}

/** Screen-reader sentence for the polite live region. Changes only when a result changes. */
export function resultAnnouncement(p: PredictionPayload | null): string {
  if (!p || !p.category) return 'Waiting for a full strip. No result yet.';
  const hr = typeof p.heart_rate_bpm === 'number' ? ` Heart rate about ${Math.round(p.heart_rate_bpm)} beats per minute.` : '';
  const tail = p.category === 'POSSIBLE_AF' ? ` ${TWELVE_LEAD_NOTE}` : p.category === 'REGULAR_NO_AF' ? ` ${NOT_CLEARANCE_NOTE}` : '';
  return `Screen result: ${categoryText(p)}.${hr}${tail}`;
}

export const REFUSAL_COPY: Record<string, { title: string; body: string }> = {
  population_not_evaluated: {
    title: 'This screen was not evaluated for this person',
    body: 'No rhythm result was produced and none will be shown. The AF screen has only been evaluated for adults aged 18 to 110 without a pacemaker or implanted defibrillator.',
  },
};
export const REFUSAL_FALLBACK = {
  title: 'No rhythm result was produced',
  body: 'The backend declined to analyse this recording. No result is shown.',
};
export const REFUSAL_ADVICE = 'If you have symptoms or concerns about your heart, speak to a clinician. In an emergency call your local emergency number.';

export const DEVICE_LABELS: Record<ImplantedDevice, string> = {
  none: 'None',
  pacemaker: 'Pacemaker',
  icd: 'Implanted defibrillator (ICD)',
  unknown: 'Not sure',
};

export const SOURCE_LABELS: Record<string, string> = {
  MQTT: 'Wi-Fi (MQTT)',
  SERIAL: 'USB serial',
  RECORDED_REAL: 'Recorded dataset',
  HTTP: 'Remote HTTP',
  REPLAY: 'Public recording',
  BLUETOOTH: 'Bluetooth',
  SIMULATION: 'Simulation',
};
