import { useEffect, useRef } from 'react';

/** Moves focus to a heading when a step appears, so keyboard and screen-reader users start at the new content. */
export function useFocusOnMount<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  useEffect(() => { ref.current?.focus(); }, []);
  return ref;
}
