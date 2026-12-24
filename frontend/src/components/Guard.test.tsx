import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createApi } from '../api';
import App from '../App';
import { fakeFetch } from '../test/fakes';
import EcgChart from './EcgChart';
import Guard, { PageError } from './Guard';

const broken = (what: string) => { throw new Error(what); };
// What @react-three/fiber does in a browser without WebGL.
vi.mock('./Decor', () => ({ default: () => broken('Error creating WebGL context.') }));
vi.mock('./EcgCanvas', () => ({ default: () => broken('no canvas') }));

describe('Guard', () => {
  // React reports every caught error on the console.
  beforeEach(() => { vi.spyOn(console, 'error').mockImplementation(() => {}); });
  afterEach(() => { vi.restoreAllMocks(); });

  it('a browser without WebGL still gets the sign-in screen', async () => {
    // No matchMedia in jsdom: motion is on, as for most users. The tests in flow.test.tsx run with it off.
    const f = fakeFetch({ 'GET /api/health': { body: { status: 'ok', auth_required: true } } });
    render(<App api={createApi({ baseUrl: 'http://api.test', fetchImpl: f.fetch })} />);
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeTruthy();
    await vi.waitFor(() => expect(console.error).toHaveBeenCalled());   // the decoration has failed by now
    expect(screen.getByLabelText('Password')).toBeTruthy();
  });

  it('a trace that cannot be drawn says so instead of leaving an empty box', async () => {
    render(<EcgChart ecg={[1, 2, 3]} review={false} fresh source="REPLAY" leadsOff={false} motion={false} />);
    expect((await screen.findByRole('alert')).textContent).toContain('ECG trace could not be drawn');
    expect(screen.queryByTestId('ecg-chart')).toBeNull();
  });

  it('the last resort tells the user to reload', () => {
    const Broken = () => broken('anything');
    render(<Guard fallback={<PageError />}><Broken /></Guard>);
    expect(screen.getByRole('alert').textContent).toContain('This page stopped working');
    expect(screen.getByRole('button', { name: 'Reload the page' })).toBeTruthy();
  });
});
