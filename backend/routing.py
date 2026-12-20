import asyncio
import math
import httpx


async def route(window, pid, sqi, minimum, url, local, retry=None) -> dict:
    """Bounded cloud -> local CNN -> rules fallback, without an inference outage."""
    result: dict = {}
    tier = "local"
    failure = None
    # Invalid window: never send data to an external inference service.
    if (sqi is not None and (not math.isfinite(sqi) or sqi < minimum)) or len(window) != 1000 or any(not isinstance(v, (int, float)) or
                         not math.isfinite(v) for v in window):
        return {"is_arrhythmia": False, "classification": "Invalid ECG Window - Review",
                "confidence": None, "confidence_source": "rule",
                "confidence_calibrated": False, "inference_tier": "abstain",
                "needs_manual_review": True, "signal_quality": "poor"}
    if url and retry and not retry.permit():
        failure = "cloud_backoff"
    elif url:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await asyncio.wait_for(client.post(
                    f"{url}/predict",
                    json={"ecg_window": window, "patient_id": pid},
                    headers={"bypass-tunnel-reminder": "true"}
                ), timeout=2.0)
                resp.raise_for_status()
                candidate = resp.json()
                if (isinstance(candidate, dict)
                    and isinstance(candidate.get("classification"), str)
                    and candidate["classification"].strip()
                    and isinstance(candidate.get("is_arrhythmia"), bool)
                    and candidate.get("confidence") is not None
                    and isinstance(candidate["confidence"], (float, int))
                    and not isinstance(candidate["confidence"], bool)
                    and math.isfinite(candidate["confidence"])
                    and 0 <= candidate["confidence"] <= 1):
                    result = {k: candidate[k] for k in ("classification", "confidence", "is_arrhythmia")}
                    result["confidence_source"] = "remote_unverified"
                    result["confidence_calibrated"] = False
                    tier = "cloud_unverified"
                else:
                    failure = "invalid_cloud_response"
        except (httpx.HTTPError, ValueError, TypeError, OverflowError, asyncio.TimeoutError):
            failure = "cloud_unavailable"
        finally:
            if retry:
                retry.finish(bool(result))
    if not result:
        try:
            result = await asyncio.to_thread(local, window)
            tier = (result.get("inference_tier", "local_cnn") if result.get("confidence_source") == "model_output"
                    else "heuristic")
        except Exception:
            # If local model and heuristic both fail, abstain without stopping monitoring.
            result = {"is_arrhythmia": False, "classification": "Inference Unavailable - Review",
                      "confidence": None, "confidence_source": "rule",
                      "confidence_calibrated": False, "needs_manual_review": True}
            tier = "abstain"
    result["inference_tier"] = tier
    if failure is not None:
        result["fallback_reason"] = failure
    return result
