import test from 'node:test'
import assert from 'node:assert/strict'
import { frame } from '../src/frame.ts'

const base = { stream_revision: 5, usb_revision: 0, leads_off: false }
const health = { ...base, status: 'ok', active_source: 'REPLAY' }
const ecg = { ...base, data: [1, 2], diagnostic: { conclusion: 'fixture' } }

test('matching initial USB revision allows the snapshot', () => {
  assert.equal(frame(health, ecg).report, 'fixture')
})

for (const key of ['usb_revision', 'stream_revision']) {
  test(key + ' must be present and valid on both responses', () => {
    for (const value of [undefined, null, false, -1, 1.5, '1', 2 ** 53]) {
      const snapshot = frame({ ...health, [key]: value }, { ...ecg, [key]: value })
      assert.deepEqual(snapshot, { status: 'Source changing', source: 'Unavailable', samples: [] })
    }
  })
  test(key + ' mismatch suppresses delayed data and report', () => {
    const snapshot = frame({ ...health, [key]: 8 }, ecg)
    assert.equal(snapshot.report, undefined)
    assert.deepEqual(snapshot.samples, [])
  })
}
