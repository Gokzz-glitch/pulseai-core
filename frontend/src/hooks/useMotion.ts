import { useCallback, useEffect, useState } from 'react';

const QUERY = '(prefers-reduced-motion: reduce)';

/**
 * Motion is allowed only when the OS does not ask for reduced motion AND the user has not paused it
 * (WCAG 2.2.2: background animation that runs more than 5 s needs a pause control).
 */
export function useMotion(): { allowed: boolean; prefersReduced: boolean; paused: boolean; toggle: () => void } {
  const [prefersReduced, setPrefersReduced] = useState(() => (typeof window !== 'undefined' && window.matchMedia?.(QUERY).matches) || false);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const mq = window.matchMedia?.(QUERY);
    if (!mq) return;
    const on = (e: MediaQueryListEvent) => setPrefersReduced(e.matches);
    mq.addEventListener?.('change', on);
    return () => mq.removeEventListener?.('change', on);
  }, []);

  const allowed = !prefersReduced && !paused;
  useEffect(() => {
    document.documentElement.dataset.motion = allowed ? 'on' : 'off';
  }, [allowed]);

  const toggle = useCallback(() => setPaused((p) => !p), []);
  return { allowed, prefersReduced, paused, toggle };
}
