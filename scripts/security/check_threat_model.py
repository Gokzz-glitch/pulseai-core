#!/usr/bin/env python3
"""Check the cross-references in docs/security/cybersecurity-file/ and SECURITY.md.

What it verifies (stdlib only, no network):
  * every backticked repository path (a token with a directory part and a known extension, or a trailing slash)
    exists, and every relative markdown link resolves;
  * every `path::name` reference names a test (or, for non-Python files, a string) that is really in that file;
  * in every table that has `Evidence` and `Status` columns: IMPLEMENTED needs a test reference, PARTIAL needs a
    test reference and an OG id, OPEN GAP needs an OG id, N/A needs a reason;
  * every OG id used anywhere is defined in 04-residual-risk.md, and none is defined twice;
  * in 02-threat-model.md every boundary TB1..TBn has at least one row for each STRIDE letter, IDs are unique and
    the STRIDE column agrees with the ID;
  * none of the words the project must not use about itself appears in those documents.

It proves that a cited test exists. It does not prove the test is sufficient or that it passes: run pytest for that.

Usage: python scripts/security/check_threat_model.py [--root DIR] [--json] [--boundaries N]
Exit code 0 when no problem is found, 1 otherwise, 2 on a usage error.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DOC_DIR = "docs/security/cybersecurity-file"
EXTRA_DOCS = ("SECURITY.md",)
THREAT_FILE = "02-threat-model.md"
RESIDUAL_FILE = "04-residual-risk.md"
STRIDE_LETTERS = "STRIDE"
FORBIDDEN = ("certified", "compliant", "secure by design", "unhackable", "production-ready", "clinical-grade")
PATH_EXTS = (".py", ".md", ".json", ".jsonl", ".yml", ".yaml", ".sh", ".conf", ".ino", ".ts", ".tsx", ".h", ".example",
             ".lock", ".txt", ".toml", ".ps1", ".cfg", ".ini")
STATUS_WORDS = ("IMPLEMENTED", "PARTIAL", "OPEN GAP", "N/A")

BACKTICK = re.compile(r"`([^`\n]+)`")
OG_ID = re.compile(r"\bOG-\d{2}\b")
MD_LINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)\)")
THREAT_ID = re.compile(r"^TB(\d+)-([STRIDE])\d*$")


def _blank_fences(text: str) -> list[str]:
    """Lines of text with fenced code blocks blanked (line numbers are preserved)."""
    out, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            out.append("")
        else:
            out.append("" if fenced else line)
    return out


def _cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def parse_tables(lines: list[str]) -> list[dict]:
    """Markdown tables: [{"header": [...], "rows": [(lineno, [cells])]}]."""
    tables, i = [], 0
    while i < len(lines) - 1:
        head, sep = lines[i], lines[i + 1]
        if head.lstrip().startswith("|") and re.match(r"^\s*\|?\s*:?-{3,}", sep) and "|" in sep:
            table = {"header": _cells(head), "rows": []}
            j = i + 2
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                table["rows"].append((j + 1, _cells(lines[j])))
                j += 1
            tables.append(table)
            i = j
        else:
            i += 1
    return tables


def classify(token: str):
    """Return ("test", path, name), ("path", path) or None for a backticked token."""
    tok = token.strip()
    if "::" in tok:
        path, name = tok.split("::", 1)
        if path and " " not in path and "/" in path and not any(c in path for c in "*<>${}"):
            return ("test", path, name.strip())
        return None
    if " " in tok or (tok.startswith(("/", "-", "~", ".")) and not tok.startswith(".github/")) \
            or any(c in tok for c in "*<>${}%="):
        return None
    if "/" not in tok:
        return None
    if tok.endswith("/") or tok.lower().endswith(PATH_EXTS):
        return ("path", tok)
    return None


def _check_ref(root: Path, ref) -> str | None:
    """None when the reference resolves, otherwise a message."""
    path = root / ref[1]
    if ref[0] == "path":
        if ref[1].endswith("/"):
            return None if path.is_dir() else f"directory does not exist: {ref[1]}"
        return None if path.is_file() else f"file does not exist: {ref[1]}"
    _, rel, name = ref
    if not path.is_file():
        return f"test file does not exist: {rel}"
    text = path.read_text(encoding="utf-8", errors="replace")
    if rel.endswith(".py"):
        if re.search(r"^\s*(?:async\s+)?def\s+" + re.escape(name) + r"\s*\(", text, re.M):
            return None
        return f"{rel} defines no function named {name}"
    return None if name in text else f"{rel} does not contain the text {name!r}"


def _tokens(lines: list[str]):
    for n, line in enumerate(lines, 1):
        for m in BACKTICK.finditer(line):
            ref = classify(m.group(1))
            if ref:
                yield n, ref


def check(root: Path, boundaries: int = 6) -> dict:
    root = Path(root)
    problems: list[dict] = []
    stats = {"documents": 0, "path_refs": 0, "test_refs": 0, "table_rows_checked": 0, "threat_rows": 0,
             "boundaries": 0, "og_defined": 0}

    def bad(file: str, line: int, kind: str, msg: str) -> None:
        problems.append({"file": file, "line": line, "kind": kind, "message": msg})

    doc_dir = root / DOC_DIR
    docs = sorted(doc_dir.glob("*.md")) if doc_dir.is_dir() else []
    docs += [root / p for p in EXTRA_DOCS if (root / p).is_file()]
    if not doc_dir.is_dir():
        bad(DOC_DIR, 0, "missing", "documentation directory not found")
    for need in (THREAT_FILE, RESIDUAL_FILE):
        if not (doc_dir / need).is_file():
            bad(f"{DOC_DIR}/{need}", 0, "missing", "required document not found")

    texts = {}
    for d in docs:
        rel = d.relative_to(root).as_posix()
        texts[rel] = d.read_text(encoding="utf-8", errors="replace")
    stats["documents"] = len(texts)

    # OG definitions: first cell of a table row in the residual-risk document.
    defined: dict[str, int] = {}
    res_rel = f"{DOC_DIR}/{RESIDUAL_FILE}"
    if res_rel in texts:
        for table in parse_tables(_blank_fences(texts[res_rel])):
            for lineno, cells in table["rows"]:
                first = cells[0].strip("*` ") if cells else ""
                if re.fullmatch(r"OG-\d{2}", first):
                    if first in defined:
                        bad(res_rel, lineno, "duplicate_og", f"{first} is defined twice")
                    defined[first] = lineno
    stats["og_defined"] = len(defined)

    seen_threat_ids: dict[str, int] = {}
    coverage: dict[int, set] = {}

    for rel, text in texts.items():
        lines = _blank_fences(text)

        for n, ref in _tokens(lines):
            stats["test_refs" if ref[0] == "test" else "path_refs"] += 1
            msg = _check_ref(root, ref)
            if msg:
                bad(rel, n, "broken_reference", msg)

        for n, line in enumerate(lines, 1):
            for m in MD_LINK.finditer(line):
                target = m.group(1)
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target = target.split("#", 1)[0]
                if target and not (root / rel).parent.joinpath(target).exists():
                    bad(rel, n, "broken_link", f"markdown link does not resolve: {target}")
            if rel != res_rel:
                for og in OG_ID.findall(line):
                    if og not in defined:
                        bad(rel, n, "unknown_og", f"{og} is not defined in {RESIDUAL_FILE}")
            else:
                for og in OG_ID.findall(line):
                    if og not in defined:
                        bad(rel, n, "unknown_og", f"{og} is used but never defined as a table row")
            low = line.lower()
            for phrase in FORBIDDEN:
                if re.search(r"(?<![\w-])" + re.escape(phrase) + r"(?![\w-])", low):
                    bad(rel, n, "forbidden_phrase", f"the phrase {phrase!r} must not appear")

        for table in parse_tables(lines):
            head = [h.strip().lower() for h in table["header"]]
            if "evidence" not in head or "status" not in head:
                continue
            ie, ist = head.index("evidence"), head.index("status")
            iid = head.index("id") if "id" in head else None
            ist_letter = head.index("stride") if "stride" in head else None
            for lineno, cells in table["rows"]:
                if len(cells) != len(head):
                    bad(rel, lineno, "bad_row", f"row has {len(cells)} cells, header has {len(head)}")
                    continue
                stats["table_rows_checked"] += 1
                status_raw = cells[ist].strip("*` ")
                status = status_raw.upper()
                word = next((w for w in STATUS_WORDS if status.startswith(w)), None)
                if word is None:
                    bad(rel, lineno, "bad_status", f"status must start with one of {STATUS_WORDS}: {status_raw!r}")
                    continue
                refs = [classify(m.group(1)) for m in BACKTICK.finditer(cells[ie])]
                refs = [r for r in refs if r]
                n_tests = sum(1 for r in refs if r[0] == "test")
                ogs = OG_ID.findall(status_raw)
                if word == "IMPLEMENTED" and n_tests < 1:
                    bad(rel, lineno, "no_test", "IMPLEMENTED needs at least one path::test_name reference")
                if word == "PARTIAL" and (n_tests < 1 or not ogs):
                    bad(rel, lineno, "partial_incomplete",
                        "PARTIAL needs at least one path::test_name reference and at least one OG id in the status")
                if word == "OPEN GAP" and not ogs:
                    bad(rel, lineno, "gap_without_og", "OPEN GAP needs an OG id in the status")
                if word == "N/A" and not re.search(r"N/A\W+\w", status_raw, re.I):
                    bad(rel, lineno, "na_without_reason", "N/A needs a reason in parentheses")
                if rel.endswith(THREAT_FILE) and iid is not None:
                    tid = cells[iid].strip("*` ")
                    stats["threat_rows"] += 1
                    mt = THREAT_ID.match(tid)
                    if not mt:
                        bad(rel, lineno, "bad_id", f"threat id must look like TB1-S or TB1-S2: {tid!r}")
                        continue
                    if tid in seen_threat_ids:
                        bad(rel, lineno, "duplicate_id", f"{tid} already used on line {seen_threat_ids[tid]}")
                    seen_threat_ids[tid] = lineno
                    letter = mt.group(2)
                    if ist_letter is not None and cells[ist_letter].strip("*` ") != letter:
                        bad(rel, lineno, "stride_mismatch", f"{tid}: STRIDE column disagrees with the id")
                    coverage.setdefault(int(mt.group(1)), set()).add(letter)

    if f"{DOC_DIR}/{THREAT_FILE}" in texts:
        stats["boundaries"] = len(coverage)
        for b in range(1, boundaries + 1):
            missing = [c for c in STRIDE_LETTERS if c not in coverage.get(b, set())]
            if missing:
                bad(f"{DOC_DIR}/{THREAT_FILE}", 0, "stride_coverage",
                    f"boundary TB{b} has no row for: {', '.join(missing)}")
        extra = sorted(b for b in coverage if b > boundaries or b < 1)
        if extra:
            bad(f"{DOC_DIR}/{THREAT_FILE}", 0, "unexpected_boundary", f"unexpected boundary numbers: {extra}")

    return {"ok": not problems, "problems": problems, "stats": stats}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]), help="repository root")
    ap.add_argument("--boundaries", type=int, default=6, help="number of trust boundaries expected (default 6)")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    args = ap.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        print(f"not a directory: {root}", file=sys.stderr)
        return 2
    report = check(root, args.boundaries)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        s = report["stats"]
        print(f"documents={s['documents']} path_refs={s['path_refs']} test_refs={s['test_refs']} "
              f"threat_rows={s['threat_rows']} boundaries={s['boundaries']} og_defined={s['og_defined']}")
        for p in report["problems"]:
            print(f"PROBLEM {p['file']}:{p['line']} [{p['kind']}] {p['message']}")
        print("OK" if report["ok"] else f"{len(report['problems'])} problem(s)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
