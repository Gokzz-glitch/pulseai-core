"""Verify current reports never cross patient, data or contact boundaries."""
import asyncio
from unittest.mock import patch
import pytest
import main

@pytest.fixture
def seeded(monkeypatch,tmp_path):
    monkeypatch.setenv("PULSEAI_AUDIT_LOG_PATH",str(tmp_path/"isolated.log"))
    monkeypatch.setattr(main,'state',main.State())
    monkeypatch.setattr(main,'API_KEY','test-only')
    monkeypatch.setattr(main.ingestor,'active_source','HTTP')
    main.state.latest_diagnostic={'resourceType':'DiagnosticReport','id':'earlier'}
    main.state.latest_prediction={'category':'POSSIBLE_AF','fhir_report':main.state.latest_diagnostic}
    main.state.ecg_buffer.extend([0.0]*main.BUFFER_SIZE)
    return main.state

def test_subsequent_strip_supersedes_report(seeded):
    asyncio.run(main.run_inference_cycle())
    assert seeded.latest_prediction['category']=='POOR_RECORDING'
    assert seeded.latest_diagnostic is None
    assert 'earlier' not in str(asyncio.run(main.get_latest_diagnostic('test-only')))

def test_patient_boundary(seeded):
    patient=main.PatientSession(patient_id='test-next',name='Synthetic',age=32)
    asyncio.run(main.register_patient(patient,'test-only'))
    assert not seeded.ecg_buffer
    assert seeded.latest_diagnostic is seeded.latest_prediction is None
    assert seeded._eval_counter==0
    assert 'earlier' not in str(asyncio.run(main.get_latest_diagnostic('test-only')))

def test_contact_resets_both_directions(seeded):
    main.on_status_change(False)
    assert seeded.latest_diagnostic is None
    assert seeded.latest_prediction['category']=='POOR_RECORDING'
    main.on_status_change(True)
    assert seeded.latest_prediction is None and not seeded.ecg_buffer

def test_registration_blocked_during_replay(seeded,monkeypatch):
    monkeypatch.setattr(main.ingestor,'active_source','REPLAY')
    with pytest.raises(main.HTTPException) as err:
        asyncio.run(main.register_patient(main.PatientSession(patient_id='test',name='Synthetic',age=32),'test-only'))
    assert err.value.status_code==409 and seeded.active_patient is None

def test_queued_inference_aborts_after_change(seeded):
    async def run():
        seeded._eval_counter=main.EVAL_EVERY-1
        with patch.object(main,'_analyse') as analyse:
            main.on_raw_sample(1.)
            main.on_usb_change('disconnected')
            seeded.ecg_buffer.extend([0.0]*main.BUFFER_SIZE)
            await asyncio.sleep(0)
            analyse.assert_not_called()
    asyncio.run(run())
