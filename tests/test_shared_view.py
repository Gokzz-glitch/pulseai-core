"""Synthetic data only. All authorized viewers share one stream."""
import asyncio
import json
import pytest
import main

@pytest.fixture
def room(monkeypatch,tmp_path):
    monkeypatch.setenv('PULSEAI_AUDIT_LOG_PATH',str(tmp_path/'audit.log'))
    monkeypatch.setattr(main,'state',main.State())
    monkeypatch.setattr(main,'manager',main.ConnectionManager())
    monkeypatch.setattr(main,'API_KEY','unit')
    monkeypatch.setattr(main.ingestor,'active_source','HTTP')
    return main.state

def test_delayed_broadcast_does_not_reach_second_viewer(room):
    class First:
        async def send_text(self,data):
            main.reset_window()
    class Second:
        async def send_text(self,data):
            seen.append(data)
    seen=[]
    main.manager.active_connections=[First(),Second()]
    asyncio.run(main.manager.broadcast(json.dumps(dict(type='prediction',stream_revision=room.stream_revision))))
    assert not seen

def test_old_prediction_never_reaches_reconnected_viewer(room):
    class Sink:
        async def send_text(self,data):
            seen.append(data)
    seen=[]
    main.manager.active_connections=[Sink()]
    msg=json.dumps(dict(type='prediction',stream_revision=room.stream_revision))
    main.reset_window()
    asyncio.run(main.manager.broadcast(msg))
    assert not seen

def test_shared_reports_use_registration_scoped_reference(room,monkeypatch):
    frames=[]
    monkeypatch.setattr(main.manager,'broadcast_from_thread',lambda m: frames.append(json.loads(m)))
    patient=main.PatientSession(patient_id='fixture-id-7960',name='sample',age=31)
    async def register():
        await main.register_patient(patient,'unit')
        _,samples=main.replay.strip('A01376')
        room.ecg_buffer.extend(samples)
        await main.run_inference_cycle()
        snapshot=await main.get_ecg('unit')
        report=await main.get_latest_diagnostic('unit')
        assert frames[-1]['type']=='prediction'
        assert patient.patient_id not in json.dumps([frames[-1],snapshot,report])
        assert 'patient_id' not in frames[-1]
        ref=report['subject']['reference']
        assert ref==snapshot['prediction']['fhir_report']['subject']['reference']
        assert ref==frames[-1]['fhir_report']['subject']['reference']
        assert ref.startswith('Patient/session-')
        await main.run_inference_cycle()
        assert room.latest_diagnostic['subject']['reference']==ref
        return ref
    assert asyncio.run(register())!=asyncio.run(register())
