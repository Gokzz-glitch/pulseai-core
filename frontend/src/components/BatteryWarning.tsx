import { BATTERY_WARNING } from '../lib/wording';

/** Placed next to every action that connects a device or starts a screen. */
export default function BatteryWarning({ id }: { id?: string }) {
  return (
    <div className="battery-warning" role="note" id={id} data-testid="battery-warning">
      <strong>{BATTERY_WARNING.heading}.</strong> {BATTERY_WARNING.text}
    </div>
  );
}
