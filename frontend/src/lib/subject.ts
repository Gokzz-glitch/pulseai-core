import type { ImplantedDevice } from '../api';

/** What the dashboard knows about the person. Held in memory only; there is no name field anywhere. */
export type Subject =
  | { kind: 'person'; ageYears: number; device: ImplantedDevice; label: string | null; eligibilityConfirmed?: boolean }
  | { kind: 'demo' }; // public recordings only, nobody is being screened
