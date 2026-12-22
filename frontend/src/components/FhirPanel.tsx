import type { DiagnosticReport } from '../api';
import { jsonNodes } from '../lib/jsonView';

export default function FhirPanel({ report }: { report: DiagnosticReport }) {
  return (
    <section className="glass fhir-panel" aria-labelledby="fhir-title">
      <div className="panel-header">
        <div className="panel-title-group">
          <h3 className="panel-title" id="fhir-title">FHIR DiagnosticReport</h3>
          <p className="panel-title-big">Preliminary draft, not validated</p>
        </div>
      </div>
      {/* tabIndex makes the scrollable log reachable by keyboard */}
      <pre className="fhir-log" tabIndex={0} aria-label="FHIR DiagnosticReport JSON, preliminary">{jsonNodes(report)}</pre>
    </section>
  );
}
