// Types for the API contract in docs CONTRACTS C1 (auth) and C3 (consent, patient, eligibility).
// The backend is built in parallel; every shape here is "as the contract says". Mismatches are
// meant to be fixed in this folder only.

export type Role = 'viewer' | 'operator' | 'admin';
export type ImplantedDevice = 'none' | 'pacemaker' | 'icd' | 'unknown';

export type Category =
  | 'POSSIBLE_AF'
  | 'REGULAR_NO_AF'
  | 'INCONCLUSIVE_HR_LOW'
  | 'INCONCLUSIVE_HR_HIGH'
  | 'INCONCLUSIVE'
  | 'POOR_RECORDING';

export interface HealthInfo {
  status?: string;
  auth_required?: boolean;
  active_source?: string;
  leads_off?: boolean;
  regulatory_status?: string;
  [k: string]: unknown;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  role: Role;
  expires_in: number;
}

export interface MeResponse {
  username: string;
  role: Role;
  expires_in: number;
}

export interface PrivacyNotice {
  version: string;
  paragraphs: string[];
  /** Purposes the person may agree to separately. Each needs its own tick; none is needed for the check. */
  optionalPurposes: { id: string; description: string }[];
}

export interface ConsentResponse {
  consent_id: string;
  notice_version: string;
}

export interface PatientRequest {
  consent_id: string;
  age_years: number;
  implanted_device: ImplantedDevice;
  label: string | null;
}

/** 422 body for a person the screen was not evaluated for. It is NOT a rhythm result. */
export interface Refusal {
  status: 'not_analysed';
  reason: string;
  detail?: string;
}

export interface DiagnosticReport {
  status?: string;
  conclusion?: string;
  id?: string;
  [k: string]: unknown;
}

export interface PredictionPayload {
  type?: string;
  category?: Category | string;
  classification?: string;
  reason?: string;
  algorithm?: string;
  advisory?: string;
  confidence?: number | null;
  confidence_source?: string;
  confidence_calibrated?: boolean;
  heart_rate_bpm?: number | null;
  quality?: { template_corr?: number; [k: string]: unknown };
  ecg_snapshot?: number[];
  fhir_report?: DiagnosticReport;
  replay_record?: string;
  eligibility_confirmed?: boolean;
  timing_verified?: boolean;
  [k: string]: unknown;
}

export interface ReplayState {
  record?: string;
  label?: string;
  label_text?: string;
  status?: string;
  speed?: number;
  seconds?: number;
  result?: string | null;
}

export interface ReplayRecord { name: string; label: string; label_text: string; seconds: number }
export interface ReplayCatalogue { records: ReplayRecord[]; source?: string; licence?: string; caveat?: string }

export interface EcgResponse { data?: number[]; leads_off?: boolean; buffer_size?: number }
