"""Every container image we pull is pinned to one exact build (its sha256 digest).

A tag such as python:3.12-slim-trixie points to a new image every few weeks, so the same commit could
build differently tomorrow, or pull something nobody has scanned. This check reads every place that
names an image: Dockerfiles, the compose file, cloudbuild.yaml, CI workflows and shell scripts.

    python scripts/image_pins.py             fail on an image without a digest, or a tag with two digests
    python scripts/image_pins.py --update    move every pin to the image its tag names today (needs Docker
                                             and the network), and refresh the Alpine updates (PATCHED_ON)

After --update: rebuild, scripts/scan_images.sh, scripts/compose_smoke.sh, and commit the new pins in one
change. A new Python line (3.12 to 3.13) is not a pin move: docs/security/dependency-management.md, section 2.
"""
from __future__ import annotations

import datetime
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "build", "dist", "research"}
# Built here, never pulled. Google's own build-step images run inside Google's build service, which
# already has to be trusted, and its machines keep the current one cached.
EXEMPT = re.compile(r"^(pulseai-[a-z]+:local|scratch|gcr\.io/cloud-builders/.+)$")

REF = r"[a-z0-9][\w./-]*(?::[\w.-]+)?(?:@sha256:[0-9a-f]{64})?"
FROM = re.compile(rf"^\s*FROM\s+(?:--\S+\s+)*({REF})(?:\s+AS\s+(\S+))?", re.I)
COPY_FROM = re.compile(rf"^\s*COPY\s+.*--from=({REF})", re.I)
YAML_IMAGE = re.compile(rf"^\s*-?\s*(?:image|name):\s*[\"']?({REF})[\"']?\s*(?:#.*)?$")
# In shell lines there is no keyword to go by, so look for the images we use, by name.
SHELL = re.compile(r"(?<![\w./-])((?:python|node|nginx|eclipse-mosquitto|anchore/\w+|mcr\.microsoft\.com/[\w./-]+):[\w.-]+(?:@sha256:[0-9a-f]{64})?)")


def _files(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or SKIP_DIRS & set(rel.parts[:-1]):
            continue
        if path.name.startswith("Dockerfile"):
            yield path, "docker"
        elif path.name.startswith(("docker-compose", "cloudbuild")) and path.suffix in (".yml", ".yaml"):
            yield path, "yaml"
        elif path.suffix == ".sh" or ".github" in rel.parts:
            yield path, "shell"


def references(root: Path) -> list[tuple[str, int, str]]:
    """(file, line, image reference) for every image that has to be pulled."""
    found = []
    for path, kind in _files(root):
        stages: set[str] = set()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            refs = []
            if kind == "docker":
                if m := FROM.match(line):
                    refs = [] if m[1].lower() in stages else [m[1]]
                    stages.add((m[2] or "").lower())
                elif m := COPY_FROM.match(line):
                    refs = [] if m[1].lower() in stages or m[1].isdigit() else [m[1]]
            elif kind == "yaml" and (m := YAML_IMAGE.match(line)):
                # `name:` also names other things (the compose project); an image has a tag, digest or path.
                refs = [m[1]] if re.search(r"[:/@]", m[1]) or line.lstrip(" -").startswith("image") else []
            elif kind == "shell":
                refs = SHELL.findall(line)
            found += [(path.relative_to(root).as_posix(), number, ref) for ref in refs if not EXEMPT.match(ref)]
    return found


def problems(root: Path) -> list[str]:
    out, digests = [], {}
    for file, line, ref in references(root):
        tag, _, digest = ref.partition("@")
        if not digest:
            out.append(f"{file}:{line}: {ref} has no digest")
        elif digests.setdefault(tag, digest) != digest:
            out.append(f"{file}:{line}: {tag} is pinned to a second, different digest")
    return out


def rewrite(root: Path, resolve, today: str) -> list[str]:
    """Point every reference at the digest `resolve(tag)` returns. Returns the files that changed."""
    wanted = {ref.partition("@")[0] for _, _, ref in references(root)}
    digests = {tag: resolve(tag) for tag in sorted(wanted)}
    changed = []
    for path, _ in _files(root):
        old = new = path.read_text(encoding="utf-8")
        for tag, digest in digests.items():
            new = re.sub(rf"(?<![\w./-]){re.escape(tag)}(?:@sha256:[0-9a-f]{{64}})?(?![\w.@-])", f"{tag}@{digest}", new)
        new = re.sub(r"^(ARG PATCHED_ON=).*$", rf"\g<1>{today}", new, flags=re.M)
        if new != old:
            path.write_text(new, encoding="utf-8")
            changed.append(path.relative_to(root).as_posix())
    return changed


def _registry_digest(tag: str) -> str:
    out = subprocess.run(["docker", "buildx", "imagetools", "inspect", tag, "--format", "{{.Manifest.Digest}}"],
                         check=True, capture_output=True, text=True).stdout.strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", out):
        raise SystemExit(f"no digest for {tag}: {out!r}")
    return out


def main(argv: list[str]) -> int:
    if argv == ["--update"]:
        for file in rewrite(ROOT, _registry_digest, datetime.date.today().isoformat()):
            print(f"updated {file}")
    elif argv:
        print(__doc__)
        return 2
    found = problems(ROOT)
    for problem in found:
        print(problem)
    if not found:
        refs = references(ROOT)
        print(f"image pins: {len({r[2] for r in refs})} images in {len(refs)} places, all pinned by digest")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
