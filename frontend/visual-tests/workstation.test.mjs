// Dependency-free checks of the workstation's actual polling and source handlers.
// Full rendering, keyboard and 360px layout checks run on the Windows browser lane.
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const source = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const pollBody = source.split('const pollHealthAndStrip = async () => {')[1].split('\n    };')[0]
  .replace('(source: unknown): source is string', 'source');
const replayBody = source.split('const startReplay = async (name: string) => {')[1].split('\n  };')[0];
const switchBody = source.split('const handleSourceChange = async (source: string) => {')[1].split('\n  };')[0];

function harness(health = {}, response = { ok: true, json: async () => ({ new_source: 'HTTP', stream_revision: 3 }) }, ecg = {}) {
  const state = { dataSource: 'SERIAL', sourceError: '', sourceBusy: false };
  const setters = Object.fromEntries([
    'UploadEnabled', 'SampleRate', 'AvailableSources', 'LeadsOff', 'Diagnostic',
    'LastPrediction', 'DataSource', 'SourceError', 'SourceBusy', 'Replay', 'ReplayError',
  ].map(name => [`set${name}`, value => { state[name[0].toLowerCase() + name.slice(1)] = value; }]));
  const calls = [];
  const pollEpoch = { current: 0 };
  const streamRef = { current: null };
  const resetStrip = message => {
    pollEpoch.current++;
    state.samples = [];
    state.message = message;
  };
  const windowBody = source.split('const acceptWindow = (revision?: number) => {')[1].split('\n  };')[0];
  const acceptWindow = new Function('revision', 'streamRef', 'resetStrip', 'setReplay', 'setWindowKey', windowBody);
  const bindings = {
    replayRequest: { current: 0 }, pollEpoch, resetStrip, usbRef: { current: 'inactive' },
    applyUsb: value => { state.usb = value; },
    acceptWindow: revision => acceptWindow(revision, streamRef, resetStrip, setters.setReplay, () => {}),
    ...setters, session: new AbortController(), BACKEND: 'http://synthetic.invalid', apiHeaders: () => ({}),
    enqueueEcgSnapshot: data => { state.samples = data; },
    fetch: async url => {
      calls.push(url);
      if (url.endsWith('/api/health')) return { ok: true, json: async () => ({ stream_revision: 1, usb_revision: 1, ...health }) };
      if (url.endsWith('/api/ecg')) return { ok: true, json: async () => ({ stream_revision: 1, usb_revision: 1, data: [], ...ecg }) };
      if (url.endsWith('/api/diagnostic')) return { json: async () => ({}) };
      if (typeof response === 'function') return response(url);
      if (response instanceof Error) throw response;
      return response;
    },
  };
  const execute = (body, extra = {}) => {
    const values = { ...bindings, ...extra };
    return new AsyncFunction(...Object.keys(values), body)(...Object.values(values));
  };
  const replay = () => execute(replayBody, {
    name: 'sample', replaySpeed: 1, ecgJitterQueueRef: { current: [] },
    setEcgData: data => { state.samples = data; },
  });
  return { state, calls, replay, poll: () => execute(pollBody), switch: value => execute(switchBody, { source: value }) };
}

test('health uses the reported numeric sample rate and configured source list', async () => {
  const h = harness({ sample_rate_hz: 360, available_sources: ['HTTP', 42], upload_enabled: true });
  await h.poll();
  assert.equal(h.state.sampleRate, 360);
  assert.deepEqual(h.state.availableSources, ['HTTP']);
  assert.equal(h.state.uploadEnabled, true);
  assert.ok(h.calls.includes('http://synthetic.invalid/api/health'));
});

for (const rate of [undefined, null, '500', 0, -1, NaN, Infinity]) {
  test(`invalid or absent sample rate stays unknown: ${String(rate)}`, async () => {
    const h = harness({ sample_rate_hz: rate });
    await h.poll();
    assert.equal(h.state.sampleRate, null);
    assert.equal(h.state.availableSources, null);
    assert.equal(h.state.uploadEnabled, false);
  });
}

test('an explicitly empty configured source list stays empty', async () => {
  const h = harness({ available_sources: [] });
  await h.poll();
  assert.deepEqual(h.state.availableSources, []);
});

test('source rejection preserves selection and exposes server detail', async () => {
  const h = harness({}, { ok: false, status: 403, json: async () => ({ detail: 'HTTP source is not configured.' }) });
  await h.switch('HTTP');
  assert.equal(h.state.dataSource, 'SERIAL');
  assert.equal(h.state.sourceError, 'HTTP source is not configured.');
  assert.equal(h.state.sourceBusy, false);
});

test('non-JSON API rejection still shows a clear message', async () => {
  const h = harness({}, { ok: false, status: 502, json: async () => { throw new Error('not JSON'); } });
  await h.switch('HTTP');
  assert.equal(h.state.sourceError, 'Source switch rejected (502).');
  assert.equal(h.state.dataSource, 'SERIAL');
});

test('successful switch uses the server-confirmed source', async () => {
  const h = harness();
  await h.switch('HTTP');
  assert.equal(h.state.dataSource, 'HTTP');
  assert.equal(h.state.sourceError, '');
  assert.equal(h.state.sourceBusy, false);
});

test('network failure keeps the previous source and releases the control', async () => {
  const h = harness({}, new Error('offline'));
  await h.switch('HTTP');
  assert.equal(h.state.dataSource, 'SERIAL');
  assert.match(h.state.sourceError, /Could not switch source/);
  assert.equal(h.state.sourceBusy, false);
});

test('replay selectors and the legacy LIVE text remain, scoped to the server connection', () => {
  for (const id of ['replay-panel', 'replay-record', 'result-chip', 'replay-status', 'replay-verdict']) {
    assert.ok(source.includes(`data-testid="${id}"`), id);
  }
  assert.ok(source.includes('Server connection: <span>LIVE</span>'));
  assert.ok(source.includes('Device status unverified'));
  assert.ok(!source.includes('Math.random'));
});

test('browser uses server-declared inputs without a bundled secret', () => {
  assert.ok(source.includes("useState<string>('IDLE')"));
  assert.ok(source.includes('...(availableSources ?? [])'));
  assert.ok(source.includes('disabled={sourceBusy || !availableSources?.length}'));
  assert.ok(!source.includes('VITE_PULSEAI_API_KEY'));
  assert.ok(!source.includes('?api_key='));
});

for (const field of ['stream_revision', 'usb_revision']) {
  test('rejects mismatched ' + field + ' before displaying samples', async () => {
    const h = harness({ sample_rate_hz: 360 }, undefined, { [field]: 2, data: [99] });
    await h.poll();
    assert.deepEqual(h.state.samples, field === 'usb_revision' ? [] : undefined);
    assert.equal(h.state.sampleRate, undefined);
  });
}

test('a source switch clears the previous strip', async () => {
  const h = harness({}, undefined, { data: [7] });
  await h.poll();
  assert.deepEqual(h.state.samples, [7]);
  await h.switch('HTTP');
  assert.deepEqual(h.state.samples, []);
  assert.equal(h.state.dataSource, 'HTTP');
});

for (const first of ['live', 'replay']) {
  test('newer live selection wins when ' + first + ' completes first', async () => {
    let finishReplay, finishLive;
    const h = harness({ stream_revision: 3, active_source: 'HTTP' }, url =>
      new Promise(resolve => {
        if (url.includes('/replay/start')) finishReplay = resolve;
        else finishLive = resolve;
      }), { stream_revision: 3, data: [41] });
    const pendingReplay = h.replay();
    const pendingLive = h.switch('HTTP');
    const replay = async () => {
      finishReplay({ ok: true, json: async () => ({ stream_revision: 2, record: 'sample' }) });
      await pendingReplay;
    };
    if (first === 'replay') await replay();
    finishLive({ ok: true, json: async () => ({ stream_revision: 3, new_source: 'HTTP' }) });
    await pendingLive;
    assert.equal(h.state.replay, null);
    if (first === 'live') await replay();
    assert.equal(h.state.dataSource, 'HTTP');
    assert.equal(h.state.replay, null);
    await h.poll();
    assert.deepEqual(h.state.samples, [41]);
  });
}

test('stale live acknowledgement cannot replace newer replay', async () => {
  const h = harness({}, async url => ({ ok: true, json: async () =>
    url.includes('/replay/start') ? { stream_revision: 4, record: 'sample' }
      : { stream_revision: 3, new_source: 'HTTP' } }));
  await h.replay();
  await h.switch('HTTP');
  assert.equal(h.state.dataSource, 'REPLAY');
  assert.equal(h.state.replay.record, 'sample');
  assert.equal(h.state.sourceBusy, false);
});

test('missing source revision cannot confirm a live switch', async () => {
  const h = harness({}, { ok: true, json: async () => ({ new_source: 'HTTP' }) });
  await h.switch('HTTP');
  assert.equal(h.state.dataSource, 'SERIAL');
  assert.match(h.state.sourceError, /revision/);
});

test('ending a view aborts outstanding work and replaces the session', () => {
  const session = new AbortController();
  let ended = 0;
  const body = source.split('const endViewing = () => {')[1].split('\n  };')[0];
  new Function('session', 'onEnd', body)(session, () => {
    assert.ok(session.signal.aborted);
    ended++;
  });
  assert.equal(ended, 1);
  assert.match(source, /ViewingSession key=\{generation\} onEnd=.*setGeneration/);
  assert.equal(source.match(/signal: session.signal/g).length, 5);
  assert.ok(source.includes('AbortSignal.any([signal, AbortSignal.timeout(30000)])'));
  assert.ok(source.includes('signal={session.signal}'));
});

test('an already queued reconnect cannot reopen a closed workstation', () => {
  const effect = source.slice(source.indexOf('let closedManually'), source.indexOf('}, [consentGiven]);', source.indexOf('let closedManually')))
    .replace(' as PredictionPayload', '');
  const session = new AbortController();
  const sockets = [];
  let retry;
  class Socket {
    constructor() { sockets.push(this); }
    close() { this.closed = true; this.onclose(); }
  }
  const env = {
    window: { setTimeout(fn) { retry = fn; return 1; } }, session,
    setConnectionState() {}, resetStrip() {}, WebSocket: Socket, WS_URL: 'synthetic',
    wsRef: {}, pingRef: {}, reconnectRef: {}, usbRef: { current: 'inactive' },
    clearTimeout() {},
  };
  const cleanup = new Function(...Object.keys(env), effect)(...Object.values(env));
  sockets[0].onclose();
  assert.equal(typeof retry, 'function');
  cleanup();
  retry();
  assert.equal(sockets.length, 1);
  assert.ok(sockets[0].closed && session.signal.aborted);
});

test('replay conflict explains the change without replacing live data or echoing server details', async () => {
  const h = harness({}, { ok: false, status: 409, json: async () => ({ detail: 'secret' }) });
  h.state.samples = [12];
  await h.replay();
  assert.match(h.state.replayError, /stream changed/i);
  assert.doesNotMatch(h.state.replayError, /secret/);
  assert.equal(h.state.dataSource, 'SERIAL');
  assert.deepEqual(h.state.samples, [12]);
});

for (const next of ['live', 'replay']) {
  test('late replay error stays silent after another ' + next + ' request', async () => {
    let finish;
    const h = harness({}, () => finish
      ? { ok: true, json: async () => ({ stream_revision: 4, new_source: 'HTTP', record: 'sample' }) }
      : new Promise(resolve => { finish = resolve; }));
    const stale = h.replay();
    await (next === 'live' ? h.switch('HTTP') : h.replay());
    finish({ ok: false, status: 409 });
    await stale;
    assert.equal(h.state.replayError, '');
  });
}
