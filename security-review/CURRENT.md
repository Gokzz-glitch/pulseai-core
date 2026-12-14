# PULSEAI private research review

Run `python -I -B security-review/current_checks.py` in a clean checkout with Python 3.11 or 3.12 and Docker Compose v2 or later. The suite invokes Compose config with two temporary configuration files, a synthetic environment file and dummy credentials. It does not launch services or open hardware.

The starting source is commit `2ac39749a0124de75465ce0451543cdd643ecde3`. The original `pulse_checks.py` remains pinned to the older assure-c review. Running that file directly on this branch is expected to reject source drift. The new runner validates its hash before loading the historical test definitions. It then requires all 18 historical source paths plus the current ingestion module, shared viewer regression tests and USB checker tests. Fingerprints use UTF-8 text with normalized newlines.

The updated startup test exercises the separate identity key, minimum key lengths, transport checks and exact HTTPS origins. Registration fixtures now include the active source and window reset. Additional tests exercise revision changes between socket sends, reference rotation, MQTT settings and the effective Compose defaults. Both configurations must disable uploads and identifiable logging even when the synthetic environment file enables them.

## Review changes

On a mismatch, inspect the diff and rerun the relevant application tests. Review the affected controls before changing any fingerprint. Update only the reviewed entries, then update the manifest digest in the runner. The checks intentionally stop on drift. Never add operational keys, recordings, logs or a private hardware profile to the manifest.

## Release boundaries

The tests exercise selected functions with synthetic objects and a configuration renderer. They do not cover the entire server or attest to a running deployment. Uploads require development mode, explicit opt-in and a configured key. Production rejects imports before reading the request body. Keep the private gateway and backend restricted. Verify the deployed route policy separately. One authorized group shares the research stream. No clinical deployment or multi-patient isolation is approved.
