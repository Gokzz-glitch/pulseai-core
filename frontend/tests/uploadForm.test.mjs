import { test } from 'node:test';
import assert from 'node:assert/strict';
import { File } from 'node:buffer';
import { uploadForm, recordingBody } from '../src/uploadForm.ts';

test('Apple export sends only the file with an anonymous filename', async () => {
  const data = uploadForm(new File(['Rate,512 hertz\n'], 'Test Person 2000-01-01.csv'));
  assert.deepEqual([...data.keys()], ['file']);
  assert.equal(data.get('file').name, 'strip.csv');
  assert.equal(await data.get('file').text(), 'Rate,512 hertz\n');
});

test('plain text carries explicit rate and unit with an anonymous filename', async () => {
  const data = uploadForm(new File(['0.1\n'], 'Test Person.TXT'), '300', 'mV');
  assert.deepEqual([...data.keys()], ['file', 'fs', 'unit']);
  assert.equal(data.get('file').name, 'strip.txt');
  assert.equal(data.get('fs'), '300');
  assert.equal(data.get('unit'), 'mV');
  assert.equal(await data.get('file').text(), '0.1\n');
});

test('serialized multipart body excludes the original name and its path', async () => {
  const file = new File(['1\n2\n'], 'private-subject/clinic-id-123.CSV')
  const body = uploadForm(file)
  const request = new Request('https://example.invalid/upload', { method: 'POST', body })
  const wire = await request.text()
  assert.doesNotMatch(wire, /private-subject|clinic-id-123/)
  assert.match(wire, /filename="strip.csv"/)
  assert.deepEqual([...body.keys()], ['file'])
})

test('only explicitly selected metadata leaves the form', () => {
  const file = new File(['0.1'], 'subject.txt')
  const values = { fs: '300', unit: 'uV', name: 'private subject' }
  const fields = { namedItem: key => ({ value: values[key] }) }
  const manual = recordingBody(file, fields, true)
  assert.deepEqual([...manual.keys()], ['file', 'fs', 'unit'])
  assert.equal(manual.get('fs'), '300')
  assert.equal(manual.get('unit'), 'uV')
  assert.deepEqual([...recordingBody(file, fields, false).keys()], ['file'])
})
