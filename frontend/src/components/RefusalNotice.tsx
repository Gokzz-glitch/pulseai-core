import type { Refusal } from '../api';
import { REFUSAL_ADVICE, REFUSAL_COPY, REFUSAL_FALLBACK } from '../lib/wording';

/**
 * A refusal is not a rhythm result: no category, no score, no heart rate, no colour-coded verdict.
 * The server's `detail` text is shown as given.
 */
export default function RefusalNotice({ refusal, headingRef }: { refusal: Refusal; headingRef?: React.Ref<HTMLHeadingElement> }) {
  const copy = REFUSAL_COPY[refusal.reason] ?? REFUSAL_FALLBACK;
  return (
    <div className="refusal" role="status" data-testid="refusal">
      <h3 className="refusal-title" tabIndex={-1} ref={headingRef}>{copy.title}</h3>
      <p>{copy.body}</p>
      {refusal.detail && <p className="refusal-detail">{refusal.detail}</p>}
      <p>{REFUSAL_ADVICE}</p>
    </div>
  );
}
