import { useEffect, useRef, useState } from 'react';
import {
  ApiError, LiveSocket, POLL_MS, WS_URL,
  type ApiClient, type AuthSession, type DiagnosticReport, type HealthInfo, type PredictionPayload,
  type Refusal, type ReplayState, type SocketState,
} from '../api';
import { ecgSignature } from '../lib/ecgView';

export interface LiveData {
  ecg: number[];
  leadsOff: boolean;
  prediction: PredictionPayload | null;
  /** When this dashboard received the prediction (not when the backend computed it). */
  predictionAt: number | null;
  /** A "not_analysed" refusal published on the stream. Never a rhythm result. */
  refusal: Refusal | null;
  diagnostic: DiagnosticReport;
  source: string;
  replay: ReplayState | null;
  socket: SocketState;
  backendUp: boolean;
  /** Last time new samples or a stream message arrived. */
  lastUpdatedAt: number | null;
  health: HealthInfo | null;
}

const INITIAL: LiveData = {
  ecg: [], leadsOff: false, prediction: null, predictionAt: null, refusal: null,
  diagnostic: { status: 'Awaiting ECG stream...' }, source: '', replay: null,
  socket: { status: 'idle', attempt: 0 }, backendUp: true, lastUpdatedAt: null, health: null,
};

export interface LiveControls {
  /** Clear the last result and trace, e.g. when a new replay starts. */
  reset: (patch?: Partial<LiveData>) => void;
  setSource: (s: string) => void;
  setReplay: (r: ReplayState | null) => void;
}

/**
 * Polls /api/ecg, /api/diagnostic and /api/health and listens on /ws. All state lives in this hook, which is
 * mounted only while the dashboard is on screen, so leaving the dashboard (sign-out, consent withdrawn) drops
 * every sample and result from memory.
 */
export function useLiveData(client: ApiClient, session: AuthSession | null, enabled: boolean): [LiveData, LiveControls] {
  const [data, setData] = useState<LiveData>(INITIAL);
  const sigRef = useRef('');
  const predSigRef = useRef('');
  const failuresRef = useRef(0);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const patch = (p: Partial<LiveData> | ((d: LiveData) => Partial<LiveData>)) => {
      if (!cancelled) setData((d) => ({ ...d, ...(typeof p === 'function' ? p(d) : p) }));
    };

    const takePrediction = (p: PredictionPayload, at: number) => {
      const sig = JSON.stringify([p.category, p.heart_rate_bpm, p.confidence, p.replay_record, p.reason]);
      if (sig === predSigRef.current) return;
      predSigRef.current = sig;
      patch({ prediction: p, predictionAt: at, refusal: null });
    };

    const onMessage = (raw: unknown) => {
      const m = raw as PredictionPayload & Partial<Refusal> & { prediction?: PredictionPayload; diagnostic?: DiagnosticReport };
      const at = Date.now();
      if (m.status === 'not_analysed' && !m.category) {
        // Refused: show the refusal and drop any earlier rhythm result so it cannot be read as this person's.
        predSigRef.current = '';
        patch({ refusal: { status: 'not_analysed', reason: String(m.reason ?? 'population_not_evaluated'), detail: m.detail }, prediction: null, predictionAt: null, lastUpdatedAt: at });
        return;
      }
      switch (m.type) {
        case 'leads_off': patch({ leadsOff: true, lastUpdatedAt: at }); return;
        case 'leads_on': patch({ leadsOff: false, lastUpdatedAt: at }); return;
        case 'replay': patch({ replay: m as unknown as ReplayState, lastUpdatedAt: at }); return;
        case 'session_ended':
          // The server dropped the person's session (withdrawal, erasure, expiry): nothing derived from their ECG may stay on screen.
          predSigRef.current = ''; sigRef.current = '';
          patch({ ecg: [], prediction: null, predictionAt: null, refusal: null, diagnostic: { status: 'Awaiting ECG stream...' }, lastUpdatedAt: at });
          return;
        case 'snapshot':
          patch((d) => ({
            ecg: Array.isArray(m.ecg_snapshot) && m.ecg_snapshot.length ? m.ecg_snapshot : d.ecg,
            leadsOff: typeof (m as { leads_off?: boolean }).leads_off === 'boolean' ? !!(m as { leads_off?: boolean }).leads_off : d.leadsOff,
            diagnostic: m.diagnostic ?? d.diagnostic,
            lastUpdatedAt: at,
          }));
          if (m.prediction && m.prediction.category) takePrediction(m.prediction, at);
          return;
        case 'prediction':
          patch((d) => ({
            ecg: Array.isArray(m.ecg_snapshot) && m.ecg_snapshot.length ? m.ecg_snapshot : d.ecg,
            leadsOff: m.reason === 'leads_off_reported_by_device' ? d.leadsOff : false,
            diagnostic: m.fhir_report ?? (m.classification ? { status: 'preliminary', conclusion: m.classification } : d.diagnostic),
            lastUpdatedAt: at,
          }));
          predSigRef.current = '';
          takePrediction(m, at);
          return;
        default:
      }
    };

    const poll = async () => {
      const [ecg, diag, health] = await Promise.allSettled([client.ecg(), client.diagnostic(), client.health()]);
      if (cancelled) return;
      const allDown = [ecg, diag, health].every((r) => r.status === 'rejected' && r.reason instanceof ApiError && r.reason.isNetwork);
      failuresRef.current = allDown ? failuresRef.current + 1 : 0;
      const at = Date.now();
      const next: Partial<LiveData> = { backendUp: failuresRef.current < 2 };
      if (ecg.status === 'fulfilled') {
        const sig = ecgSignature(ecg.value.data);
        if (sig && sig !== sigRef.current) { sigRef.current = sig; next.ecg = ecg.value.data; next.lastUpdatedAt = at; }
        if (typeof ecg.value.leads_off === 'boolean') next.leadsOff = ecg.value.leads_off;
      }
      if (diag.status === 'fulfilled' && diag.value) {
        next.diagnostic = diag.value as DiagnosticReport;
        const lp = diag.value.last_prediction;
        if (lp && lp.category) takePrediction(lp, at);
      }
      if (health.status === 'fulfilled') {
        next.health = health.value;
        if (health.value.active_source) next.source = health.value.active_source;
        if (health.value.replay) next.replay = health.value.replay as ReplayState;
      }
      patch(next);
    };

    void poll();
    const timer = setInterval(() => { void poll(); }, POLL_MS);

    const socket = new LiveSocket({
      url: WS_URL,
      getToken: () => client.getToken(),
      refreshToken: session ? () => session.refreshNow() : undefined,
      onAuthFailure: () => session?.expire('unauthorized'),
      onMessage,
      onState: (s) => patch({ socket: s }),
    });
    socket.start();

    return () => { cancelled = true; clearInterval(timer); socket.stop(); };
  }, [client, session, enabled]);

  const controls: LiveControls = {
    reset: (p) => {
      sigRef.current = ''; predSigRef.current = '';
      setData((d) => ({ ...d, ecg: [], prediction: null, predictionAt: null, refusal: null, diagnostic: { status: 'Awaiting ECG stream...' }, ...p }));
    },
    setSource: (source) => setData((d) => ({ ...d, source })),
    setReplay: (replay) => setData((d) => ({ ...d, replay })),
  };
  return [data, controls];
}
