"""Write down the licence of everything in an image, and fail on one we may not ship. scan_images.sh calls it.

    python scripts/licence_report.py <image name> <sbom.json, syft's own format> <texts> <list to write>

<texts> is the image's own /usr/share/licenses folder. The rules differ because an image holds different things
(docs/LICENCES.md):
  Python packages           a licence from ALLOWED, or an entry with a reason in EXCEPTIONS
  libraries inside a wheel  a known licence in BUNDLED; a wheel's own licence field does not mention them
  modules of a Go program   as Python packages, but read from the texts: a Go program does not say its licences
  Debian and Alpine         anything but NEVER, since every Linux image contains GPL programs such as its shell;
                            those run next to our code and are not part of it
A part without a licence fails unless KNOWN names it, and an exception that is no longer needed fails too.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

ALLOWED = {"0BSD", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "CC0-1.0", "ISC", "MIT", "MIT-0", "PSF-2.0", "Unlicense",
           "Zlib"}
# What packages write instead of the SPDX name.
ALIASES = {
    "Apache 2.0": "Apache-2.0", "Apache License 2.0": "Apache-2.0", "BSD 3-Clause OR Apache-2.0": "BSD-3-Clause OR Apache-2.0",
    # paho-mqtt. The Eclipse Distribution License is the 3-clause BSD licence, and the choice is ours.
    "Eclipse Public License v2.0 / Eclipse Distribution License v1.0": "EPL-2.0 OR BSD-3-Clause",
    "BSD": "BSD-2-Clause",      # pyserial (3-clause) and pyasn1-modules (2-clause): texts read on 25 Dec 2026
}
# Licences that reach a service used over the network, or forbid commercial use.
NEVER = re.compile(r"AGPL|SSPL|BUSL|Elastic|Commons-Clause|PolyForm|[-_ ]NC\b|Non-?Commercial", re.I)
OURS = {"pulseai/caddy"}
MPL = "MPL-2.0: only a changed copy of its own files must be published, and we change none"
# last part of the image name: {package: reason}
EXCEPTIONS = {
    "backend": {"certifi": MPL},
    "tls": {"github.com/go-sql-driver/mysql": MPL},
    "monitoring": {f"github.com/hashicorp/{name}": MPL for name in (
        "errwrap", "go-immutable-radix", "go-multierror", "go-sockaddr", "go-version", "golang-lru", "golang-lru/v2",
        "memberlist")},
}
# Packages that syft lists without a readable licence. Read in the images on 25 Dec 2026.
KNOWN = {
    "python": "PSF-2.0",
    "gcc-14-base": "GPL-3.0-or-later WITH GCC-exception-3.1", "libgcc-s1": "GPL-3.0-or-later WITH GCC-exception-3.1",
    "libstdc++6": "GPL-3.0-or-later WITH GCC-exception-3.1",
    "libcrypt1": "LGPL-2.1-or-later", "debian-archive-keyring": "GPL-2.0-or-later",
}
# Programs that no package list mentions: the maker's image has them as plain files, with their texts.
PROGRAMS = {"broker": {"mosquitto": "EPL-2.0 OR BSD-3-Clause"}}
# Libraries that wheels carry in <package>.libs/. quadmath is a separate file that can be replaced, as the LGPL asks.
BUNDLED = {
    "crc32c": "BSD-3-Clause", "openblas64_p": "BSD-3-Clause", "openblasp": "BSD-3-Clause",
    "gfortran": "GPL-3.0-or-later WITH GCC-exception-3.1", "quadmath": "LGPL-2.1-or-later",
}
SYSTEM = {"deb", "apk"}

# How a licence is recognised in a text. The MPL names the GNU licences only to say what its files may be combined with.
MPL_NAMES_GNU = "means either the GNU General Public License, Version 2.0, the GNU Lesser General Public License, " \
                "Version 2.1, the GNU Affero General Public License, Version 3.0, or any later versions of those licenses."
WORDING = {
    "Apache-2.0": r"Apache License,? Version 2\.0",
    "MIT": r"Permission is hereby granted, free of charge, to any person obtaining a copy",
    "BSD-3-Clause": r"Redistributions? in binary form.*?used to endorse or promote",
    "BSD-2-Clause": r"Redistributions? in binary form(?!.*used to endorse or promote)",
    "ISC": r"Permission to use, copy, modify,? and(/or)? distribute",
    "MPL-2.0": r"Mozilla Public License,? (Version |v\. ?)2\.0",
    "CC0-1.0": r"CC0 1\.0 Universal", "Unlicense": r"free and unencumbered software released into the public domain",
    "AGPL": r"GNU Affero", "LGPL": r"GNU (Lesser|Library)", "GPL": r"GNU General Public",
    "EPL": r"Eclipse Public License", "CDDL": r"Common Development and Distribution License",
    "BUSL-1.1": r"Business Source License", "SSPL-1.0": r"Server Side Public License",
    "Elastic-2.0": r"Elastic License", "Commons-Clause": r"Commons Clause", "PolyForm": r"PolyForm",
    "CC-BY-NC": r"Creative Commons.*?Non-?Commercial",
}


def recognise(text: str) -> str:
    """The licences whose wording is in a text, joined with AND. Empty when there is none we know."""
    plain = re.sub(r"\s+", " ", re.sub(r"(?m)^\s*(//|[#*>])", " ", text)).replace(MPL_NAMES_GNU, "")
    return " AND ".join(name for name, wording in WORDING.items() if re.search(wording, plain, re.I))


def module_licences(texts: Path, modules: set[str]) -> dict[str, set[str]]:
    """What the texts in <texts>/<program>/<module>/... say, by module. A NOTICE holds credits and no licence."""
    found = collections.defaultdict(set)
    for path in sorted(texts.glob("*/**/*")):
        folder = path.relative_to(texts).parts[1:-1]
        module = next((name for n in range(len(folder), 0, -1) if (name := "/".join(folder[:n])) in modules), None)
        if module and path.is_file() and not path.name.startswith("NOTICE"):
            found[module].add(recognise(path.read_text(encoding="utf-8", errors="replace"))
                              or f"a text nobody has read: {path.relative_to(texts)}")
    return found


def allowed(expression: str) -> bool:
    """True when an SPDX expression can be met with ALLOWED alone. One with brackets needs an alias."""
    return any(all(name.strip() in ALLOWED for name in choice.split(" AND "))
               for choice in ALIASES.get(expression, expression).split(" OR "))


def bundled(package: dict) -> list[str]:
    """Names of the libraries in a wheel's .libs folder: libgfortran-040039e1.so.5.0.0 is gfortran."""
    files = [f["path"] for f in (package.get("metadata") or {}).get("files") or [] if ".libs/" in f["path"]]
    return sorted({re.sub(r"^lib|(-|\.so).*$", "", path.rsplit("/", 1)[1]) for path in files})


def report(image: str, sbom: dict, texts: Path) -> tuple[list[str], list[str], bool]:
    """Lines to print, the full list, and whether the image passes."""
    part = image.rsplit("-", 1)[-1]
    exceptions = EXCEPTIONS.get(part, {})
    failures, used, counts, full = set(), set(), collections.Counter(), set()
    go = module_licences(texts, {p["name"] for p in sbom["artifacts"] if p["type"] == "go-module"} | {"std"})
    for package in sbom["artifacts"]:
        name, kind = package["name"], package["type"]
        found = {entry.get("spdxExpression") or entry["value"] for entry in package.get("licenses") or []}
        if kind == "go-module":
            found = go["std" if name == "stdlib" else name]     # Go's own library, which is in every Go program
        readable = sorted(value for value in found if not value.startswith("sha256:"))
        if not readable:
            readable = [KNOWN[name]] if name in KNOWN else ["ours, see LICENSE"] if name in OURS else []
        full.add(f"{kind:9} {name} {package.get('version') or '-'}: {'; '.join(readable) or 'UNKNOWN'}")
        counts[kind] += 1
        what = f"{name}: {'; '.join(readable)}"
        if not readable:
            failures.add(f"{name} ({kind}) has no licence that can be read")
        elif any(NEVER.search(value) for value in readable):
            failures.add(what)
        elif kind in ("python", "go-module") and name not in OURS and not all(allowed(value) for value in readable):
            if name in exceptions and all(value == "MPL-2.0" or allowed(value) for value in readable):
                used.add(name)
            else:
                failures.add(what)
        elif kind not in SYSTEM | {"python", "go-module"} and name not in KNOWN:
            failures.add(f"{name}: there is no rule for a package of the kind {kind}")
        for library in bundled(package):
            full.add(f"library   {library} (inside {name}): {BUNDLED.get(library, 'UNKNOWN')}")
            if library not in BUNDLED:
                failures.add(f"{library}, a library inside {name}, is not in BUNDLED")
    if not counts:
        failures.add("no packages found, so nothing was checked")
    for name, licence in PROGRAMS.get(part, {}).items():
        full.add(f"program   {name}: {licence}")
        if not any((texts / name).glob("*")):
            failures.add(f"{name}: its licence texts are not in the image")
    failures |= {f"the exception for {name} is no longer needed, delete it" for name in exceptions.keys() - used}
    lines = ["  " + ", ".join(f"{kind} {number}" for kind, number in sorted(counts.items()))]
    reasons = collections.defaultdict(list)
    for name in sorted(used):
        reasons[exceptions[name]].append(name)
    lines += [f"  accepted: {', '.join(names)}, {reason}" for reason, names in reasons.items()]
    lines += [f"  NOT ALLOWED  {failure}" for failure in sorted(failures)]
    return lines, sorted(full), not failures


def main(argv: list[str]) -> int:
    image, source, texts, target = argv
    with open(source, encoding="utf-8") as f:
        lines, full, ok = report(image, json.load(f), Path(texts))
    with open(target, "w", encoding="utf-8") as f:
        f.write("\n".join(full) + "\n")
    print(f"{'PASS' if ok else 'FAIL'}  {image}: licences, full list in {target}")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
