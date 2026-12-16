import { blank, frame, type Frame } from './frame.ts'
import { useEffect, useState } from 'react'
import { Line } from 'react-chartjs-2'
import { Chart, CategoryScale, LinearScale, PointElement, LineElement } from 'chart.js'

Chart.register(CategoryScale, LinearScale, PointElement, LineElement)

function Viewer() {
  const [view, setView] = useState<Frame>(() => blank('Connecting'))
  useEffect(() => {
    let stopped = false
    let timer: number | undefined
    let request: AbortController | undefined
    const poll = async () => {
      const controller = new AbortController()
      request = controller
      const limit = window.setTimeout(() => controller.abort(), 3500)
      try {
        const [health, ecg] = await Promise.all(['/api/health', '/api/ecg'].map(async path => {
          const response = await fetch(path, { signal: controller.signal, cache: 'no-store', redirect: 'error' })
          if (!response.ok) throw new Error('Snapshot unavailable')
          return response.json()
        }))
        if (!stopped && !controller.signal.aborted) setView(frame(health, ecg))
      } catch {
        controller.abort()
        if (!stopped) setView(blank('Connection unavailable'))
      } finally {
        window.clearTimeout(limit)
        if (!stopped) timer = window.setTimeout(poll, 1000)
      }
    }
    void poll()
    return () => { stopped = true; window.clearTimeout(timer); request?.abort() }
  }, [])
  return <>
    <section className="signal" aria-label="ECG buffer">
      <div className="row"><strong role="status">{view.status}</strong><span>{view.source}</span></div>
      <div className="plot">{view.samples.length ?
        <Line aria-label="ECG sample trace" data={{ labels: view.samples.map((_, i) => i),
          datasets: [{ data: view.samples, borderWidth: 1.6, pointRadius: 0, borderColor: '#76e4c9' }] }}
          options={{ responsive: true, maintainAspectRatio: false, animation: false,
            scales: { x: { display: false }, y: { display: false } } }} />
        : <p>No trace available</p>}</div>
      <small>{view.samples.length} samples · A buffer may contain earlier readings.</small>
    </section>
    <section className="summary"><h2>Research output</h2>
      <p>{view.report ?? 'No reported conclusion'}</p>
    </section>
  </>
}

export default function App() {
  const [open, setOpen] = useState(false)
  return <main>
    <header><b>PULSEAI</b><span>Research viewer</span></header>
    <h1>ECG snapshots</h1>
    <p>This viewer reads the configured research gateway. Use only authorized data.
      Do not use this display for diagnosis or emergency monitoring.</p>
    {open && <Viewer />}
    <button onClick={() => setOpen(!open)}>{open ? 'Stop and clear' : 'Open research viewer'}</button>
  </main>
}
