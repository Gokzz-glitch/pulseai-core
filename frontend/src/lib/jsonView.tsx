import type { ReactNode } from 'react';

const TOKEN = /("(?:\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g;

/** Pretty JSON as React nodes (no innerHTML, so nothing from the backend is ever parsed as markup). */
export function jsonNodes(value: unknown): ReactNode[] {
  const text = JSON.stringify(value, null, 2) ?? '';
  const out: ReactNode[] = [];
  let last = 0;
  let i = 0;
  for (const m of text.matchAll(TOKEN)) {
    const at = m.index ?? 0;
    if (at > last) out.push(text.slice(last, at));
    const tok = m[0];
    const cls = tok.startsWith('"') ? (m[2] ? 'fhir-key' : 'fhir-string') : /^(true|false)$/.test(tok) ? 'fhir-bool' : tok === 'null' ? 'fhir-null' : 'fhir-number';
    out.push(<span key={i++} className={cls}>{tok}</span>);
    last = at + tok.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
