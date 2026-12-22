import type { ImplantedDevice } from '../api';

// UI-side pre-check of CONTRACTS C3. The backend (backend/eligibility.py) is the authority and refuses
// again on its own; this only avoids sending data for a person the screen cannot be used on, and gives
// the message at once. It deliberately knows nothing about "production": `unknown` device and a missing
// age are left to the server.

export const MIN_AGE = 18;
export const MAX_AGE = 110;

export type SubjectCheck =
  | { ok: true }
  | { ok: false; reason: 'age_under_18' | 'age_over_110' | 'implanted_device' | 'age_invalid'; message: string };

export function checkSubject(age: number | null, device: ImplantedDevice): SubjectCheck {
  if (age === null || !Number.isInteger(age) || age < 0) {
    return { ok: false, reason: 'age_invalid', message: 'Enter the age in whole years.' };
  }
  if (age < MIN_AGE) {
    return { ok: false, reason: 'age_under_18', message: `The AF screen has not been evaluated for people under ${MIN_AGE}, so it cannot be used here.` };
  }
  if (age > MAX_AGE) {
    return { ok: false, reason: 'age_over_110', message: `The AF screen has not been evaluated above age ${MAX_AGE}, so it cannot be used here.` };
  }
  if (device === 'pacemaker' || device === 'icd') {
    return { ok: false, reason: 'implanted_device', message: 'The AF screen has not been evaluated for people with a pacemaker or implanted defibrillator, so it cannot be used here.' };
  }
  return { ok: true };
}

/** Same rule the API states: 24 characters of letters, digits, space, underscore, hyphen. A name does not belong here. */
export const LABEL_PATTERN = /^[A-Za-z0-9 _-]{0,24}$/;
export const LABEL_MAX = 24;

export function checkLabel(label: string): string | null {
  if (LABEL_PATTERN.test(label)) return null;
  return label.length > LABEL_MAX
    ? `Use at most ${LABEL_MAX} characters.`
    : 'Use only letters, digits, spaces, underscores and hyphens.';
}
