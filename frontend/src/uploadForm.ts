/** Build the multipart body without transmitting the user's original filename. */
export function uploadForm(file: File, fs = '', unit = '') {
  const data = new FormData();
  data.set('file', file, file.name.toLowerCase().endsWith('.txt') ? 'strip.txt' : 'strip.csv');
  if (fs) data.set('fs', fs);
  if (unit) data.set('unit', unit);
  return data;
}

export function recordingBody(file: File, fields: HTMLFormControlsCollection, manual: boolean) {
  if (!manual) return uploadForm(file);
  const rate = fields.namedItem('fs') as HTMLInputElement | null;
  const unit = fields.namedItem('unit') as HTMLSelectElement | null;
  return uploadForm(file, rate?.value, unit?.value);
}
