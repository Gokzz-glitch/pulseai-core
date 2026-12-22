import { Activity } from 'lucide-react';
import { STATUS_LINE } from '../lib/wording';

export interface AppHeaderProps {
  user?: { username: string; role: string } | null;
  motion: { allowed: boolean; prefersReduced: boolean; toggle: () => void };
  onSignOut?: () => void;
  onEndSession?: () => void;
}

export default function AppHeader({ user, motion, onSignOut, onEndSession }: AppHeaderProps) {
  return (
    <header className="app-header">
      <div className="header-left">
        <div className="logo-bg" aria-hidden="true"><Activity size={22} color="var(--cyan)" /></div>
        <div className="header-title-group">
          <h1 className="header-title">PulseAI</h1>
          <p className="header-sub">Single-lead AF spot-check · {STATUS_LINE}</p>
        </div>
      </div>
      <div className="header-right">
        {user && <span className="badge badge-violet" data-testid="user-badge">{user.username} · {user.role}</span>}
        <button type="button" className="btn btn-small" aria-pressed={!motion.allowed} onClick={motion.toggle} disabled={motion.prefersReduced}
                title={motion.prefersReduced ? 'Your system asks for reduced motion, so animation is already off.' : undefined}>
          Pause animation
        </button>
        {onEndSession && <button type="button" className="btn btn-small" onClick={onEndSession}>End session and withdraw consent</button>}
        {onSignOut && <button type="button" className="btn btn-small" onClick={onSignOut}>Sign out</button>}
      </div>
    </header>
  );
}
