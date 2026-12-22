// Replay demo (ADR-0002): public PhysioNet/CinC 2017 recordings pushed through the live pipeline.

export const LABEL_SHORT: Record<string, string> = { N: 'Normal', A: 'AF', O: 'Other rhythm', '~': 'Noisy' };

/**
 * What the screen output means against the dataset label. "Other rhythm" and "noisy" have no matching
 * screen output: inconclusive or poor recording is the safe answer.
 */
export function agreement(label?: string, category?: string): string {
  if (!label || !category) return '';
  if (label === 'A') return category === 'POSSIBLE_AF' ? 'agrees' : 'AF not flagged';
  if (label === 'N') return category === 'REGULAR_NO_AF' ? 'agrees' : category === 'POSSIBLE_AF' ? 'false flag' : 'not classified';
  return category === 'POSSIBLE_AF' ? 'flagged for review' : 'not called AF';
}

export const isGoodVerdict = (v: string): boolean => v === 'agrees' || v === 'not called AF';
