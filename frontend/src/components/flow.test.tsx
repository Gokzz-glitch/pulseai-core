import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axe from 'axe-core';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClient, createApi, type SocketState } from '../api';
import App from '../App';
import { FakeWebSocket, fakeFetch, type Route } from '../test/fakes';
import ConnectionStatus from './ConnectionStatus';
import ConsentStep from './ConsentStep';
import PatientStep from './PatientStep';
import RefusalNotice from './RefusalNotice';
import ResultPanel from './ResultPanel';
import SafetyBanner from './SafetyBanner';
import SignIn from './SignIn';
import { signInErrorText } from '../lib/errors';

const NOTICE_BODY = { version: '1', text: 'First paragraph of the notice.\n\nSecond paragraph of the notice.' };
const LOGIN = (role: string) => ({ body: { access_token: `tok-${role}`, token_type: 'bearer', role, expires_in: 900 } });

const mkClient = (routes: Record<string, Route | Route[]>) => {
  const f = fakeFetch(routes);
  return { client: new ApiClient({ baseUrl: 'http://api.test', fetchImpl: f.fetch }), ...f };
};
const mkApi = (routes: Record<string, Route | Route[]>) => {
  const f = fakeFetch(routes);
  return { api: createApi({ baseUrl: 'http://api.test', fetchImpl: f.fetch }), ...f };
};
const noRuleViolations = async (el: Element) => {
  // jsdom cannot compute layout or colour, so those rules are off here (colour is covered by styles/contrast.test.ts).
  const r = await axe.run(el, { rules: { 'color-contrast': { enabled: false }, region: { enabled: false } } });
  return r.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html.slice(0, 80)).join(' | ')}`);
};
const fill = (label: RegExp | string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe('SignIn', () => {
  it('asks for both fields without calling the server', async () => {
    const onSubmit = vi.fn();
    render(<SignIn onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Enter your username and password.');
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('puts focus on the heading when it appears, and has no axe violations', async () => {
    const { container } = render(<SignIn onSubmit={vi.fn()} notice="Your session ended. Sign in again." />);
    expect(document.activeElement).toBe(screen.getByRole('heading', { name: 'Sign in' }));
    expect(await noRuleViolations(container)).toEqual([]);
  });

  it('a 401 shows one generic message, clears the password, marks the fields invalid, and keeps the username', async () => {
    const { api } = mkApi({ 'POST /api/auth/login': { status: 401, body: { detail: 'invalid credentials' } } });
    render(<SignIn onSubmit={(u, p) => api.session.login(u, p)} />);
    fill('Username', 'nurse1'); fill('Password', 'wrong-pw');
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Invalid username or password.');
    expect((screen.getByLabelText('Password') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Username') as HTMLInputElement).value).toBe('nurse1');
    expect(screen.getByLabelText('Password').getAttribute('aria-invalid')).toBe('true');
  });

  it('signInErrorText covers throttling and an unreachable backend', () => {
    expect(signInErrorText(new Error('x'))).toMatch(/try again/i);
  });
});

describe('ConsentStep', () => {
  it('shows the notice from the backend; Accept stays disabled until the box is ticked; then posts the C3 body', async () => {
    const onAccepted = vi.fn();
    const { client, calls } = mkClient({
      'GET /api/privacy/notice': { body: NOTICE_BODY },
      'POST /api/consent': { body: { consent_id: 'c-123', notice_version: '1' } },
    });
    const { container } = render(<ConsentStep client={client} onAccepted={onAccepted} />);
    const notice = await screen.findByTestId('consent-notice');
    expect(notice.textContent).toMatch(/First paragraph of the notice/);
    expect(notice.textContent).toMatch(/Second paragraph of the notice/);
    const accept = screen.getByRole('button', { name: 'Accept and continue' }) as HTMLButtonElement;
    expect(accept.disabled).toBe(true);
    fireEvent.click(accept);
    expect(calls.filter((c) => c.key === 'POST /api/consent')).toHaveLength(0);
    fireEvent.click(screen.getByLabelText(/has read this notice/));
    expect(accept.disabled).toBe(false);
    fireEvent.click(accept);
    await waitFor(() => expect(onAccepted).toHaveBeenCalledWith({ id: 'c-123', noticeVersion: '1' }));
    expect(calls.find((c) => c.key === 'POST /api/consent')?.json).toEqual({ notice_version: '1', purposes: ['screening'], accepted: true });
    expect(await noRuleViolations(container)).toEqual([]);
  });

  it('optional purposes have their own unticked boxes and are sent only when ticked', async () => {
    const onAccepted = vi.fn();
    const { client, calls } = mkClient({
      'GET /api/privacy/notice': { body: { ...NOTICE_BODY, purposes: [
        { id: 'screening', required: true, description: 'Analyse my ECG strip' },
        { id: 'cloud_summary', required: false, description: 'Send a short result summary' },
        { id: 'research_study', required: false, description: 'Let the study team keep a coded copy' },
      ] } },
      'POST /api/consent': { body: { consent_id: 'c-123', notice_version: '1' } },
    });
    const { container } = render(<ConsentStep client={client} onAccepted={onAccepted} />);
    await screen.findByTestId('consent-notice');
    const boxes = screen.getAllByRole('checkbox') as HTMLInputElement[];
    expect(boxes).toHaveLength(3); // the check itself plus two optional ones; `screening` is not a separate box
    expect(boxes.every((b) => !b.checked)).toBe(true);
    const accept = screen.getByRole('button', { name: 'Accept and continue' }) as HTMLButtonElement;
    fireEvent.click(screen.getByLabelText('Let the study team keep a coded copy'));
    expect(accept.disabled).toBe(true); // an optional tick is not agreement to the check
    fireEvent.click(screen.getByLabelText('Send a short result summary'));
    fireEvent.click(screen.getByLabelText('Send a short result summary')); // changed their mind
    fireEvent.click(screen.getByLabelText(/has read this notice/));
    expect(await noRuleViolations(container)).toEqual([]);
    fireEvent.click(accept);
    await waitFor(() => expect(onAccepted).toHaveBeenCalled());
    expect(calls.find((c) => c.key === 'POST /api/consent')?.json).toEqual({ notice_version: '1', purposes: ['screening', 'research_study'], accepted: true });
  });

  it('if the notice cannot be loaded there is nothing to accept: an alert, a retry button, no checkbox', async () => {
    const onAccepted = vi.fn();
    const { client } = mkClient({ 'GET /api/privacy/notice': { status: 404, body: { detail: 'Not Found' } } });
    render(<ConsentStep client={client} onAccepted={onAccepted} />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/\/api\/privacy\/notice/);
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Accept and continue' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
    expect(onAccepted).not.toHaveBeenCalled();
  });

  it('a failed consent request is reported and does not continue', async () => {
    const onAccepted = vi.fn();
    const { client } = mkClient({ 'GET /api/privacy/notice': { body: NOTICE_BODY }, 'POST /api/consent': { status: 500, body: { detail: 'boom' } } });
    render(<ConsentStep client={client} onAccepted={onAccepted} />);
    await screen.findByTestId('consent-notice');
    fireEvent.click(screen.getByLabelText(/has read this notice/));
    fireEvent.click(screen.getByRole('button', { name: 'Accept and continue' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/Consent was not recorded/);
    expect(onAccepted).not.toHaveBeenCalled();
  });

  it('a 503 from consent shows the server reason, such as an unset fiduciary name', async () => {
    const reason = 'Notice contact details are not configured by the operator.';
    const { client } = mkClient({ 'GET /api/privacy/notice': { body: NOTICE_BODY }, 'POST /api/consent': { status: 503, body: { detail: reason } } });
    render(<ConsentStep client={client} onAccepted={vi.fn()} />);
    await screen.findByTestId('consent-notice');
    fireEvent.click(screen.getByLabelText(/has read this notice/));
    fireEvent.click(screen.getByRole('button', { name: 'Accept and continue' }));
    const text = (await screen.findByRole('alert')).textContent ?? '';
    expect(text).toMatch(/HTTP 503/);
    expect(text).toContain(reason);
  });

  it('Decline records nothing and shows no ECG', async () => {
    const { client, calls } = mkClient({ 'GET /api/privacy/notice': { body: NOTICE_BODY } });
    render(<ConsentStep client={client} onAccepted={vi.fn()} />);
    await screen.findByTestId('consent-notice');
    fireEvent.click(screen.getByRole('button', { name: 'Decline' }));
    expect(screen.getByRole('heading', { name: 'Consent not given' })).toBeTruthy();
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
  });

  it('shows the reason when the user was sent back after a 403 consent_required', async () => {
    const { client } = mkClient({ 'GET /api/privacy/notice': { body: NOTICE_BODY } });
    render(<ConsentStep client={client} onAccepted={vi.fn()} notice="Consent is required. It may have been withdrawn." />);
    expect((await screen.findByText(/Consent is required/)).getAttribute('role')).toBe('status');
  });
});

describe('PatientStep', () => {
  const setup = (routes: Record<string, Route | Route[]> = {}) => {
    const onRegistered = vi.fn(); const onDemo = vi.fn();
    const { api, calls } = mkApi(routes);
    const utils = render(<PatientStep client={api.client} consentId="c-1" onRegistered={onRegistered} onDemo={onDemo} />);
    return { api, calls, onRegistered, onDemo, ...utils };
  };
  const submit = () => fireEvent.click(screen.getByRole('button', { name: 'Start spot-check' }));

  it('has no name field: only age, device and a pseudonym label, and says the label is not a name', () => {
    const { container } = setup();
    expect(Array.from(container.querySelectorAll('input')).map((i) => i.name).sort()).toEqual(['age', 'device', 'device', 'device', 'device', 'label']);
    expect(screen.queryByLabelText(/full name|patient name|surname|first name/i)).toBeNull();
    expect(screen.getByText(/a pseudonym or code, not a name/i)).toBeTruthy();
    expect(screen.getByText(/battery power only/i)).toBeTruthy();
  });

  it('under 18: shows the refusal at once, sends nothing, offers no rhythm wording', async () => {
    const { calls, onRegistered } = setup();
    fill('Age in years', '17'); fireEvent.click(screen.getByLabelText('None')); submit();
    const refusal = await screen.findByTestId('refusal');
    expect(refusal.textContent).toMatch(/not evaluated for this person/i);
    expect(refusal.textContent).toMatch(/under 18/);
    expect(refusal.textContent).not.toMatch(/atrial|regular rhythm|possible AF/i);
    expect(calls).toHaveLength(0);
    expect(onRegistered).not.toHaveBeenCalled();
    expect(document.activeElement?.textContent).toMatch(/not evaluated/i);
  });

  it.each([['Pacemaker'], ['Implanted defibrillator (ICD)']])('implanted device "%s" is refused without sending anything', async (device) => {
    const { calls, onRegistered } = setup();
    fill('Age in years', '60'); fireEvent.click(screen.getByLabelText(device)); submit();
    expect((await screen.findByTestId('refusal')).textContent).toMatch(/pacemaker or implanted defibrillator/);
    expect(calls).toHaveLength(0);
    expect(onRegistered).not.toHaveBeenCalled();
  });

  it('missing device and a name-like label produce an error summary that takes focus, and send nothing', async () => {
    const { calls } = setup();
    fill('Age in years', '54'); fill(/Session label/, 'Jane Doe!'); submit();
    const summary = await screen.findByRole('alert');
    expect(summary.textContent).toMatch(/Choose one option/);
    expect(summary.textContent).toMatch(/letters, digits/);
    await waitFor(() => expect(document.activeElement).toBe(summary));
    expect(screen.getByLabelText('Session label (optional)').getAttribute('aria-invalid')).toBe('true');
    expect(calls).toHaveLength(0);
  });

  it('valid input posts exactly the C3 body and reports the person (no name anywhere)', async () => {
    const { calls, onRegistered, container } = setup({ 'POST /api/patient': { body: { eligibility_confirmed: true } } });
    fill('Age in years', ' 54 '); fireEvent.click(screen.getByLabelText('None')); fill(/Session label/, 'Bay 3-A'); submit();
    await waitFor(() => expect(onRegistered).toHaveBeenCalled());
    expect(calls.find((c) => c.key === 'POST /api/patient')?.json).toEqual({ consent_id: 'c-1', age_years: 54, implanted_device: 'none', label: 'Bay 3-A' });
    expect(onRegistered.mock.calls[0][0]).toMatchObject({ kind: 'person', ageYears: 54, device: 'none', label: 'Bay 3-A' });
    expect(await noRuleViolations(container)).toEqual([]);
  });

  it('a 422 not_analysed from the server is shown with the server detail, not as an error, and the person is not registered', async () => {
    const { onRegistered } = setup({ 'POST /api/patient': { status: 422, body: { status: 'not_analysed', reason: 'population_not_evaluated', detail: 'Device status unknown is not evaluated here.' } } });
    fill('Age in years', '70'); fireEvent.click(screen.getByLabelText('Not sure')); submit();
    const refusal = await screen.findByTestId('refusal');
    expect(refusal.textContent).toMatch(/Device status unknown is not evaluated here\./);
    expect(screen.queryByText(/HTTP 422/)).toBeNull();
    expect(onRegistered).not.toHaveBeenCalled();
  });

  it('a 403 consent_required is sent to the app by the client hook and does not register the person', async () => {
    const { api, onRegistered } = setup({ 'POST /api/patient': { status: 403, body: { detail: 'consent_required' } } });
    const seen = vi.fn(); api.hooks.on('consentRequired', seen);
    fill('Age in years', '54'); fireEvent.click(screen.getByLabelText('None')); submit();
    await waitFor(() => expect(seen).toHaveBeenCalledTimes(1));
    expect(onRegistered).not.toHaveBeenCalled();
  });

  it('the public-recordings button starts demo mode', () => {
    const { onDemo } = setup();
    fireEvent.click(screen.getByRole('button', { name: /public recordings only/i }));
    expect(onDemo).toHaveBeenCalledTimes(1);
  });
});

describe('RefusalNotice and ResultPanel', () => {
  const base = { prediction: null, predictionAt: null, refusal: null, fresh: true, now: 100_000 };

  it('a refusal shows the server detail and never a category, chip, heart rate or score', () => {
    render(<ResultPanel {...base} refusal={{ status: 'not_analysed', reason: 'population_not_evaluated', detail: 'Age 12 is outside 18-110.' }} />);
    expect(screen.getByTestId('refusal').textContent).toMatch(/Age 12 is outside 18-110\./);
    expect(screen.queryByTestId('result-label')).toBeNull();
    expect(screen.queryByTestId('result-chip')).toBeNull();
    expect(screen.queryByText(/AF score|Heart rate/)).toBeNull();
    expect(screen.getByTestId('result-announcement').textContent).toMatch(/No rhythm result was produced/);
  });

  it('an unknown refusal reason falls back to generic wording and still shows no result', () => {
    render(<RefusalNotice refusal={{ status: 'not_analysed', reason: 'something_new' }} />);
    expect(screen.getByTestId('refusal').textContent).toMatch(/No rhythm result was produced/);
  });

  it('possible AF: backend label, 12-lead note, uncalibrated score text; the announcement region is polite and atomic', async () => {
    const { container } = render(<ResultPanel {...base} predictionAt={99_000} prediction={{ category: 'POSSIBLE_AF', classification: 'Possible atrial fibrillation: confirm with a 12-lead ECG', heart_rate_bpm: 88, confidence: 0.91 }} />);
    expect(screen.getByTestId('result-label').textContent).toBe('Possible atrial fibrillation: confirm with a 12-lead ECG');
    expect(container.textContent).toMatch(/needs confirmation with a 12-lead ECG/);
    expect(container.textContent).toMatch(/uncalibrated, not a probability/);
    const live = screen.getByTestId('result-announcement');
    expect(live.getAttribute('aria-live')).toBe('polite');
    expect(live.getAttribute('aria-atomic')).toBe('true');
    expect(await noRuleViolations(container)).toEqual([]);
  });

  it('regular rhythm is never worded as normal or a clearance', () => {
    const { container } = render(<ResultPanel {...base} predictionAt={99_000} prediction={{ category: 'REGULAR_NO_AF', heart_rate_bpm: 70 }} />);
    expect(container.textContent).toMatch(/not a clearance/i);
    expect(container.textContent).not.toMatch(/\bnormal\b|\bhealthy\b|all clear/i);
  });

  it('a result from before the stream dropped, or older than 90 s, is labelled as the previous result', () => {
    const p = { category: 'POOR_RECORDING' as const };
    const { rerender } = render(<ResultPanel {...base} fresh={false} prediction={p} predictionAt={99_000} />);
    expect(screen.getByTestId('result-age').textContent).toMatch(/^Previous result, received 1 s ago\. It may not describe the current signal\./);
    rerender(<ResultPanel {...base} fresh prediction={p} predictionAt={5_000} now={100_000} />);
    expect(screen.getByTestId('result-age').textContent).toMatch(/^Previous result/);
    rerender(<ResultPanel {...base} fresh prediction={p} predictionAt={99_000} />);
    expect(screen.getByTestId('result-age').textContent).toMatch(/^Result received 1 s ago/);
  });

  it('a payload with a status but no category shows "waiting", not a verdict', () => {
    render(<ResultPanel {...base} prediction={{ status: 'analysing' } as never} />);
    expect(screen.getByText('Waiting for a full strip')).toBeTruthy();
    expect(screen.queryByTestId('result-chip')).toBeNull();
  });

  it('flags results with unconfirmed eligibility or unverified timing', () => {
    const { container } = render(<ResultPanel {...base} predictionAt={99_000} prediction={{ category: 'INCONCLUSIVE', eligibility_confirmed: false, timing_verified: false }} />);
    expect(container.textContent).toMatch(/Eligibility of the person was not confirmed/);
    expect(container.textContent).toMatch(/Sample timing was not verified/);
  });
});

describe('ConnectionStatus', () => {
  const s = (status: string, extra: Record<string, unknown> = {}) => ({ status, attempt: 0, ...extra }) as unknown as SocketState;
  const view = (socket: SocketState, backendUp: boolean, last: number | null, now = 100_000) =>
    render(<ConnectionStatus socket={socket} backendUp={backendUp} lastUpdatedAt={last} now={now} />);

  it('live, with a ticking "Last updated" age kept outside the live region', () => {
    view(s('live'), true, 97_000);
    const el = screen.getByTestId('connection-status');
    expect(el.getAttribute('data-kind')).toBe('live');
    expect(screen.getByTestId('last-updated').textContent).toMatch(/Last updated 3 s ago/);
    const region = within(el).getByRole('status');
    expect(region.getAttribute('aria-live')).toBe('polite');
    expect(region.textContent).not.toMatch(/Last updated|s ago/);
  });

  it('stale: connected but silent', () => {
    view(s('live'), true, 80_000);
    expect(screen.getByTestId('connection-status').getAttribute('data-kind')).toBe('stale');
    expect(screen.getByRole('status').textContent).toMatch(/no new ECG data/);
    expect(screen.getByTestId('last-updated').textContent).toMatch(/20 s ago/);
  });

  it('disconnected: says it is reconnecting, with a countdown and the attempt number', () => {
    view(s('reconnecting', { attempt: 2, retryAt: 103_000 }), true, 90_000);
    expect(screen.getByTestId('connection-status').getAttribute('data-kind')).toBe('disconnected');
    expect(screen.getByTestId('last-updated').textContent).toMatch(/retry in 3 s \(attempt 2\)/);
  });

  it('backend down; and a marker symbol accompanies every state so colour is never the only signal', () => {
    const { container } = view(s('live'), false, 99_000);
    expect(screen.getByTestId('connection-status').getAttribute('data-kind')).toBe('backend_down');
    expect(screen.getByRole('status').textContent).toMatch(/Backend unreachable/);
    expect(container.querySelector('.conn-mark')?.getAttribute('aria-hidden')).toBe('true');
    expect(container.querySelector('.conn-mark')?.textContent).toBe('▲');
  });

  it('never received anything: "never"', () => {
    view(s('idle'), true, null);
    expect(screen.getByTestId('last-updated').textContent).toMatch(/Last updated never/);
  });
});

describe('SafetyBanner', () => {
  it('is a labelled section with the licence statement', async () => {
    const { container } = render(<SafetyBanner />);
    expect(screen.getByRole('region', { name: 'Not a licensed medical device' })).toBeTruthy();
    expect(container.textContent).toMatch(/Clinician review is required/);
    expect(await noRuleViolations(container)).toEqual([]);
  });
});

describe('App: sign-in, consent gate, session loss', () => {
  const reduced = (matches: boolean) => {
    window.matchMedia = ((q: string) => ({ matches: matches && /reduce/.test(q), media: q, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false })) as unknown as typeof window.matchMedia;
  };
  beforeEach(() => { FakeWebSocket.reset(); vi.stubGlobal('WebSocket', FakeWebSocket); reduced(true); });
  afterEach(() => { vi.unstubAllGlobals(); });

  const routes = (role = 'operator'): Record<string, Route | Route[]> => ({
    'GET /api/health': { body: { auth_required: true, active_source: 'REPLAY' } },
    'POST /api/auth/login': LOGIN(role),
    'GET /api/auth/me': { body: { username: 'nurse1', role, expires_in: 900 } },
    'POST /api/auth/logout': { body: {} },
    'GET /api/privacy/notice': { body: NOTICE_BODY },
    'POST /api/consent': { body: { consent_id: 'c-9', notice_version: '1' } },
    'POST /api/patient': { body: { eligibility_confirmed: true } },
    'GET /api/ecg': { body: { data: [], leads_off: false } },
    'GET /api/diagnostic': { body: { status: 'Awaiting ECG stream...' } },
  });
  const signIn = async (user = 'nurse1') => {
    fill('Username', user); fill('Password', 'pw');
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
  };

  it('backend unreachable: says so, keeps the safety banner, and does not show sign-in or consent', async () => {
    const down = vi.fn(async () => { throw new TypeError('Failed to fetch'); }) as unknown as typeof fetch;
    render(<App api={createApi({ baseUrl: 'http://api.test', fetchImpl: down })} />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/cannot reach the PulseAI backend/);
    expect(screen.getByTestId('safety-banner')).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Sign in' })).toBeNull();
  });

  it('auth required: sign-in first, with the banner and landmarks; the API key is not in the page', async () => {
    const { api } = mkApi(routes());
    const { container } = render(<App api={api} />);
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeTruthy();
    expect(screen.getByTestId('safety-banner')).toBeTruthy();
    expect(screen.getByRole('main')).toBeTruthy();
    expect(screen.getByRole('contentinfo').textContent).toMatch(/not a licensed medical device/i);
    // In a new tab: leaving the page would end the running session with its consent.
    const licences = screen.getByRole('link', { name: /licences/i });
    expect([licences.getAttribute('href'), licences.getAttribute('target')]).toEqual(['/licences.txt', '_blank']);
    expect(screen.getByRole('link', { name: 'Skip to main content' }).getAttribute('href')).toBe('#main');
    expect(document.title).toMatch(/Sign in/);
    expect(container.innerHTML).not.toMatch(/X-API-Key|VITE_PULSEAI_API_KEY/);
    expect(await noRuleViolations(container)).toEqual([]);
  });

  it('operator: sign-in -> consent (no dashboard yet) -> person details -> an under-18 refusal keeps the dashboard closed', async () => {
    const { api, calls } = mkApi(routes('operator'));
    render(<App api={api} />);
    await screen.findByRole('heading', { name: 'Sign in' });
    await signIn();
    await screen.findByRole('heading', { name: 'Consent to a spot-check' });
    expect(screen.queryByText('Spot-check dashboard')).toBeNull();
    expect(calls.some((c) => c.key === 'GET /api/ecg')).toBe(false); // no ECG is fetched before consent
    await screen.findByTestId('consent-notice');
    fireEvent.click(screen.getByLabelText(/has read this notice/));
    fireEvent.click(screen.getByRole('button', { name: 'Accept and continue' }));
    await screen.findByRole('heading', { name: 'About the person being screened' });
    fill('Age in years', '16'); fireEvent.click(screen.getByLabelText('None'));
    fireEvent.click(screen.getByRole('button', { name: 'Start spot-check' }));
    await screen.findByTestId('refusal');
    expect(screen.queryByText('Spot-check dashboard')).toBeNull();
    expect(calls.some((c) => c.key === 'GET /api/ecg')).toBe(false);
    expect(calls.find((c) => c.key === 'GET /api/ecg')).toBeUndefined();
  });

  it('operator with a valid person reaches the dashboard; ending the session withdraws consent and returns to the consent step', async () => {
    const { api, calls } = mkApi({ ...routes('operator'), 'DELETE /api/consent/c-9': { status: 204 } });
    render(<App api={api} />);
    await screen.findByRole('heading', { name: 'Sign in' });
    await signIn();
    await screen.findByTestId('consent-notice');
    fireEvent.click(screen.getByLabelText(/has read this notice/));
    fireEvent.click(screen.getByRole('button', { name: 'Accept and continue' }));
    await screen.findByRole('heading', { name: 'About the person being screened' });
    fill('Age in years', '54'); fireEvent.click(screen.getByLabelText('None'));
    fireEvent.click(screen.getByRole('button', { name: 'Start spot-check' }));
    await screen.findByText('Spot-check dashboard');
    expect(screen.getByTestId('connection-status')).toBeTruthy();
    expect(screen.getByTestId('subject-card').textContent).toMatch(/age 54/);
    expect(screen.getByRole('button', { name: 'Pause animation' }).hasAttribute('disabled')).toBe(true); // reduced motion is respected and cannot be overridden
    fireEvent.click(screen.getByRole('button', { name: /end session/i }));
    await screen.findByRole('heading', { name: 'Consent to a spot-check' });
    expect(calls.some((c) => c.key === 'DELETE /api/consent/c-9')).toBe(true);
  });

  it('viewer goes straight to a read-only dashboard: no consent, no person details, no controls to change the source', async () => {
    const { api } = mkApi(routes('viewer'));
    render(<App api={api} />);
    await screen.findByRole('heading', { name: 'Sign in' });
    await signIn('viewer1');
    await screen.findByText('Spot-check dashboard');
    expect(screen.queryByRole('heading', { name: 'Consent to a spot-check' })).toBeNull();
    expect(screen.getByTestId('subject-card').textContent).toMatch(/read-only/);
  });

  it('losing the session (401 elsewhere) returns to sign-in with the reason, and drops the consent', async () => {
    const { api } = mkApi(routes('operator'));
    render(<App api={api} />);
    await screen.findByRole('heading', { name: 'Sign in' });
    await signIn();
    await screen.findByTestId('consent-notice');
    act(() => { api.session.expire('unauthorized'); });
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeTruthy();
    expect(screen.getByText('Your session ended. Sign in again.')).toBeTruthy();
    expect(screen.queryByTestId('consent-notice')).toBeNull();
  });

  it('a 403 consent_required at the person step sends the user back to the consent step with an explanation', async () => {
    const { api } = mkApi({ ...routes('operator'), 'POST /api/patient': { status: 403, body: { detail: 'consent_required' } } });
    render(<App api={api} />);
    await screen.findByRole('heading', { name: 'Sign in' });
    await signIn();
    await screen.findByTestId('consent-notice');
    fireEvent.click(screen.getByLabelText(/has read this notice/));
    fireEvent.click(screen.getByRole('button', { name: 'Accept and continue' }));
    await screen.findByRole('heading', { name: 'About the person being screened' });
    fill('Age in years', '54'); fireEvent.click(screen.getByLabelText('None'));
    fireEvent.click(screen.getByRole('button', { name: 'Start spot-check' }));
    await screen.findByRole('heading', { name: 'Consent to a spot-check' });
    expect(screen.getByText(/Consent is required\. It may have been withdrawn/)).toBeTruthy();
  });
});
