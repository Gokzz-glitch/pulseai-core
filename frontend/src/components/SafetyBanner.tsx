import { SAFETY_BANNER } from '../lib/wording';

/** Shown on every screen, before sign-in as well. Not dismissible. */
export default function SafetyBanner() {
  return (
    <section className="safety-banner" aria-labelledby="safety-banner-title" data-testid="safety-banner">
      <p id="safety-banner-title" className="safety-banner-title">{SAFETY_BANNER.heading}</p>
      {SAFETY_BANNER.lines.map((l) => <p key={l} className="safety-banner-line">{l}</p>)}
    </section>
  );
}
