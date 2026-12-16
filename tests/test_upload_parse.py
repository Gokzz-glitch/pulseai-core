"""In-memory parser boundaries using synthetic samples and metadata only."""
import numpy as np
import pytest

from upload_parse import parse_ecg_file


def apple(samples='1\n' * 3000, metadata='Rate,100 Hz\nUnit,µV\nLead,Lead I'):
    return (metadata + '\n\n' + samples).encode('utf-8-sig')


def test_localised_quoted_metadata_and_decimal_comma():
    data = apple('"1,5"\r\n' * 3000,
                 'Name,Test Person\r\nDOB,2000-01-01\r\n'
                 'Fréquence,"100 HERTZ"\r\nUnité,"µV"\r\nCanal,"Lead I"')
    parsed = parse_ecg_file(data, 'strip.csv')
    assert (parsed.fs, parsed.lead, parsed.source_format) == (100, 'Lead I', 'apple')
    np.testing.assert_array_equal(parsed.samples_uV, np.full(3000, 1.5))
    assert set(vars(parsed)) == {'samples_uV', 'fs', 'source_format', 'lead'}


@pytest.mark.parametrize('metadata,hints,message', [
    ('Rate,100 Hz', {}, 'unit'),
    ('Unit,µV', {}, 'sample rate'),
    ('Rate,99 Hz\nUnit,µV', {}, 'sample rate'),
    ('Rate,2001 Hz\nUnit,µV', {}, 'sample rate'),
    ('Rate,100 Hz\nUnit,µV\nOther,mV', {}, 'Conflicting'),
])
def test_metadata_requirements(metadata, hints, message):
    with pytest.raises(ValueError, match=message):
        parse_ecg_file(apple(metadata=metadata), 'strip.csv', **hints)


def test_missing_metadata_can_use_explicit_hints():
    assert parse_ecg_file(apple(metadata='Unit,mV'), 'strip.csv', 100).fs == 100
    parsed = parse_ecg_file(apple(metadata='Rate,100 Hz'), 'strip.csv', unit_hint='mV')
    assert parsed.samples_uV[0] == 1000


def test_whitespace_separator_and_trailing_blank_lines():
    data = b'Rate,100 Hz\r\nUnit,uV\r\n \t\r\n' + b'1\r\n' * 3000 + b'\r\n\r\n'
    assert parse_ecg_file(data, 'strip.csv').samples_uV.size == 3000


@pytest.mark.parametrize('seconds', [20, 130])
def test_exact_sample_count_in_error(seconds):
    with pytest.raises(ValueError, match=f'Received {100 * seconds} samples at 100 Hz'):
        parse_ecg_file(apple(samples='1\n' * (100 * seconds)), 'strip.csv')


@pytest.mark.parametrize('token', ['NaN', 'inf', '-inf', '1e900', '1,2,3', '1.2,3'])
def test_reject_nonfinite_or_multiple_columns(token):
    with pytest.raises(ValueError):
        parse_ecg_file((token + '\n' + '1\n' * 3000).encode(), 'strip.txt', 100, 'uV')


def test_file_size_limit():
    with pytest.raises(OverflowError, match='1 MB'):
        parse_ecg_file(b'0' * 1_100_000, 'strip.csv')


def test_generic_requires_both_hints_and_accepts_header():
    data = b'Sample\r\n' + b'0.5\r\n' * 9000 + b'\r\n'
    for fs, unit, message in [(None, 'mV', 'sample rate'), (300, None, 'unit')]:
        with pytest.raises(ValueError, match=message):
            parse_ecg_file(data, 'strip.txt', fs, unit)
    parsed = parse_ecg_file(data, 'strip.txt', 300, 'mV')
    assert parsed.fs == 300 and parsed.source_format == 'generic' and parsed.lead is None
    np.testing.assert_array_equal(parsed.samples_uV, np.full(9000, 500))


@pytest.mark.parametrize('gap', ['\n', '  \n', '\t\n'])
def test_internal_gap_is_not_silently_removed(gap):
    with pytest.raises(ValueError):
        parse_ecg_file(apple(samples='1\n' * 1500 + gap + '2\n' * 1500), 'strip.csv')
