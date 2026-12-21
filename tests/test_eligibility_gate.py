"""Truth table for backend/eligibility.py::check_subject (CONTRACTS C3, GAP-14).

Pure unit tests: no app, no I/O.
"""
import math
from types import SimpleNamespace

import pytest

import eligibility as el
from eligibility import check_subject, subject_from_patient


def subj(age=40, device="none"):
    return {"age_years": age, "implanted_device": device}


def prod(subject):
    return check_subject(subject, production=True, demo_mode=False)


def dev(subject):
    return check_subject(subject, production=False, demo_mode=False)


# --- age: both modes refuse the same ages when a subject is supplied -----------------

@pytest.mark.parametrize("age,code", [
    (0, "age_below_18"),
    (1, "age_below_18"),
    (17, "age_below_18"),
    (17.99, "age_below_18"),
    (111, "age_above_110"),
    (110.5, "age_above_110"),
    (10 ** 9, "age_above_110"),
])
@pytest.mark.parametrize("mode", [prod, dev])
def test_out_of_range_ages_are_refused(age, code, mode):
    r = mode(subj(age))
    assert r.ok is False and r.code == code
    assert r.reason == "population_not_evaluated"
    assert r.confirmed is False and r.exempt is None


@pytest.mark.parametrize("age", [18, 18.0, 40, 109, 110, 110.0])
@pytest.mark.parametrize("mode", [prod, dev])
def test_adult_ages_with_no_device_are_confirmed(age, mode):
    r = mode(subj(age))
    assert r.ok is True and r.reason is None and r.code == ""
    assert r.confirmed is True


@pytest.mark.parametrize("age", [-1, -0.5, float("nan"), float("inf"), float("-inf"),
                                 "45", "forty", "", [], {}, True, False])
@pytest.mark.parametrize("mode", [prod, dev])
def test_unreadable_age_is_refused_in_both_modes(age, mode):
    r = mode(subj(age))
    assert r.ok is False and r.code == "age_invalid"


def test_missing_age_is_refused_in_production_only():
    for s in ({"implanted_device": "none"}, {"age_years": None, "implanted_device": "none"}):
        r = prod(s)
        assert (r.ok, r.code) == (False, "age_missing")
        d = dev(s)
        assert d.ok is True and d.confirmed is False and d.exempt is None


# --- device ------------------------------------------------------------------------------

@pytest.mark.parametrize("device,code", [("pacemaker", "device_pacemaker"), ("icd", "device_icd")])
@pytest.mark.parametrize("mode", [prod, dev])
def test_pacemaker_and_icd_are_always_refused(device, code, mode):
    r = mode(subj(40, device))
    assert r.ok is False and r.code == code and r.reason == "population_not_evaluated"


@pytest.mark.parametrize("device", ["PACEMAKER", " Icd ", "Pacemaker"])
def test_device_matching_ignores_case_and_whitespace(device):
    assert dev(subj(40, device)).ok is False


def test_unknown_device_is_refused_in_production_allowed_unconfirmed_in_development():
    r = prod(subj(40, "unknown"))
    assert (r.ok, r.code) == (False, "device_unknown")
    d = dev(subj(40, "unknown"))
    assert d.ok is True and d.confirmed is False


def test_missing_device_is_unknown():
    s = {"age_years": 40}
    assert (prod(s).ok, prod(s).code) == (False, "device_unknown")
    d = dev(s)
    assert d.ok is True and d.confirmed is False


@pytest.mark.parametrize("device", ["defibrillator", "none-ish", "", "0", 0, 1, True, ["none"], {"a": 1}])
@pytest.mark.parametrize("mode", [prod, dev])
def test_garbage_device_is_refused_in_both_modes(device, mode):
    r = mode(subj(40, device))
    assert r.ok is False and r.code == "device_invalid"


def test_pacemaker_wins_over_other_problems():
    # An excluded device is reported even if the age is also unreadable or missing.
    assert prod({"age_years": "x", "implanted_device": "pacemaker"}).code == "device_pacemaker"
    assert dev({"implanted_device": "icd"}).code == "device_icd"
    # A child with a pacemaker: the device is reported first, either way it is refused.
    assert prod(subj(5, "pacemaker")).ok is False


# --- no subject, demo mode, malformed subject ------------------------------------------

def test_no_subject_in_production_is_refused():
    r = check_subject(None, production=True, demo_mode=False)
    assert (r.ok, r.code) == (False, "subject_missing")


def test_no_subject_in_development_is_exempt_and_unconfirmed():
    r = check_subject(None, production=False, demo_mode=False)
    assert r.ok is True and r.confirmed is False and r.exempt == el.EXEMPT_DEV_NO_SUBJECT


@pytest.mark.parametrize("production", [True, False])
@pytest.mark.parametrize("subject", [None, subj(40), subj(5, "pacemaker"), {}, "garbage", 7])
def test_demo_replay_is_exempt_whatever_the_session_holds(production, subject):
    r = check_subject(subject, production=production, demo_mode=True)
    assert r.ok is True and r.confirmed is False and r.exempt == el.EXEMPT_REPLAY


@pytest.mark.parametrize("production", [True, False])
@pytest.mark.parametrize("subject", ["adult", 40, [subj()], (40, "none"), True])
def test_non_mapping_subject_is_refused_in_both_modes(production, subject):
    r = check_subject(subject, production=production, demo_mode=False)
    assert (r.ok, r.code) == (False, "subject_invalid")


def test_empty_subject_dict_means_declared_nothing():
    assert prod({}).ok is False
    d = dev({})
    assert d.ok is True and d.confirmed is False and d.exempt is None


# --- refusal text and shape --------------------------------------------------------------

def test_refusal_body_is_exactly_status_reason_detail_without_category():
    r = prod(subj(5))
    body = el.refusal_body(r)
    assert set(body) == {"status", "reason", "detail"}
    assert body["status"] == "not_analysed"
    assert body["reason"] == "population_not_evaluated"
    assert "category" not in body


def test_detail_never_echoes_the_age_or_makes_a_clinical_claim():
    for age in (5, 17, 111, 250):
        d = prod(subj(age)).detail
        assert str(age) not in d.replace("18", "").replace("110", "")
        assert "No rhythm result is produced" in d
    for code in el._DETAIL:
        text = el._DETAIL[code]
        for banned in ("certified", "approved", "cleared", "compliant", "clinical-grade", "production-ready"):
            assert banned not in text.lower()


def test_eligibility_is_immutable():
    r = prod(subj())
    with pytest.raises(Exception):
        r.ok = False  # type: ignore[misc]


# --- session helper, tolerant of A04's structure --------------------------------------------

def test_subject_from_none_is_none():
    assert subject_from_patient(None) is None


def test_subject_from_new_style_object_and_dict():
    o = SimpleNamespace(age_years=33, implanted_device="none", consent_id="c1", label=None)
    assert subject_from_patient(o) == {"age_years": 33, "implanted_device": "none"}
    assert subject_from_patient({"age_years": 33, "implanted_device": "icd"}) == {
        "age_years": 33, "implanted_device": "icd"}


def test_subject_from_legacy_patient_session_uses_age():
    legacy = SimpleNamespace(patient_id="p", name="n", age=61)
    assert subject_from_patient(legacy) == {"age_years": 61, "implanted_device": None}
    assert prod(subject_from_patient(legacy)).code == "device_unknown"
    assert dev(subject_from_patient(legacy)).ok is True


def test_subject_from_object_without_the_fields_is_declared_nothing_not_no_session():
    s = subject_from_patient(SimpleNamespace(consent_id="c"))
    assert s == {"age_years": None, "implanted_device": None}
    assert prod(s).ok is False


def test_subject_from_nested_subject():
    o = SimpleNamespace(consent_id="c", subject={"age_years": 20, "implanted_device": "none"})
    assert prod(subject_from_patient(o)).confirmed is True


def test_age_years_wins_over_legacy_age():
    o = SimpleNamespace(age_years=12, age=40, implanted_device="none")
    assert dev(subject_from_patient(o)).code == "age_below_18"


def test_nan_age_never_passes():
    assert not math.isfinite(float("nan"))
    assert prod(subj(float("nan"))).ok is False


# --- audit de-duplication -------------------------------------------------------------------

class _Audit:
    def __init__(self):
        self.rows = []

    def append(self, event_type, payload):
        self.rows.append((event_type, payload))


def test_live_refusal_is_audited_once_per_change_and_carries_no_identifier():
    log, ra = _Audit(), el.RefusalAudit()
    r = prod(subj(5))
    assert ra.refused(log, r, path="live", key="refA") is True
    assert ra.refused(log, r, path="live", key="refA") is False      # same session, same rule
    assert ra.refused(log, prod(subj(40, "icd")), path="live", key="refA") is True  # rule changed
    assert ra.refused(log, r, path="live", key="refB") is True       # other session
    ra.allowed("live")
    assert ra.refused(log, r, path="live", key="refB") is True       # re-armed after an allowed cycle
    assert len(log.rows) == 4
    for event_type, payload in log.rows:
        assert event_type == "analysis_refused"
        assert set(payload) == {"reason", "code", "path"}
        assert payload["reason"] == "population_not_evaluated"
        assert "refA" not in str(payload) and "refB" not in str(payload)


def test_predict_refusals_are_never_deduplicated():
    log, ra = _Audit(), el.RefusalAudit()
    r = prod(subj(5))
    for _ in range(3):
        assert ra.refused(log, r, path="predict") is True
    assert len(log.rows) == 3
