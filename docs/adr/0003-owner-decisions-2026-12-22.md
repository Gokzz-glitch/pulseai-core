# ADR-0003: Spike filter, consent on /api/predict, research consent, two removals

- Status: accepted by the owner, 2026-12-22
- Date: 2026-12-22

## Context

The hardening round left five questions that were the owner's to decide. The owner approved all five.
`backend/rhythm.py` and `backend/rhythm_params.json` stay frozen: none of the changes edits them.

## Decision

1. **Spike filter (change class A, because it can change an output).** `backend/spike_filter.py`, called by
   `backend/input_guard.py`, returns POOR_RECORDING with the reason `pacing_like_spikes` when a strip carries a
   regular train of equal, very narrow spikes. It has no off switch. All other strips reach the frozen screen unchanged.
2. **Consent on `POST /api/predict`.** Required in production, checked before the strip is read.
3. **Research consent.** A separate, optional, unticked purpose (`research_study`), offered only while the operator
   names an approved study in `PULSEAI_RESEARCH_STUDY`. It records a choice; PULSEAI stores no ECG for research.
4. **Firebase listener removed.** Firebase is publish-only.
5. **`frontend_runtime/` deleted**, and with it 22 npm advisories.

## Evidence for the spike filter

Method, commands and full numbers: `docs/regulatory/evidence/spike-filter-2026-12-22.md`.

| Data | Before | After |
|---|---|---|
| CinC 2017, 8,528 recordings | published counts | 0 recordings refused, so the published counts are unchanged |
| Synthetic spikes over an ECG, 1,478 strips | 135 POSSIBLE_AF | 8 POSSIBLE_AF, all at 125 Hz sampling |
| Real paced MIT-BIH windows, 480 | not checked | 1 refused at 360 Hz, 0 at 500 Hz |

The filter was checked on both halves of CinC 2017. No parameter of the frozen screen was changed after that look.

## Consequences

- The filter is not a pacemaker detector. Real pacing in MIT-BIH is almost never visible as spikes, so the question
  about an implanted device, asked before the strip, stays the control. An undeclared pacemaker still passes.
- `ALGORITHM_VERSION` stays `pulseai-rhythm-1.0.0`, because it names the frozen screen. A refused strip is
  identified by its reason code.
- API clients that call `/api/predict` in production without `consent_id` now get 403.
