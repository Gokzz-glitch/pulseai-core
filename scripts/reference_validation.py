"""Compare a bench capture with an annotated reference CSV; emit JSON."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from reference_validation import compare, load_csv  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device")
    parser.add_argument("reference")
    parser.add_argument("--fs", type=float, default=500)
    parser.add_argument("--tolerance-ms", type=float, default=150)
    parser.add_argument("--max-lag-s", type=float, default=2)
    parser.add_argument("--quality-window-s", type=float, default=30)
    args = parser.parse_args()
    try:
        result = compare(load_csv(args.device), load_csv(args.reference, reference=True),
                         args.fs, args.tolerance_ms / 1000, args.max_lag_s,
                         args.quality_window_s)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
