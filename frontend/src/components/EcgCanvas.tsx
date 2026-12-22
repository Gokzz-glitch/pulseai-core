import { Line } from 'react-chartjs-2';
import { CategoryScale, Chart as ChartJS, LinearScale, LineElement, PointElement, Tooltip } from 'chart.js';
import type { EcgView } from '../lib/ecgView';

ChartJS.register(CategoryScale, LinearScale, PointElement, LineElement, Tooltip);

// The chart.js canvas. Wrapped by EcgChart, which carries the text alternative; this canvas is presentational.
export default function EcgCanvas({ view, review }: { view: EcgView; review: boolean }) {
  const colour = review ? '#a78bfa' : '#00f5d4';
  const data = {
    labels: view.pts.map((_, i) => String(i)),
    datasets: [{ data: view.pts, borderColor: colour, backgroundColor: 'transparent', tension: 0.15, borderWidth: 2, pointRadius: 0, fill: false }],
  };
  const options = {
    responsive: true,
    maintainAspectRatio: false,
    animation: false as const,
    events: [] as never[], // no hover tooltips: the trace is read as a whole, not point by point
    scales: {
      x: { display: false },
      y: { min: view.min, max: view.max, grid: { color: 'rgba(255,255,255,0.025)' }, ticks: { display: false }, border: { display: false } },
    },
    plugins: { legend: { display: false } },
  };
  return <Line data={data} options={options} aria-hidden="true" role="presentation" />;
}
