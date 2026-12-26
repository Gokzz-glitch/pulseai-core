import { useLayoutEffect, useRef } from 'react';

/**
 * Moves focus to a heading when a step appears, so keyboard and screen-reader users start at the new content.
 * A layout effect, because useEffect runs in a later task: the step's fields could already be used by then, and the
 * heading took the focus away from whoever was typing. The typed text was lost.
 * On the development server StrictMode runs the effect a second time, later, so there it can still happen.
 */
export function useFocusOnMount<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  useLayoutEffect(() => { ref.current?.focus(); }, []);
  return ref;
}
