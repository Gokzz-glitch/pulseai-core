// Dependency-free checks of the workstation's actual polling and source handlers.
// Full rendering, keyboard and 360px layout checks run on the Windows browser lane.
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { test } from 'node:test';

const source = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const pollBody = source.split('const pollHealthAndStrip = async () => {')[1].split('\n    };')[0]
  .replace('(source: unknown): source is string', 'source');
const switchBody = source.split('const handleSourceChange = async (source: string) => {')[1].split('\n  };')[0];

function harness(health = {}, response = { ok: true, json: async () => ({ new_source: 'HTTP' }) }) {
  const state = { dataSource: 'SERIAL', sourceError: '', sourceBusy: false };
  const setters = Object.fromEntries([
    'UploadEnabled', 'SampleRate', 'AvailableSources', 'LeadsOff', 'Diagnostic',
    'LastPrediction', 'DataSource', 'SourceError', 'SourceBusy',
  ].map(name => [`set${name}`, value => { state[name[0].toLowerCase() + name.slice(1)] = value; }]));
  const calls = [];
  const bindings = {
    ...setters, BACKEND: 'http://synthetic.invalid', apiHeaders: () => ({}),
    enqueueEcgSnapshot: data => { state.samples = data; },
    fetch: async url => {
      calls.push(url);
      if (url.endsWith('/api/health')) return { ok: true, json: async () => health };
      if (url.endsWith('/api/ecg')) return { json: async () => ({ data: [] }) };
      if (url.endsWith('/api/diagnostic')) return { json: async () => ({}) };
      if (response instanceof Error) throw response;
      return response;
    },
  };
  const execute = (body, extra = {}) => {
    const values = { ...bindings, ...extra };
    return new AsyncFunction(...Object.keys(values), body)(...Object.values(values));
  };
  return { state, calls, poll: () => execute(pollBody), switch: value => execute(switchBody, { source: value }) };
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
