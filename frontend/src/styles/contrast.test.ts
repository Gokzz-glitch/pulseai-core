import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const read = (rel: string) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8');
const indexCss = read('../index.css');
const uiCss = read('./ui.css');

// WCAG 2.2 contrast (SC 1.4.3 text 4.5:1, SC 1.4.11 non-text 3:1), computed from the actual CSS tokens.
// Limits: surfaces are composited over the page colour only. The decorative 3D background that sits behind the
// semi-transparent panels cannot be measured here; that needs a real browser (see frontend/README.md).

type RGB = [number, number, number];
type RGBA = [number, number, number, number];

function parseColour(v: string): RGBA | null {
  const s = v.trim();
  let m = /^#([0-9a-f]{6})$/i.exec(s);
  if (m) { const n = parseInt(m[1], 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255, 1]; }
  m = /^#([0-9a-f]{3})$/i.exec(s);
  if (m) { const [r, g, b] = m[1].split('').map((c) => parseInt(c + c, 16)); return [r, g, b, 1]; }
  m = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([\d.]+)\s*)?\)$/i.exec(s);
  if (m) return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
  return null;
}

const tokens = new Map<string, RGBA>();
for (const css of [indexCss, uiCss]) {
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, '');
  for (const m of clean.matchAll(/--([a-z0-9-]+)\s*:\s*([^;]+);/gi)) {
    const c = parseColour(m[2]);
    if (c) tokens.set(m[1], c);
  }
}
const tok = (name: string): RGBA => {
  const c = tokens.get(name);
  if (!c) throw new Error(`CSS token --${name} not found or not a plain colour`);
  return c;
};
const over = (fg: RGBA, bg: RGB): RGB => [0, 1, 2].map((i) => Math.round(fg[i] * fg[3] + bg[i] * (1 - fg[3]))) as RGB;
const lin = (c: number) => { const s = c / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; };
const lum = ([r, g, b]: RGB) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
export const ratio = (a: RGB, b: RGB) => { const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };
const hex = (s: string): RGB => parseColour(s)!.slice(0, 3) as RGB;

const page = tok('bg').slice(0, 3) as RGB;
const surfaces: Record<string, RGB> = {
  bg: page,
  'bg-2': over(tok('bg-2'), page),
  surface: over(tok('surface'), page),
  'surface-2': over(tok('surface-2'), page),
};
const base = surfaces['surface-2'];
const tints: Record<string, RGB> = {
  'amber-dim (safety banner)': over(tok('amber-dim'), page),
  'rose-dim (error summary)': over(tok('rose-dim'), base),
  'violet-dim (notice, refusal)': over(tok('violet-dim'), base),
  'cyan-dim': over(tok('cyan-dim'), base),
  'emerald-dim': over(tok('emerald-dim'), base),
  'disabled button (white 6 %)': over([255, 255, 255, 0.06], base),
  'result note (white 5 %)': over([255, 255, 255, 0.05], base),
};
const allBackgrounds = { ...surfaces, ...tints };

describe('colour contrast of the tokens in index.css and ui.css', () => {
  it('reads the tokens it needs', () => {
    for (const n of ['bg', 'bg-2', 'surface', 'surface-2', 'text', 'text-2', 'text-3', 'amber', 'cyan', 'violet', 'emerald', 'rose', 'focus']) {
      expect(tokens.has(n), `--${n}`).toBe(true);
    }
  });

  it('ratio() reproduces the WCAG reference values', () => {
    expect(ratio([0, 0, 0], [255, 255, 255])).toBeCloseTo(21, 5);
    expect(ratio([119, 119, 119], [255, 255, 255])).toBeCloseTo(4.48, 2); // #777 on white is the textbook "just fails"
  });

  it('every text colour reaches 4.5:1 on every surface and tint it is used on', () => {
    const text: Record<string, RGB> = {
      text: tok('text').slice(0, 3) as RGB, 'text-2': tok('text-2').slice(0, 3) as RGB, 'text-3': tok('text-3').slice(0, 3) as RGB,
      amber: tok('amber').slice(0, 3) as RGB, cyan: tok('cyan').slice(0, 3) as RGB, violet: tok('violet').slice(0, 3) as RGB,
      emerald: tok('emerald').slice(0, 3) as RGB, 'field-error #ff8da1': hex('#ff8da1'),
    };
    const failures: string[] = [];
    for (const [tn, tc] of Object.entries(text)) {
      for (const [bn, bc] of Object.entries(allBackgrounds)) {
        const r = ratio(tc, bc);
        if (r < 4.5) failures.push(`${tn} on ${bn}: ${r.toFixed(2)}`);
      }
    }
    // Rose is used as text only for the leads-off badge (on the panel surface or its own rose tint), not on the other tints.
    const rose = tok('rose').slice(0, 3) as RGB;
    for (const bn of [...Object.keys(surfaces), 'rose-dim (error summary)']) {
      const r = ratio(rose, allBackgrounds[bn]);
      if (r < 4.5) failures.push(`rose on ${bn}: ${r.toFixed(2)}`);
    }
    expect(failures).toEqual([]);
  });

  it('button colours reach 4.5:1', () => {
    expect(ratio(hex('#021010'), hex('#00c9ae'))).toBeGreaterThanOrEqual(4.5);
    expect(ratio(hex('#021010'), hex('#00e0c2'))).toBeGreaterThanOrEqual(4.5);
    expect(ratio(hex('#020510'), hex('#ffffff'))).toBeGreaterThanOrEqual(4.5); // skip link
    expect(ratio(tok('text-2').slice(0, 3) as RGB, allBackgrounds['disabled button (white 6 %)'])).toBeGreaterThanOrEqual(4.5);
  });

  it('the focus ring reaches 3:1 against the page and the panels (SC 1.4.11)', () => {
    const f = tok('focus').slice(0, 3) as RGB;
    for (const bg of [surfaces.bg, surfaces['bg-2'], surfaces.surface, surfaces['surface-2']]) expect(ratio(f, bg)).toBeGreaterThanOrEqual(3);
  });
});
