import pytest
from upload_parse import parse_ecg_file

STRIP = b"Rate,100 Hz\nUnit,mV\n\n" + b"0.12\n" * 3000


@pytest.mark.parametrize("rate,unit", [(200,"mV"), (100,"uV"), (100,"unknown"), (float("nan"),"mV")])
def test_contradictory_upload_fields(rate, unit):
    with pytest.raises(ValueError, match="recording"):
        parse_ecg_file(STRIP, "sample.csv", rate, unit)


@pytest.mark.parametrize("rate,unit", [(None,None), (100,"mV"), (100," MV ")])
def test_consistent_fields(rate, unit):
    out = parse_ecg_file(STRIP, "sample.csv", rate, unit)
    assert out.fs == 100 and out.samples_uV[0] == 120


@pytest.mark.parametrize("rate,low,high", [(200,6000,24000),(200.01,6001,24001),(512,15360,61440),(2000,60000,240000)])
def test_count_edges(rate, low, high):
    for count in (low, high):
        assert len(parse_ecg_file(b"0\n"*count, "lab.csv", rate, "uV").samples_uV) == count
    for count in (low-1, high+1):
        with pytest.raises(ValueError) as error:
            parse_ecg_file(b"0\n"*count, "lab.csv", rate, "uV")
        assert f"Received {count} samples" in str(error.value)
        assert f"Use {low} to {high} samples" in str(error.value)
