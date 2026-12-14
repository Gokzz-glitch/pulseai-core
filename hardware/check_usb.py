"""Measure the isolated synthetic USB fixture without retaining or emitting samples."""
import argparse
import sys
import time
import json

import firmware_profile as profile


def observe(stream, seconds, rate, now=time.monotonic, *, timeout_ms=1000):
    start = last = now()
    count = malformed = discontinuities = 0
    worst = 0.0
    phase = None
    direction = reversals = 0
    while now() - start < seconds:
        raw = stream.read_until(b'\n', 24)
        timestamp = now()
        if timestamp - start >= seconds:
            break
        if not raw:
            continue
        line = raw[:-2] if raw.endswith(b'\r\n') else raw[:-1]
        if not raw.endswith(b'\n') or not line.isdigit() or len(line) > 4:
            malformed += 1
            continue
        level = int(line) - 1800
        if not 0 <= level <= 250:
            malformed += 1
            continue
        worst = max(worst, timestamp - last)
        last = timestamp
        if phase is not None:
            step = level - phase
            if abs(step) != 1:
                discontinuities += 1
                direction = 0
            else:
                # Capture may start midway through either slope. A change
                # of sign is valid only after reaching a turning point.
                if direction and direction != step and phase not in (0, 250):
                    reversals += 1
                direction = step
        phase = level
        count += 1
    expected = seconds * rate
    worst = max(worst, seconds - (last - start))
    exact = count == expected and not (discontinuities or malformed or reversals)
    # Compare the unrounded interval, including silence at either boundary.
    within_timeout = worst * 1000 < timeout_ms
    return dict(timeout_ms=timeout_ms, within_timeout=within_timeout,
                passed=exact and within_timeout, seconds=seconds, expected_samples=expected, valid_samples=count,
                count_difference=count-expected, malformed=malformed,
                adjacent_step_errors=discontinuities, unexpected_reversals=reversals,
                largest_host_gap_ms=round(1000 * worst, 2),
                observed_hz=round(count / seconds, 3),
                exact_count_and_framing=exact)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=60, choices=range(1, 601), metavar='1..600')
    args = parser.parse_args()
    try:
        import serial
        from serial.tools import list_ports
        f = profile.LOCAL / 'profile.json'
        if f.is_symlink() or profile.LOCAL.is_symlink():
            raise ValueError
        profile.check_local_access(profile.LOCAL, f)
        cfg = profile.load(f)
        profile.validate(cfg, profile.LOCAL)
        if (cfg['source'] != 'synthetic' or cfg['bluetooth']['enabled'] or cfg['mqtt']['enabled']
                or cfg['serial_port'] not in {x.device for x in list_ports.comports()}):
            raise ValueError
        with serial.Serial(cfg['serial_port'], cfg['serial_baud'], timeout=0.1) as device:
            time.sleep(2)
            device.reset_input_buffer()
            device.read_until(b'\n', 24)
            report = observe(device, args.seconds, cfg['sample_hz'],
                             timeout_ms=cfg.get('serial_timeout_ms', 1000))
        print(json.dumps(report, indent=2))
        return 0 if report['passed'] else 1
    except (ImportError, OSError, ValueError, KeyError):
        print('No result. Check pyserial, USB-only synthetic profile, exact port and exclusive access.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
