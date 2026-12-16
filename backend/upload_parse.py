"""Parse a single ECG channel. Errors must never echo uploaded text."""
from dataclasses import dataclass
import csv
from decimal import Decimal
import math
import re

import numpy as np

MAX_BYTES = 1_000_000
RATE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:Hz|hertz)", re.I)
VALUE = re.compile(r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?")
UNITS = {"uv": 1, "μv": 1, "mv": 1000}


@dataclass(frozen=True)
class ParsedStrip:
    samples_uV: np.ndarray
    fs: float
    source_format: str
    lead: str | None


def parse_ecg_file(data: bytes, filename: str, fs_hint: float | None = None,
                   unit_hint: str | None = None) -> ParsedStrip:
    if len(data) > MAX_BYTES:
        raise OverflowError("Recording exceeds 1 MB.")
    if not filename.lower().endswith((".csv", ".txt")):
        raise ValueError("Choose a CSV or TXT recording.")
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n").strip()
    except UnicodeDecodeError:
        raise ValueError("Expected UTF-8 text.") from None

    # Inspect only recognized *values* in the preamble, independent of locale.
    # A separator may contain horizontal whitespace. Never skip gaps
    # within the sample body, since that would change the timing.
    separator = re.search(r"\n[ \t]*\n", text)
    sep = separator is not None
    meta, body = (text[:separator.start()], text[separator.end():]) if separator else ("", text)
    rate = unit = lead = None
    if sep:
        if len(meta) > 16384:
            raise ValueError("Invalid recording header.")
        for row in csv.reader(meta.splitlines()):
            if len(row) != 2:
                continue
            value = row[1].strip()
            match = RATE.fullmatch(value)
            if match:
                if rate is not None:
                    raise ValueError("Multiple sample rates.")
                rate = float(match[1].replace(",", "."))
            elif value.casefold() in UNITS:
                if unit and UNITS[unit] != UNITS[value.casefold()]:
                    raise ValueError("Conflicting recording units.")
                unit = value.casefold()
            elif value.casefold() == "lead i":
                lead = "Lead I"
        if not (rate or unit or lead):
            raise ValueError("Unrecognized recording header.")
    # Manual metadata and embedded measurements must agree when both exist.
    if rate is not None and fs_hint is not None and rate != fs_hint:
        raise ValueError("Sample rate conflicts with the recording header.")
    if unit is not None and unit_hint is not None and UNITS.get(unit_hint.strip().casefold()) != UNITS[unit]:
        raise ValueError("Unit conflicts with the recording header.")
    fs = rate if rate is not None else fs_hint
    if fs is None or not 100 <= fs <= 2000:
        raise ValueError("Supply the sample rate (fs) between 100 and 2000 Hz.")
    scale = UNITS.get(unit or (unit_hint or "").strip().casefold())
    if scale is None:
        raise ValueError("Supply the recording unit (uV or mV).")
    values = []
    for i, row in enumerate(body.strip().splitlines()):
        token = row.strip()
        if token.startswith('"') and token.endswith('"'):
            token = token[1:-1].strip()
        if not VALUE.fullmatch(token):
            if (i == 0 and not sep and re.fullmatch(r"[A-Za-z][\w ()µμ./-]*", token)
                    and token.lower() not in {"nan", "inf", "infinity"}):
                continue
            raise ValueError("Expected one finite sample per line.")
        sample = float(token.replace(",", ".")) * scale
        if not math.isfinite(sample) or abs(sample) > 1e9:
            raise ValueError("Invalid sample magnitude.")
        values.append(sample)
    # Derive inclusive count limits from the decimal rate. Rounding a
    # duration to two places can make a rejected recording look valid.
    rate_decimal = Decimal(str(fs))
    lower = math.ceil(30 * rate_decimal)
    upper = math.floor(120 * rate_decimal)
    if not lower <= len(values) <= upper:
        raise ValueError(
            f"Received {len(values)} samples at {rate_decimal.normalize():f} Hz. "
            f"Use {lower} to {upper} samples (30 to 120 seconds)."
        )
    # Match replay's 1000 units/mV. rhythm uses relative rail occupancy and
    # rejects flat strips (span <= 1e-9 or <= 3 distinct rounded values).
    return ParsedStrip(np.asarray(values), fs, "apple" if sep else "generic", lead)
