import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { useFocusOnMount } from './useFocusOnMount';

function Step() {
  const headingRef = useFocusOnMount<HTMLHeadingElement>();
  return <section><h2 tabIndex={-1} ref={headingRef}>Step</h2><input aria-label="Age" /></section>;
}

// Testing Library wraps render() in act(), which runs every effect before the test goes on and so hides when focus
// really moves. These tests render the way the page does.
const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
let actBefore: boolean | undefined;
let host: HTMLElement;
let root: Root;
beforeEach(() => {
  actBefore = env.IS_REACT_ACT_ENVIRONMENT;
  env.IS_REACT_ACT_ENVIRONMENT = false;
  host = document.body.appendChild(document.createElement('div'));
  root = createRoot(host);
});
afterEach(() => { root.unmount(); host.remove(); env.IS_REACT_ACT_ENVIRONMENT = actBefore; });

/** Shows the step and calls back at the first moment that its field is on the page, before any other task runs. */
const showStep = (onField: (field: HTMLInputElement) => void) => new Promise<void>((resolve) => {
  new MutationObserver((_, observer) => {
    const field = host.querySelector('input');
    if (!field) return;
    observer.disconnect();
    onField(field);
    resolve();
  }).observe(host, { childList: true, subtree: true });
  root.render(<Step />);
});

it('the heading has the focus as soon as the step is on the page', async () => {
  let focused: Element | null = null;
  await showStep(() => { focused = document.activeElement; });
  expect(focused).toBe(host.querySelector('h2'));
});

it('does not take the focus back from a field that is used at once', async () => {
  let field: HTMLInputElement | undefined;
  await showStep((f) => { field = f; f.focus(); });
  await new Promise((r) => setTimeout(r, 50)); // time for anything that React still had to do
  expect(document.activeElement).toBe(field);
});
