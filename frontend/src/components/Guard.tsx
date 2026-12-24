import { Component, type ReactNode } from 'react';

/**
 * Keeps a failure inside: React takes the whole page down when any part of it throws, so without this a
 * decoration that needs WebGL left an empty page on every PC without it (old graphics drivers, remote desktops).
 * It also catches a part that no longer loads because the dashboard was updated while the page was open.
 */
export default class Guard extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? this.props.fallback : this.props.children; }
}

/** The last resort, around the whole page (main.tsx). */
export function PageError() {
  return (
    <main className="app-wrapper">
      <section className="step-card" role="alert">
        <h1 className="step-title">This page stopped working</h1>
        <p className="step-lead">Nothing on it is up to date any more. Reload it to continue: consent and the person&apos;s details are asked again.</p>
        <button type="button" className="btn" onClick={() => window.location.reload()}>Reload the page</button>
      </section>
    </main>
  );
}
