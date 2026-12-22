import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClient } from '../api';
import { FakeWebSocket, fakeFetch } from '../test/fakes';
import { useLiveData } from './useLiveData';

const PRED = { type: 'prediction', category: 'POSSIBLE_AF', classification: 'Possible atrial fibrillation: confirm with a 12-lead ECG', heart_rate_bpm: 92, confidence: 0.8, ecg_snapshot: [1, 2, 3] };

function mount(fetchImpl?: typeof fetch) {
  const f = fakeFetch({
    'GET /api/ecg': { body: { data: [], leads_off: false } },
    'GET /api/diagnostic': { body: { status: 'Awaiting ECG stream...' } },
    'GET /api/health': { body: { auth_required: false, active_source: 'REPLAY' } },
  });
  const client = new ApiClient({ baseUrl: 'http://api.test', fetchImpl: fetchImpl ?? f.fetch });
  const hook = renderHook(() => useLiveData(client, null, true));
  return { ...hook, client };
}

describe('useLiveData: stream messages', () => {
  beforeEach(() => { FakeWebSocket.reset(); vi.stubGlobal('WebSocket', FakeWebSocket); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it('takes a prediction from the stream', async () => {
    const { result } = mount();
    act(() => { FakeWebSocket.last.open(); });
    act(() => { FakeWebSocket.last.receive(PRED); });
    await waitFor(() => expect(result.current[0].prediction?.category).toBe('POSSIBLE_AF'));
    expect(result.current[0].socket.status).toBe('live');
    expect(result.current[0].lastUpdatedAt).not.toBeNull();
  });

  it('session_ended clears the previous person\'s prediction, ECG and diagnostic from the screen', async () => {
    const { result } = mount();
    act(() => { FakeWebSocket.last.open(); });
    act(() => { FakeWebSocket.last.receive({ ...PRED, ecg_snapshot: [1, 2, 3] }); });
    await waitFor(() => expect(result.current[0].prediction).not.toBeNull());
    act(() => { FakeWebSocket.last.receive({ type: 'session_ended', reason: 'erased' }); });
    await waitFor(() => expect(result.current[0].prediction).toBeNull());
    expect(result.current[0].ecg).toEqual([]);
    expect(result.current[0].diagnostic).toEqual({ status: 'Awaiting ECG stream...' });
  });

  it('a live message with status "not_analysed" and no category becomes a refusal: no category, no earlier result kept', async () => {
    const { result } = mount();
    act(() => { FakeWebSocket.last.open(); });
    act(() => { FakeWebSocket.last.receive(PRED); });
    await waitFor(() => expect(result.current[0].prediction).not.toBeNull());
    act(() => { FakeWebSocket.last.receive({ status: 'not_analysed', reason: 'population_not_evaluated', detail: 'Age under 18 was not evaluated.' }); });
    await waitFor(() => expect(result.current[0].refusal).toEqual({ status: 'not_analysed', reason: 'population_not_evaluated', detail: 'Age under 18 was not evaluated.' }));
    expect(result.current[0].prediction).toBeNull();
    expect(result.current[0].predictionAt).toBeNull();
  });

  it('a refusal without a reason still reads as population_not_evaluated, and a later real result clears the refusal', async () => {
    const { result } = mount();
    act(() => { FakeWebSocket.last.open(); });
    act(() => { FakeWebSocket.last.receive({ type: 'prediction', status: 'not_analysed' }); });
    await waitFor(() => expect(result.current[0].refusal?.reason).toBe('population_not_evaluated'));
    expect(result.current[0].prediction).toBeNull();
    act(() => { FakeWebSocket.last.receive(PRED); });
    await waitFor(() => expect(result.current[0].prediction?.category).toBe('POSSIBLE_AF'));
    expect(result.current[0].refusal).toBeNull();
  });

  it('a stream message with a status but no category does not throw and carries no category', async () => {
    const { result } = mount();
    act(() => { FakeWebSocket.last.open(); });
    act(() => { FakeWebSocket.last.receive({ type: 'prediction', status: 'analysing', detail: 'collecting samples' }); });
    await waitFor(() => expect(result.current[0].lastUpdatedAt).not.toBeNull());
    expect(result.current[0].prediction?.category).toBeUndefined();
    expect(result.current[0].refusal).toBeNull();
  });

  it('leads_off and leads_on messages toggle the flag', async () => {
    const { result } = mount();
    act(() => { FakeWebSocket.last.open(); });
    act(() => { FakeWebSocket.last.receive({ type: 'leads_off' }); });
    await waitFor(() => expect(result.current[0].leadsOff).toBe(true));
    act(() => { FakeWebSocket.last.receive({ type: 'leads_on' }); });
    await waitFor(() => expect(result.current[0].leadsOff).toBe(false));
  });

  it('a dropped socket shows as reconnecting', async () => {
    const { result } = mount();
    act(() => { FakeWebSocket.last.open(); });
    act(() => { FakeWebSocket.last.serverClose(1006); });
    await waitFor(() => expect(result.current[0].socket.status).toBe('reconnecting'));
  });
});

describe('useLiveData: backend down', () => {
  beforeEach(() => { FakeWebSocket.reset(); vi.stubGlobal('WebSocket', FakeWebSocket); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it('reports backendUp=false only after two failed polls in a row', async () => {
    vi.useFakeTimers();
    const down = vi.fn(async () => { throw new TypeError('Failed to fetch'); }) as unknown as typeof fetch;
    const { result } = mount(down);
    await act(async () => { await vi.advanceTimersByTimeAsync(50); });
    expect(result.current[0].backendUp).toBe(true); // one failure is not yet "down"
    await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
    expect(result.current[0].backendUp).toBe(false);
  });
});
