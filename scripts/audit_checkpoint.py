"""Offline PULSEAI audit continuity checks. Use a stopped writer and trusted external receipts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat


def require(condition, message):
    if not condition:
        raise ValueError(message)


def distinct(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON field")
    return result


def stamp(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def inspect_log(path, previous=None):
    if previous is not None:
        require(type(previous) is dict and set(previous) == {"format", "records", "sha256"}
                and previous["format"] == "pulse-audit-v1"
                and type(previous["records"]) is int and previous["records"] > 0
                and isinstance(previous["sha256"], str)
                and re.fullmatch("[0-9a-f]{64}", previous["sha256"]), "invalid receipt")
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode), "expected regular log")
    digest = hashlib.sha256()
    head = "0" * 64
    count = 0
    with path.open("rb") as stream:
        require(stamp(os.fstat(stream.fileno())) == stamp(before), "log changed")
        for count, raw in enumerate(stream, 1):
            require(raw.endswith(b"\n"), "partial record")
            row = json.loads(raw.decode("utf-8"), object_pairs_hook=distinct)
            require(type(row) is dict and row.get("prev_hash") == head, "broken chain")
            claimed = row.pop("hash", None)
            body = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)
            head = hashlib.sha256(body.encode()).hexdigest()
            require(claimed == head, "invalid record hash")
            digest.update(raw)
            if previous and count == previous["records"]:
                require(previous["sha256"] == digest.hexdigest(), "checkpoint mismatch")
        require(stamp(os.fstat(stream.fileno())) == stamp(before), "log changed")
    require(stamp(path.lstat()) == stamp(before), "log changed")
    require(count > 0, "empty log")
    require(not previous or count >= previous["records"], "log shorter than checkpoint")
    return {"format": "pulse-audit-v1", "records": count, "sha256": digest.hexdigest()}


def save(path, receipt):
    with path.open("x", encoding="ascii") as out:
        out.write(json.dumps(receipt, sort_keys=True) + "\n")
        out.flush()
        os.fsync(out.fileno())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--previous", type=Path)
    source.add_argument("--initialize", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.initialize and not args.out:
        parser.error("initialization requires a new output file")
    try:
        prior = None
        if args.previous:
            prior = json.loads(args.previous.read_text("ascii"), object_pairs_hook=distinct)
            require(type(prior) is dict, "invalid receipt")
        receipt = inspect_log(args.log, prior)
        if args.out:
            save(args.out, receipt)
    except (ValueError, OSError, RecursionError, OverflowError):
        parser.exit(1, "Audit check failed. Preserve the log and existing receipts for review.\n")
    print("Baseline created" if args.initialize else "Continuity verified", receipt["records"])


if __name__ == "__main__":
    main()
