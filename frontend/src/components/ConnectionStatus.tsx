import type { SocketState } from '../api';
import { connectionView } from '../lib/connection';
import { agoText } from '../lib/time';

export interface ConnectionStatusProps { socket: SocketState; backendUp: boolean; lastUpdatedAt: number | null; now: number }

/** The status sentence is a polite live region; the ticking "N s ago" and countdown are deliberately outside it. */
export default function ConnectionStatus({ socket, backendUp, lastUpdatedAt, now }: ConnectionStatusProps) {
  const v = connectionView(socket, backendUp, lastUpdatedAt, now);
  const retryIn = socket.status === 'reconnecting' && socket.retryAt ? Math.max(0, Math.ceil((socket.retryAt - now) / 1000)) : null;
  return (
    <div className={`conn conn-${v.kind}`} data-testid="connection-status" data-kind={v.kind}>
      <span className="conn-label" role="status" aria-live="polite" aria-atomic="true">
        <span className="conn-mark" aria-hidden="true">{v.kind === 'live' ? '●' : v.kind === 'connecting' ? '◌' : '▲'}</span> {v.label}
      </span>
      <span className="conn-age" data-testid="last-updated">
        Last updated {agoText(lastUpdatedAt, now)}
        {retryIn !== null && ` · retry in ${retryIn} s (attempt ${socket.attempt})`}
      </span>
    </div>
  );
}
