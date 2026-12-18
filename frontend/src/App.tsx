import { recordingBody } from './uploadForm.ts';
import React, { useState, useEffect, useMemo, useRef } from 'react';
import { Line } from 'react-chartjs-2';
import {
  Activity,
  Shield,
  Cpu,
  AlertTriangle,
  CheckCircle2,
  Wifi,
  Zap,
  Info,
} from 'lucide-react';
import {
  Chart as ChartJS,
  CategoryScale,
  LinearScale,
  PointElement,
  LineElement,
  Tooltip,
} from 'chart.js';

ChartJS.register(CategoryScale, LinearScale, PointElement, LineElement, Tooltip);

interface DiagnosticReport {
  status?: string;
  conclusion?: string;
  id?: string;
  extension?: Array<{ url: string; valueString?: string; valueDecimal?: number }>;
}

const usbLabels: Record<string, string> = {
  waiting: 'Waiting for USB data', streaming: 'USB data arriving',
  silent: 'USB stream paused', disconnected: 'USB disconnected', leads_off: 'Leads Off',
};

interface PredictionPayload {
  stream_revision?: number;
  usb_state?: string;
  usb_revision?: number;
  type: string;
  category?: string;               // POSSIBLE_AF | REGULAR_NO_AF | INCONCLUSIVE_HR_LOW | INCONCLUSIVE_HR_HIGH | INCONCLUSIVE | POOR_RECORDING
  classification?: string;         // the category's display text
  reason?: string;
  algorithm?: string;
  advisory?: string;
  confidence?: number | null;      // AF score; null when the strip was not scored
  confidence_source?: string;      // "logistic_rr_features" | "rule"
  confidence_calibrated?: boolean; // always false: no calibration study
  heart_rate_bpm?: number | null;
  quality?: { template_corr?: number; [k: string]: unknown };
  ecg_snapshot?: number[];
  fhir_report?: DiagnosticReport;
  replay_record?: string;          // set when the strip came from an offline replay (ADR-0002)
  // type === 'replay'
  record?: string;
  label?: string;
  label_text?: string;
  status?: string;
  speed?: number;
  seconds?: number;
  result?: string | null;
}

interface ReplayRecord { name: string; label: string; label_text: string; seconds: number; }
interface ReplayCatalogue { records: ReplayRecord[]; source?: string; licence?: string; caveat?: string; }

// What the screen would have to say to agree with the dataset label. "Other rhythm" and
// "noisy" have no matching screen output: inconclusive or poor recording is the safe answer.
const LABEL_SHORT: Record<string, string> = { N: 'Normal', A: 'AF', O: 'Other rhythm', '~': 'Noisy' };
const agreement = (label?: string, category?: string): string => {
  if (!label || !category) return '';
  if (label === 'A') return category === 'POSSIBLE_AF' ? 'agrees' : 'AF not flagged';
  if (label === 'N') return category === 'REGULAR_NO_AF' ? 'agrees' : category === 'POSSIBLE_AF' ? 'false flag' : 'not classified';
  return category === 'POSSIBLE_AF' ? 'flagged for review' : 'not called AF';
};

// The authenticated gateway serves both HTTP and WebSocket traffic.
// Never embed a bench address or a service credential in the browser bundle.
const BACKEND = window.location.origin;
const WS_URL = new URL('/ws', BACKEND);
WS_URL.protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
const ECG_JITTER_DELAY_MS = 200;
const ECG_RENDER_INTERVAL_MS = 40;

const apiHeaders = (): HeadersInit => ({});

// ─── JSON Syntax Highlighter ─────────────────────────────────
const syntaxHighlight = (json: string) => {
  return json
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/("(\\u[a-zA-Z0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g, (match) => {
      let cls = 'fhir-number';
      if (/^"/.test(match)) {
        cls = /:$/.test(match) ? 'fhir-key' : 'fhir-string';
      } else if (/true|false/.test(match)) {
        cls = 'fhir-bool';
      } else if (/null/.test(match)) {
        cls = 'fhir-null';
      }
      return `<span class="${cls}">${match}</span>`;
    });
};

// ─── App ─────────────────────────────────────────────────────
function Decision({ lastPrediction }: { lastPrediction: PredictionPayload | null }) {
  const category = lastPrediction?.category;
  const isAnomaly = category === 'POSSIBLE_AF';
  const isRegular = category === 'REGULAR_NO_AF';
  return (
    <>
      {isAnomaly ? (
        <div
          key="alert"
          className="triage-alert"
        >
          <div className="alert-icon-ring">
            <AlertTriangle size={40} color="var(--rose)" />
          </div>
          <p className="status-label-alert">Possible AF: clinician review</p>
          <div className="class-name">{lastPrediction?.classification}</div>
          <p className="status-sub">{lastPrediction?.advisory}</p>
          <button className="notify-btn" disabled title="ABHA integration is not implemented">
            ABHA push: not implemented
          </button>
        </div>
      ) : (
        <div
          key="normal"
          className="triage-normal"
        >
          <div className="success-icon-ring">
            {isRegular
              ? <CheckCircle2 size={40} color="var(--cyan)" />
              : <Info size={40} color={category ? 'var(--amber)' : '#94a3b8'} />}
          </div>
          <p className="status-label-normal" style={isRegular ? undefined : { color: category ? 'var(--amber)' : 'var(--text-dim, #94a3b8)' }}>{isRegular ? 'No sign of AF in this strip' : category ? 'Not classified' : 'Waiting for a full strip'}</p>
          <p className="status-sub">{lastPrediction?.classification || 'The screen needs 30 s of clean ECG.'}</p>
          {lastPrediction?.advisory && <p className="status-sub">{lastPrediction.advisory}</p>}
        </div>
      )}
    </>
  );
}

type UploadResult = PredictionPayload & { input: { format: string; fs: number; seconds: number } };

function UploadCard({ signal }: { signal: AbortSignal }) {
  const [file, setFile] = useState<File | null>(null);
  const [manual, setManual] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<UploadResult | null>(null);

  async function check(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || busy) return;
    setResult(null);
    setError('');
    if (file.size > 1_000_000) {
      setError('Recording exceeds 1 MB.');
      return;
    }
    const data = recordingBody(file, event.currentTarget.elements, manual);
    setBusy(true);
    try {
      const response = await fetch(BACKEND + '/api/upload', {
        method: 'POST', body: data, headers: apiHeaders(), redirect: 'error', cache: 'no-store',
        signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
      });
      const body = await response.json();
      if (!response.ok) {
        if (response.status === 400) setManual(true);
        setError(typeof body.detail === 'string' ? body.detail : 'Check the recording and try again.');
        return;
      }
      setResult(body);
    } catch {
      setError('Could not reach the recording service. Please try again.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="glass replay-panel" aria-labelledby="file-title">
      <h2 className="panel-title-big" id="file-title">Check your own recording</h2>
      <p className="replay-note">Research prototype, not a diagnosis. The screen was tested on CinC 2017 hand-held recordings, not on Apple Watch recordings. If you feel unwell, contact a doctor.</p>
      <p>Use a synthetic, single-channel CSV or TXT file, 30–120 seconds, up to 1 MB. The private server keeps a short digest and summary in its audit log.</p>
      <form onSubmit={check} style={{ display: 'grid', gap: 12 }}>
        <label>Recording file
          <input type="file" accept=".csv,.txt" required disabled={busy} style={{ maxWidth: '100%' }}
            onChange={e => {
              setFile(e.target.files?.[0] ?? null);
              setResult(null);
              setError('');
              setManual(false);
            }} />
        </label>
        <label><input type="checkbox" checked={manual} disabled={busy}
          onChange={e => { setManual(e.target.checked); setResult(null); setError(''); }} /> Enter sample rate and unit for plain files</label>
        {manual && <>
          <label>Sample rate (Hz) <input type="number" name="fs" min={100} max={2000} step="any"
            onChange={() => setResult(null)} disabled={busy} required /></label>
          <label>Unit <select name="unit" required defaultValue="" disabled={busy} onChange={() => setResult(null)}>
            <option disabled value="">Choose unit</option><option value="uV">µV</option><option value="mV">mV</option>
          </select></label>
        </>}
        <button className="replay-btn" type="submit" disabled={busy || !file}>{busy ? 'Checking…' : 'Check recording'}</button>
      </form>
      {error && <p role="alert">{error}</p>}
      <div aria-live="polite">
        {result && <>
          <p>Uploaded strip · {result.input.format} · {result.input.seconds} s · {result.input.fs} Hz</p>
          <Decision lastPrediction={result} />
        </>}
      </div>
    </section>
  );
}

function App() {
  const [generation, setGeneration] = useState(0);
  return <ViewingSession key={generation} onEnd={() => setGeneration(n => n + 1)} />;
}

function ViewingSession({ onEnd }: { onEnd: () => void }) {
  const [session] = useState(() => new AbortController());
  const endViewing = () => {
    session.abort();
    onEnd();
  };
  const [uploadEnabled, setUploadEnabled] = useState(false);
  const [sampleRate, setSampleRate] = useState<number | null>(null);
  const [availableSources, setAvailableSources] = useState<string[] | null>(null);
  const [replayError, setReplayError] = useState('');
  const replayRequest = useRef(0);
  const [sourceError, setSourceError] = useState('');
  const [sourceBusy, setSourceBusy] = useState(false);
  const [consentGiven, setConsentGiven] = useState(false);
  const [ecgData, setEcgData] = useState<number[]>([]);
  const [diagnostic, setDiagnostic] = useState<DiagnosticReport>({ status: 'Awaiting ECG stream...' });
  const [leadsOff, setLeadsOff] = useState(false);
  const [connectionState, setConnectionState] = useState<'connecting' | 'connected' | 'offline'>('connecting');
  const [lastPrediction, setLastPrediction] = useState<PredictionPayload | null>(null);
  const [dataSource, setDataSource] = useState<string>('IDLE');
  const [catalogue, setCatalogue] = useState<ReplayCatalogue | null>(null);
  const [replay, setReplay] = useState<PredictionPayload | null>(null);
  const [replaySpeed, setReplaySpeed] = useState<number>(2);
  const [, setTick] = useState(0);

  const wsRef     = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<number | null>(null);
  const pingRef   = useRef<number | null>(null);
  const fhirRef   = useRef<HTMLPreElement>(null);
  const ecgJitterQueueRef = useRef<Array<{ at: number; data: number[] }>>([]);

  const [usbState, setUsbState] = useState('inactive');
  const usbRef = useRef('inactive');
  const pollEpoch = useRef(0);
  const resetStrip = (status: string) => {
    pollEpoch.current++;
    ecgJitterQueueRef.current = [];
    setEcgData([]);
    setLastPrediction(null);
    setLeadsOff(false);
    setDiagnostic({ status });
  };
  const streamRef = useRef<number | null>(null);
  const [windowKey, setWindowKey] = useState(0);
  const acceptWindow = (revision?: number) => {
    if (typeof revision !== 'number' || !Number.isSafeInteger(revision)) return false;
    if (streamRef.current !== null && revision < streamRef.current) return false;
    if (revision !== streamRef.current) {
      streamRef.current = revision;
      resetStrip('Awaiting ECG stream...');
      setReplay(null);
      setWindowKey(k => k + 1);
    }
    return true;
  };
  const applyUsb = (status?: string) => {
    const next = status && Object.hasOwn(usbLabels, status) ? status : 'inactive';
    if (usbRef.current === next) return;
    usbRef.current = next;
    setUsbState(next);
    resetStrip(usbLabels[next] || 'Awaiting ECG stream...');
    setLeadsOff(next === 'leads_off');
  };

  const enqueueEcgSnapshot = (snapshot?: number[]) => {
    if (!Array.isArray(snapshot) || snapshot.length === 0) return;
    ecgJitterQueueRef.current.push({ at: Date.now(), data: snapshot });
    if (ecgJitterQueueRef.current.length > 24) {
      ecgJitterQueueRef.current = ecgJitterQueueRef.current.slice(-24);
    }
  };

  useEffect(() => {
    const t = setInterval(() => setTick(n => n + 1), 1000);
    return () => clearInterval(t);
  }, []);

  useEffect(() => {
    if (!consentGiven) return;
    const jitterTimer = window.setInterval(() => {
      const queue = ecgJitterQueueRef.current;
      const now = Date.now();
      let picked: number[] | null = null;
      while (queue.length > 0 && now - queue[0].at >= ECG_JITTER_DELAY_MS) {
        const next = queue.shift();
        if (next?.data?.length) picked = next.data;
      }
      if (picked) setEcgData(picked);
    }, ECG_RENDER_INTERVAL_MS);
    return () => clearInterval(jitterTimer);
  }, [consentGiven]);

  useEffect(() => {
    if (!consentGiven) return;
    const pollHealthAndStrip = async () => {
      const epoch = ++pollEpoch.current;
      try {
        const [ecgRes, healthRes] = await Promise.all([
          fetch(`${BACKEND}/api/ecg`, { headers: apiHeaders(), signal: session.signal }),
          fetch(`${BACKEND}/api/health`, { headers: apiHeaders(), signal: session.signal }),
        ]);
        const ecgJson = await ecgRes.json();
        const healthJson = await healthRes.json();
        if (epoch !== pollEpoch.current) return;
        if (!healthRes.ok || !ecgRes.ok) throw new Error('Stream unavailable');
        if (ecgJson.stream_revision !== healthJson.stream_revision || !acceptWindow(ecgJson.stream_revision)) return;
        if (ecgJson.usb_revision !== healthJson.usb_revision) return;
        applyUsb(healthJson.usb_state);
        setUploadEnabled(healthRes.ok && healthJson.upload_enabled === true);
        setSampleRate(healthRes.ok && typeof healthJson.sample_rate_hz === 'number'
          && Number.isFinite(healthJson.sample_rate_hz) && healthJson.sample_rate_hz > 0
          ? healthJson.sample_rate_hz : null);
        setAvailableSources(healthRes.ok && Array.isArray(healthJson.available_sources)
          ? healthJson.available_sources.filter((source: unknown): source is string => typeof source === 'string')
          : null);

        if (healthJson.active_source === 'SERIAL') {
          setDataSource('SERIAL');
          if (healthJson.usb_state !== 'streaming') return;
          enqueueEcgSnapshot(ecgJson.data);
          setLastPrediction(ecgJson.usb_prediction ?? null);
          setDiagnostic(ecgJson.usb_prediction?.fhir_report ?? { status: 'Monitoring' });
          return;
        }
        enqueueEcgSnapshot(ecgJson.data);
        if (ecgJson.leads_off !== undefined) setLeadsOff(ecgJson.leads_off);
        setLastPrediction(ecgJson.prediction ?? null);
        setDiagnostic(ecgJson.diagnostic ?? { status: ecgJson.prediction?.classification ?? 'Awaiting ECG stream...' });
        if (healthRes.ok && healthJson.active_source) setDataSource(healthJson.active_source);
      } catch {
        if (epoch !== pollEpoch.current) return;
        resetStrip('Stream unavailable');
        if (usbRef.current !== 'inactive') applyUsb('disconnected');
        setUploadEnabled(false);
        setSampleRate(null);
        setAvailableSources(null);
      }
    };
    void pollHealthAndStrip();
    const poll = setInterval(pollHealthAndStrip, 2000);
    return () => { ++pollEpoch.current; clearInterval(poll); };
  }, [consentGiven]);

  useEffect(() => {
    if (!consentGiven) return;
    let closedManually = false;

    const connect = () => {
      if (closedManually || session.signal.aborted) return;
      setConnectionState('connecting');
      const ws = new WebSocket(WS_URL);
      wsRef.current = ws;

      ws.onopen = () => {
        if (closedManually || session.signal.aborted || ws !== wsRef.current) return;
        streamRef.current = null;
        resetStrip('Awaiting ECG stream...');
        setConnectionState('connected');
        if (pingRef.current) clearInterval(pingRef.current);
        pingRef.current = window.setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) ws.send('ping');
        }, 15000);
      };

      ws.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data) as PredictionPayload;
          if (closedManually || session.signal.aborted || ws !== wsRef.current || !acceptWindow(payload.stream_revision)) return;
          if (payload.type === 'window_reset') return;
          if (payload.type === 'usb') { applyUsb(payload.usb_state); return; }
          if (payload.type === 'leads_off') { setLeadsOff(true); return; }
          if (payload.type === 'leads_on') { setLeadsOff(false); return; }
          if (payload.type === 'replay') { setReplay(payload); return; }
          if (payload.type === 'snapshot') {
            applyUsb(payload.usb_state);
            enqueueEcgSnapshot(payload.ecg_snapshot);
            return;
          }
          if (payload.type === 'prediction') {
            enqueueEcgSnapshot(payload.ecg_snapshot);
            if (payload.reason !== 'leads_off_reported_by_device') setLeadsOff(false);
            setLastPrediction(payload);
            if (payload.fhir_report) setDiagnostic(payload.fhir_report);
            else setDiagnostic({ status: 'monitoring', conclusion: payload.classification });
          }
        } catch { /* Poll again on the next cycle. */ }
      };

      ws.onerror = () => setConnectionState('offline');
      ws.onclose = () => {
        if (ws !== wsRef.current) return;
        if (pingRef.current) clearInterval(pingRef.current);
        if (closedManually || session.signal.aborted) return;
        resetStrip('Stream unavailable');
        if (usbRef.current !== 'inactive') applyUsb('disconnected');
        setConnectionState('offline');
        reconnectRef.current = window.setTimeout(connect, 2000);
      };
    };

    connect();
    return () => {
      closedManually = true;
      session.abort();
      if (reconnectRef.current) clearTimeout(reconnectRef.current);
      if (pingRef.current) clearInterval(pingRef.current);
      wsRef.current?.close();
    };
  }, [consentGiven]);

  useEffect(() => {
    if (!consentGiven) return;
    fetch(`${BACKEND}/api/replay`, { headers: apiHeaders(), signal: session.signal })
      .then(r => (r.ok ? r.json() : null))
      .then(body => { if (body?.records) setCatalogue(body); })
      .catch(() => {});
  }, [consentGiven]);

  const startReplay = async (name: string) => {
    const request = ++replayRequest.current;
    setReplayError('');
    try {
      const r = await fetch(`${BACKEND}/api/replay/start?record=${encodeURIComponent(name)}&speed=${replaySpeed}`,
        { method: 'POST', headers: apiHeaders(), signal: session.signal });
      if (session.signal.aborted || request !== replayRequest.current) return;
      if (!r.ok) {
        setReplayError(r.status === 409
          ? 'The stream changed before replay started. Check the current source before trying again.'
          : 'Replay could not start. Check your connection and access, then try again.');
        return;
      }
      const body = await r.json();
      if (session.signal.aborted || request !== replayRequest.current || !acceptWindow(body.stream_revision)) return;
      ecgJitterQueueRef.current = [];
      setEcgData([]);
      setLastPrediction(null);
      setDiagnostic({ status: `Replaying ${name}…` });
      setDataSource('REPLAY');
      setReplay({ type: 'replay', ...body });
    } catch {
      if (!session.signal.aborted && request === replayRequest.current) {
        setReplayError('Replay could not be confirmed. Check the current source and connection.');
      }
    }
  };

  const handleSourceChange = async (source: string) => {
    replayRequest.current++;
    setReplayError('');
    setSourceError('');
    setSourceBusy(true);
    try {
      const response = await fetch(`${BACKEND}/api/source?source=${encodeURIComponent(source)}`,
        { method: 'POST', headers: apiHeaders(), signal: session.signal });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        setSourceError(typeof body?.detail === 'string' ? body.detail : `Source switch rejected (${response.status}).`);
        return;
      }
      const body = await response.json();
      if (!Number.isSafeInteger(body.stream_revision)) {
        setSourceError('Source revision unavailable. Waiting for stream confirmation.');
        return;
      }
      if (!acceptWindow(body.stream_revision)) return;
      setDataSource(body.new_source || source);
    } catch {
      setSourceError('Could not switch source. Check the server connection and try again.');
    } finally {
      setSourceBusy(false);
    }
  };

  useEffect(() => {
    if (fhirRef.current) {
      fhirRef.current.innerHTML = syntaxHighlight(JSON.stringify(diagnostic, null, 2));
    }
  }, [diagnostic]);

  const category      = lastPrediction?.category;
  const confidence    = lastPrediction?.confidence;
  const scoreSource   = lastPrediction?.confidence_source;
  const scoreSourceLabel =
    scoreSource === 'logistic_rr_features' ? 'RR + P-WAVE' :
    scoreSource === 'rule' ? 'NONE (RULE)' : '—';
  const heartRate     = lastPrediction?.heart_rate_bpm;
  const templateCorr  = lastPrediction?.quality?.template_corr;
  const signalQuality = category === 'POOR_RECORDING' ? 'poor'
    : typeof templateCorr === 'number' ? `ok · ${templateCorr.toFixed(2)}` : '—';
  // "Anomaly" styling means only: flagged for clinician review as possible AF.
  const isAnomaly     = category === 'POSSIBLE_AF';
  const isRegular     = category === 'REGULAR_NO_AF';
  const resultChip    = !category ? 'AWAITING STRIP' : isAnomaly ? 'REVIEW: POSSIBLE AF' : isRegular ? 'NO SIGN OF AF' : 'NOT CLASSIFIED';

  const replayDone = !!(replay?.record && lastPrediction?.replay_record === replay.record);
  const replayVerdict = replayDone ? agreement(replay?.label, category) : '';

  const now = new Date();
  const timeStr = now.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

  // Show up to 2000 source samples, thinned to about 500 points, on a fitted axis.
  // Sources send raw units (ADC counts, mV, or 1000 units/mV for public recordings),
  // so the old fixed -10..150 axis drew real ECG as a solid block.
  const view = useMemo(() => {
    const tail = ecgData.length > 2000 ? ecgData.slice(-2000) : ecgData;
    const step = tail.length > 600 ? 4 : 1;
    const pts = step === 1 ? tail : tail.filter((_: number, i: number) => i % step === 0);
    if (pts.length === 0) return { pts, min: -10, max: 150 };
    const sorted = [...pts].sort((x, y) => x - y);
    const lo = sorted[Math.floor(0.005 * (sorted.length - 1))];
    const hi = sorted[Math.ceil(0.995 * (sorted.length - 1))];
    const pad = Math.max((hi - lo) * 0.12, 1e-6);
    return { pts, min: lo - pad, max: hi + pad };
  }, [ecgData]);

  const chartData = useMemo(() => ({
    labels: view.pts.map((_: number, i: number) => i.toString()),
    datasets: [{
      data: view.pts,
      borderColor: '#59dce9',
      backgroundColor: isAnomaly ? 'rgba(244,63,94,0.05)' : 'rgba(0,245,212,0.04)',
      tension: 0.15,
      borderWidth: 2,
      pointRadius: 0,
      fill: false,
    }],
  }), [view, isAnomaly]);

  const chartOptions = {
    responsive: true,
    maintainAspectRatio: false,
    animation: false as const,
    scales: {
      x: {
        ticks: { color: '#a9b4bc', maxTicksLimit: 6, maxRotation: 0 },
        title: { display: true, text: 'Displayed sample index (thinned)', color: '#a9b4bc' },
        grid: { color: '#252c31' },
      },
      y: {
        min: view.min, max: view.max,
        grid: { color: '#252c31' },
        ticks: { color: '#a9b4bc', maxTicksLimit: 5 },
        title: { display: true, text: 'Source units · auto scale', color: '#a9b4bc' },
        border: { display: false },
      },
    },
    plugins: { legend: { display: false } },
  };

  if (!consentGiven) {
    return (
      <div className="app-shell">
        <div className="consent-wrap">
          <div
            className="consent-card anim"
          >
            <div className="consent-header-glass">
              <div className="consent-logo">
                <div className="consent-logo-bg">
                  <Activity size={32} color="var(--cyan)" />
                </div>
                <div className="consent-logo-ring" />
              </div>
              <h1 className="consent-title">PULSEAI</h1>
              <p className="consent-sub">Signal review for synthetic recordings</p>
            </div>

            <div className="consent-notice">
              <div className="consent-notice-title">
                <Shield size={18} color="var(--cyan)" />
                Before starting your session
              </div>
              <p>
                Use synthetic data only. Starting a session sends test signals to the configured research server. Do not upload a personal recording.
                <br /><br />
                If the operator enables Firebase, it receives pseudonymous summaries. Raw samples stay on the research server.
              </p>
            </div>

            <div className="consent-features">
              {[
                { icon: <Cpu />, title: 'AF screen', text: '30-second strips with a signal quality check' },
                { icon: <Zap />, title: 'Signal sources', text: 'The server lists available inputs' },
                { icon: <Activity />, title: 'FHIR R4', text: 'Preliminary DiagnosticReport, not ABDM-validated' },
                { icon: <Shield />, title: 'Local-first', text: 'The configured server runs the analysis' },
              ].map(f => (
                <div
                  key={f.title}
                  className="consent-feature"
                >
                  <span className="consent-feature-icon">{f.icon}</span>
                  <div className="consent-feature-text">
                    <strong>{f.title}</strong>{f.text}
                  </div>
                </div>
              ))}
            </div>

            <button
              className="consent-btn"
              id="consent-btn"
              aria-label="I agree to start monitoring"
              onClick={() => setConsentGiven(true)}
            >
              I agree to start monitoring
            </button>
            <p className="consent-disclaimer">
              Research prototype. Not a medical device. Not audited or certified under DPDP Act 2023, ABDM or ISO 27001.
            </p>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <div className="app-wrapper">

        <header
          className="app-header anim"
        >
          <div className="header-left">
            <div
              className="logo-bg"
            >
              <Activity size={22} color="var(--cyan)" />
            </div>
            <div className="header-title-group">
              <span className="header-title">PULSEAI</span>
              <span className="header-sub">Single-lead AF screen · research prototype</span>
            </div>
          </div>

          <div className="header-center">
            <span className="badge badge-violet" style={{ fontFamily: "'JetBrains Mono', monospace" }}>
              {timeStr}
            </span>
          </div>

          <div className="header-right">
             <div className="source-selector-wrap">
              <Wifi size={14} color="var(--violet)" />
              <select
                value={dataSource}
                onChange={(e) => handleSourceChange(e.target.value)}
                className="source-dropdown"
                disabled={sourceBusy || !availableSources?.length}
                aria-label="Signal source"
                aria-describedby="source-state"
              >
                {Array.from(new Set([...(availableSources ?? []), dataSource])).map(source => (
                  <option key={source} value={source} disabled={!availableSources?.includes(source)}>
                    {({ IDLE: 'Idle', SERIAL: 'Serial', HTTP: 'Remote', MQTT: 'MQTT', RECORDED_REAL: 'Dataset', REPLAY: 'Public recording', WIRELESS: 'Bridge', SOCKET: 'Socket', SIMULATION: 'Simulation' } as Record<string, string>)[source] ?? source}
                  </option>
                ))}
              </select>
            </div>

            <>
              <span
                key={connectionState}
                className={`badge ${connectionState === 'connected' ? 'badge-cyan' : connectionState === 'connecting' ? 'badge-amber' : 'badge-rose'}`}
              >
                {connectionState === 'connected' ? <>Server connection: <span>LIVE</span></> : connectionState === 'connecting' ? 'Connecting' : 'Offline'}
              </span>
            </>

            <span role="status" className={`badge ${leadsOff || ['silent', 'disconnected'].includes(usbState) ? 'badge-rose' : 'badge-amber'}`}>
              {usbLabels[usbState] || (leadsOff ? 'Leads Off' : 'Device status unverified')}
            </span>
          </div>
        </header>

        <div className="workstation-notice">
          <button type="button" onClick={endViewing} aria-describedby="end-scope">End viewing</button>
          <p id="end-scope">Clears this tab and disconnects it. Server acquisition may continue. Saved records remain.</p>
          <p><strong>Research prototype · clinician review required.</strong> Not a medical device. Not for emergencies.</p>
          <p>Privacy: ECG goes to the configured backend. Pseudonymous summaries may go to Firebase if configured; raw ECG is never sent there.</p>
          <p>Uploads: {uploadEnabled ? 'enabled · synthetic files only · digest and summary retained in server audit' : 'unavailable · disabled or server not verified'}.</p>
          <p id="source-state">{availableSources === null
            ? 'Source configuration unavailable. Server connection does not verify hardware or sample delivery.'
            : `Configured sources: ${availableSources.join(', ') || 'none'}. Unconfigured sources are disabled. Hardware status is unverified.`}</p>
          {sourceError && <p role="alert" className="source-error">{sourceError}</p>}
        </div>

        <div className="main-grid">
          <div className="left-col">
            <div
              className="glass anim anim-d1"
              style={{ padding: '16px 22px' }}
            >
              <div className="patient-card" style={{ padding: 0, border: 'none', background: 'none', margin: 0 }}>
                {dataSource === 'REPLAY' && replay?.record ? (
                  <>
                    <div className="patient-avatar">PN</div>
                    <div className="patient-info">
                      <div className="patient-name" data-testid="replay-record">Public recording {replay.record}</div>
                      <div className="patient-meta">PhysioNet/CinC 2017 · hand-held single lead · {replay.seconds ?? 30} s</div>
                      <div className="patient-abha">Dataset label: {LABEL_SHORT[replay.label || ''] || replay.label} · replayed at {replay.speed}× speed</div>
                    </div>
                  </>
                ) : (
                  <>
                    <div className="patient-info">
                      <div className="patient-name">Research session</div>
                      <div className="patient-meta">No participant identity loaded</div>
                      <div className="patient-abha">ABHA: not linked · Source data only</div>
                    </div>
                  </>
                )}
                <div className="risk-tier">
                  <span className="risk-label">Screen result</span>
                  <span data-testid="result-chip" className={`badge ${isAnomaly ? 'badge-rose' : 'badge-amber'}`}>
                    {resultChip}
                  </span>
                </div>
              </div>
            </div>

            <div
              className={`glass anim anim-d2 ecg-panel ${isAnomaly ? 'alert-active' : ''}`}
            >
              <div className="panel-header">
                <div className="panel-title-group">
                  <div className="panel-title">ECG research strip</div>
                  <div className="panel-title-big">Source: {dataSource} · {sampleRate === null ? 'sample rate unknown' : `${sampleRate} Hz`}</div>
                </div>
                <span className="panel-chip">{resultChip}</span>
              </div>

              <div className="chart-container" style={{ position: 'relative' }}>
                <Line data={chartData} options={chartOptions} role="img" aria-label="ECG strip in source units, auto-scaled" />
                {ecgData.length === 0 && <p className="chart-empty">{usbState === 'silent' || usbState === 'disconnected'
                  ? 'Waiting for fresh USB samples. Check the cable and device profile.'
                  : 'No ECG samples received'}</p>}

              </div>

              <div className="dt-overlay">
                <div className="dt-info">
                  <span className="dt-label">Strip status</span>
                  <span className="dt-sub">{isAnomaly ? 'Irregular, possible AF' : isRegular ? 'Regular rhythm, no sign of AF' : category ? 'Not classified' : 'Waiting for a full strip'}</span>
                </div>
                <div style={{ marginLeft: 'auto', textAlign: 'right' }}>
                  <div
                    key={heartRate}
                    style={{ fontFamily: "'JetBrains Mono', monospace", fontSize: '1.8rem', fontWeight: 800 }}
                  >
                    {typeof heartRate === 'number' ? Math.round(heartRate) : '—'}
                  </div>
                  <div style={{ fontSize: '0.6rem', color: 'var(--text-3)' }}>BPM</div>
                </div>
              </div>

              <div className="stat-cards">
                <div className="stat-card cyan">
                  <div className="stat-label">AF score (uncalibrated, not a probability)</div>
                  <div className="stat-value cyan">
                    {typeof confidence === 'number' ? confidence.toFixed(2) : '—'}
                  </div>
                </div>
                <div className="stat-card violet">
                  <div className="stat-label">Score source</div>
                  <div className="stat-value violet" style={{ fontSize: '0.9rem' }} title="logistic_rr_features = AF score from RR-interval and P-wave-region features (thresholds fixed on CinC 2017); rule = no score. Not a calibrated probability.">
                    {scoreSourceLabel}
                  </div>
                </div>
                <div className="stat-card emerald">
                  <div className="stat-label">Quality</div>
                  <div className="stat-value emerald" style={{ fontSize: '0.9rem', textTransform: 'uppercase' }}>{signalQuality}</div>
                </div>
              </div>
            </div>

            {catalogue && catalogue.records.length > 0 && (
              <div
                className="glass anim replay-panel"
                data-testid="replay-panel"
              >
                <div className="panel-header">
                  <div className="panel-title-group">
                    <div className="panel-title">Replay a public recording (offline)</div>
                    <div className="panel-title-big">Same live pipeline as the sensor</div>
                  </div>
                  <select className="source-dropdown" aria-label="Replay speed" value={replaySpeed}
                          onChange={(e) => setReplaySpeed(Number(e.target.value))}>
                    <option value={1}>1× speed</option>
                    <option value={2}>2× speed</option>
                    <option value={4}>4× speed</option>
                  </select>
                </div>
                <div className="replay-grid">
                  {catalogue.records.map(r => (
                    <button key={r.name} className={`replay-btn ${replay?.record === r.name ? 'active' : ''}`}
                            data-record={r.name} onClick={() => startReplay(r.name)}
                            title={`${r.name}: dataset label ${r.label_text}`}>
                      <span className="replay-name">{r.name}</span>
                      <span className="replay-label">{LABEL_SHORT[r.label] || r.label}</span>
                    </button>
                  ))}
                </div>
                {replayError && <p role="alert" className="source-error">{replayError}</p>}
                <div className="replay-status" data-testid="replay-status" aria-live="polite">
                  {!replay?.record ? 'Pick a recording. Its 30 s strip streams into the live view and is analysed when the strip is full.'
                    : !replayDone ? `Replaying ${replay.record} (dataset label: ${LABEL_SHORT[replay.label || ''] || replay.label})…`
                    : <>Dataset label <strong>{LABEL_SHORT[replay.label || ''] || replay.label}</strong> · screen <strong>{resultChip}</strong> · <span data-testid="replay-verdict" className={replayVerdict === 'agrees' || replayVerdict === 'not called AF' ? 'verdict-ok' : 'verdict-warn'}>{replayVerdict}</span></>}
                </div>
                <p className="replay-note">
                  {catalogue.source}. {catalogue.licence}. {catalogue.caveat}
                </p>
              </div>
            )}
            {uploadEnabled && <UploadCard key={windowKey} signal={session.signal} />}
          </div>

          <div className="right-col">
            <div
              className={`glass anim anim-d3 ${isAnomaly ? 'alert-active' : ''}`}
            >
              <div className="panel-header">
                <div className="panel-title-group">
                  <div className="panel-title">Triage Engine</div>
                  <div className="panel-title-big">Strip result</div>
                </div>
              </div>

              <Decision lastPrediction={lastPrediction} />
            </div>

            <div
              className="glass anim anim-d5 fhir-panel"
              style={{ flex: 1 }}
            >
              <div className="panel-header">
                <div className="panel-title-group">
                  <div className="panel-title">FHIR DiagnosticReport</div>
                  <div className="panel-title-big">HL7 R4 Output</div>
                </div>
                <div className="live-pill">
                  <span className="pulse-dot" />
                  Preliminary
                </div>
              </div>
              <pre className="fhir-log" ref={fhirRef} />
            </div>
          </div>
        </div>

        <footer
          className="app-footer anim anim-d6"
        >
          PulseAI · research prototype, not a medical device · configured backend · source units are not calibrated
        </footer>

      </div>
    </div>
  );
}

export default App;
