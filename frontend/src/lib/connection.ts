import { STALE_AFTER_MS, type SocketState } from '../api';

export type ConnKind = 'backend_down' | 'connecting' | 'disconnected' | 'stale' | 'live';

export interface ConnView {
  kind: ConnKind;
  /** Text for the polite status region. Changes only when the state changes, never every second. */
  label: string;
  /** True when the ECG data on screen is recent enough to be called live. */
  fresh: boolean;
  /** Short reason printed over a dimmed trace. */
  overlay: string;
}

export function connectionView(socket: SocketState, backendUp: boolean, lastUpdatedAt: number | null, now: number, staleAfterMs = STALE_AFTER_MS): ConnView {
  const recent = lastUpdatedAt !== null && now - lastUpdatedAt <= staleAfterMs;
  const fresh = backendUp && recent;
  if (!backendUp) {
    return { kind: 'backend_down', fresh, overlay: 'Backend unreachable', label: 'Backend unreachable. The screen shows the last data received and cannot update.' };
  }
  if (socket.status === 'reconnecting' || socket.status === 'auth_failed' || socket.status === 'stopped') {
    return { kind: 'disconnected', fresh, overlay: fresh ? '' : 'Stream disconnected', label: 'Live stream disconnected. Reconnecting automatically; new results may be delayed.' };
  }
  if (socket.status !== 'live') {
    return { kind: 'connecting', fresh, overlay: fresh ? '' : 'Connecting', label: 'Connecting to the live stream.' };
  }
  if (!recent) {
    return { kind: 'stale', fresh, overlay: 'No new data', label: `Connected, but no new ECG data for more than ${Math.round(staleAfterMs / 1000)} s. The signal may have stopped.` };
  }
  return { kind: 'live', fresh, overlay: '', label: 'Live: receiving ECG data.' };
}
