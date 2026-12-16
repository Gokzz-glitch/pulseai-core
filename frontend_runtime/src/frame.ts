export type Frame = { status: string; source: string; samples: number[]; report?: string }
export const blank = (status: string): Frame => ({ status, source: 'Unavailable', samples: [] })

export function frame(health: Record<string, unknown>, ecg: Record<string, unknown>): Frame {
  if (health.status !== 'ok' || typeof health.stream_revision !== "number" ||
      !Number.isSafeInteger(health.stream_revision) || health.stream_revision < 0 ||
      typeof health.usb_revision !== "number" || !Number.isSafeInteger(health.usb_revision) || health.usb_revision < 0 ||
      health.stream_revision !== ecg.stream_revision || health.usb_revision !== ecg.usb_revision)
    return blank('Source changing')
  if (health.leads_off !== false || ecg.leads_off !== false) return blank('Check electrode contact')
  if (typeof health.active_source !== 'string' || !health.active_source.trim()) return blank('Source unknown')
  if (!Array.isArray(ecg.data) || !ecg.data.length || !ecg.data.every(Number.isFinite))
    return blank('Waiting for valid samples')
  const summary = typeof ecg.diagnostic === 'object' && ecg.diagnostic !== null && 'conclusion' in ecg.diagnostic
    ? ecg.diagnostic.conclusion : undefined
  return { status: 'Buffer snapshot', source: health.active_source, samples: ecg.data,
    report: typeof summary === 'string' && summary.trim() ? summary : undefined }
}
