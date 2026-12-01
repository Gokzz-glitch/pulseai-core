# Provenance

Clean copy of `Gokzz-glitch/PULSEAI` at `5086bbc85617e398295d3e2bea2b7a030735b68d`, built on 2026-12-01.
**The source repository was not modified.**

## Removed from every commit

- Dataset: `mit-bih-arrhythmia-database-1.0.0/` (download with `scripts/fetch_mitdb.py`)
- Generated plots: `test_results/*.png`
- Old model folder `PulseAI_Models/`, and `backend/hctg_net_model_retrained.h5`
  (a Git LFS pointer whose object was missing upstream; nothing loads it)
- Logs: `backend/*.log`, `backend/backend_log.txt`, `hardware_log.txt`
- Duplicate PDF, `.vscode/`, and the text dumps `content.txt` and
  `research_content.txt`

## Redacted in every commit

Hard-coded Wi-Fi SSID and password, Firebase web API key, database URL, and
user email and password in the ESP32 firmware (`Arduino/`, `hardware/`) are
now placeholders such as `YOUR_WIFI_PASSWORD`. **These values are still in
the original public repository; rotate them there.**

## Changes on top

- `scripts/fetch_mitdb.py` downloads MIT-BIH from PhysioNet on demand.
- Git LFS rules dropped; the 2.5 MB model is a normal git file and
  `.gitignore` keeps it explicitly.
- CI: new `ci.yml` (DSP robustness must hit 100%, compile check).
  `docker-ci.yml` is manual-only because it failed upstream.
- `LICENSE`, `SECURITY.md`, `.editorconfig`, `.gitattributes`.
