"""Release integrity: manifest check, Ed25519 signature check, startup gate (GAP-10).

What this proves, and what it does not
--------------------------------------
release/manifest.json lists SHA-256 hashes of the files that define the screening
result (the algorithm source, its frozen parameters, the replay pack) and of the
files that back the published numbers (evaluation JSONs, frontend lockfile). At
startup the backend re-hashes the files it actually loaded and compares.

* Hashes only: detects accidental or careless change (a hand-edited threshold, a
  half-applied update). It does NOT stop someone who can edit both the file and
  the manifest.
* Hashes plus a valid Ed25519 signature made with the owner's offline private key
  (release/manifest.json.sig, public key release/release_public_key.pem): also shows
  the manifest came from the holder of that key. This is integrity and provenance
  for the owner's own releases. It is not a regulator's certificate, a conformity
  assessment or a clinical validation.

The public key is the trust anchor. If an attacker can write to the deployment they
can replace the key too; keep it on a read-only mount and point
PULSEAI_RELEASE_PUBKEY_PATH at it, and set PULSEAI_REQUIRE_RELEASE_SIGNATURE=1.

The signature is checked here in pure Python (RFC 8032 verification, stdlib only) so a
slim container without the openssl command still verifies. Signing, key generation and
the independent cross-check use the openssl CLI (scripts/release_manifest.py). The
pure-Python verifier is exercised against the RFC 8032 test vectors and against
openssl in tests/test_release_signature.py; it is verification only, never signing.

Environment variables
---------------------
PULSEAI_REQUIRE_RELEASE_MANIFEST  1/0. Default 1 when PULSEAI_DEPLOYMENT_ENV=production,
                                  else 0. When 1, startup fails if the check does not pass.
PULSEAI_RELEASE_MANIFEST_PATH     Manifest file. Default: <repo>/release/manifest.json, then
                                  <backend dir>/release_data/manifest.json (Docker layout).
PULSEAI_RELEASE_PUBKEY_PATH       Ed25519 public key (PEM). Default: release_public_key.pem
                                  beside the manifest.
PULSEAI_REQUIRE_RELEASE_SIGNATURE 1/0, default 0. When 1, a valid signature is mandatory.
"""
from __future__ import annotations

import base64
import binascii
import datetime as _dt
import hashlib
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

SCHEMA = "pulseai-release-manifest/1"
ALGORITHM_ID = "pulseai-rhythm"
BACKEND_DIR = Path(__file__).resolve().parent
REPO_ROOT = BACKEND_DIR.parent

RHYTHM_REL = "backend/rhythm.py"
PARAMS_REL = "backend/rhythm_params.json"
REPLAY_PACK_REL = "backend/replay_data/cinc2017-replay-pack.json"

# Every file the manifest covers: (repo-relative path, role). The list is fixed in code so
# that removing an entry from the manifest is itself a detectable change.
# model_thresholds.json and the CNN weights are not listed: only the legacy ml_model.py
# reads them, and nothing in the API or the rhythm path imports that module (ADR-0001).
MANIFEST_FILES: Tuple[Tuple[str, str], ...] = (
    (RHYTHM_REL, "algorithm"),
    (PARAMS_REL, "parameters"),
    (REPLAY_PACK_REL, "replay_pack"),
    ("test_results/rhythm_eval_cinc2017.json", "evidence"),
    ("test_results/qrs_eval_mitdb.json", "evidence"),
    ("test_results/global_benchmark_report.json", "evidence"),
    ("test_results/training_mitbih_realtime_report.json", "evidence"),
    ("frontend/package-lock.json", "frontend_lockfile"),
)
# Roles the backend loads while running: these are verified at startup. The others
# (evidence JSONs, frontend lockfile) are not in a backend-only container and are checked
# against the full tree by `scripts/release_manifest.py --check`.
RUNTIME_ROLES = frozenset({"algorithm", "parameters", "replay_pack"})

PUBKEY_NAME = "release_public_key.pem"
_ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")


class ManifestError(ValueError):
    """The manifest cannot be built or parsed."""


class ReleaseIntegrityError(RuntimeError):
    """Raised at startup when a required release check fails."""


# --------------------------------------------------------------------------- hashing

def file_sha256(path: Path) -> str:
    """SHA-256 of the file with CRLF folded to LF, so a Windows checkout hashes the same.

    Reproduce by hand with:  tr -d '\\r' < FILE | sha256sum   (identical for files
    that have no bare CR characters, which holds for every file in the manifest).
    """
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj) -> bytes:
    """Deterministic serialisation used for hashing and signing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def manifest_id(content: Mapping) -> str:
    """SHA-256 of the canonical content part: identical for identical release contents."""
    return hashlib.sha256(canonical_json(content)).hexdigest()


_ALGO_RE = re.compile(r'^ALGORITHM_VERSION\s*=\s*"([^"]+)"', re.MULTILINE)


def algorithm_version_from_source(rhythm_py: Path) -> str:
    m = _ALGO_RE.search(Path(rhythm_py).read_text(encoding="utf-8"))
    if not m:
        raise ManifestError(f"ALGORITHM_VERSION not found in {rhythm_py}")
    return m.group(1)


# --------------------------------------------------------------------------- building

def build_content(root: Path) -> dict:
    """The hashed part of the manifest. Contains no timestamps and no host details."""
    root = Path(root)
    files: Dict[str, dict] = {}
    for rel, role in MANIFEST_FILES:
        p = root / rel
        if not p.is_file():
            raise ManifestError(f"required file is missing: {rel}")
        files[rel] = {"role": role, "sha256": file_sha256(p)}
    version = algorithm_version_from_source(root / RHYTHM_REL)
    try:
        declared = json.loads((root / PARAMS_REL).read_text(encoding="utf-8")).get("algorithm")
    except ValueError as exc:
        raise ManifestError(f"{PARAMS_REL} is not valid JSON: {exc}") from exc
    if declared != version:
        raise ManifestError(f"{PARAMS_REL} declares algorithm {declared!r} but "
                            f"{RHYTHM_REL} is {version!r}: bump both together (docs/regulatory/change-control.md)")
    return {"algorithm": {"id": ALGORITHM_ID, "version": version}, "files": files}


def _git(root: Path, *args: str) -> Optional[str]:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                             timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def build_info(root: Path, environ: Optional[Mapping[str, str]] = None) -> dict:
    """Informational build record (not part of content). The date is reproducible: it is
    SOURCE_DATE_EPOCH when set, else the committer date of HEAD, never the wall clock."""
    env = os.environ if environ is None else environ
    commit = _git(root, "rev-parse", "HEAD")
    epoch = env.get("SOURCE_DATE_EPOCH", "").strip() or _git(root, "log", "-1", "--format=%ct") or ""
    date = None
    if epoch.isdigit():
        date = _dt.datetime.fromtimestamp(int(epoch), _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"git_commit": commit, "build_date_utc": date,
            "generator": "scripts/release_manifest.py"}


def build_manifest(root: Path, environ: Optional[Mapping[str, str]] = None) -> dict:
    content = build_content(root)
    return {"schema": SCHEMA, "content": content, "content_sha256": manifest_id(content),
            "build": build_info(root, environ)}


def dump_manifest(manifest: Mapping) -> str:
    """The on-disk form: stable key order, trailing newline. Not the signed bytes."""
    return json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def canonical_manifest_bytes(manifest: Mapping) -> bytes:
    """The bytes that are signed: the whole manifest object, canonical form."""
    return canonical_json(manifest)


def diff_content(stored: Mapping, fresh: Mapping) -> List[str]:
    """Human-readable differences between a stored content part and one rebuilt from a tree."""
    out: List[str] = []
    if stored.get("algorithm") != fresh.get("algorithm"):
        out.append(f"algorithm: manifest {stored.get('algorithm')} != tree {fresh.get('algorithm')}")
    sf, ff = stored.get("files", {}), fresh.get("files", {})
    for rel in sorted(set(sf) | set(ff)):
        if rel not in ff:
            out.append(f"{rel}: listed in manifest but not expected by this release tool")
        elif rel not in sf:
            out.append(f"{rel}: expected but missing from the manifest")
        elif sf[rel] != ff[rel]:
            a, b = sf[rel], ff[rel]
            if a.get("sha256") != b.get("sha256"):
                out.append(f"{rel}: sha256 changed (manifest {str(a.get('sha256'))[:12]}..., "
                           f"tree {str(b.get('sha256'))[:12]}...)")
            else:
                out.append(f"{rel}: role changed ({a.get('role')} -> {b.get('role')})")
    extra = set(stored) - {"algorithm", "files"}
    if extra:
        out.append(f"unexpected keys in content: {sorted(extra)}")
    return out


# --------------------------------------------------------------------------- Ed25519 (verify only)
# RFC 8032 section 5.1 / 6, cofactorless check [S]B == R + [k]A. Public data only, so no
# constant-time requirement. Not a general crypto library: no signing, no key generation.

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _inv(x: int) -> int:
    return pow(x, _P - 2, _P)


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= _P:
        return None
    x2 = (y * y - 1) * _inv(_D * y * y + 1) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


def _point_add(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    aa = (a[1] - a[0]) * (b[1] - b[0]) % _P
    bb = (a[1] + a[0]) * (b[1] + b[0]) % _P
    cc = 2 * a[3] * b[3] * _D % _P
    dd = 2 * a[2] * b[2] % _P
    e, f, g, h = bb - aa, dd - cc, dd + cc, bb + aa
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _point_mul(s: int, pt: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            q = _point_add(q, pt)
        pt = _point_add(pt, pt)
        s >>= 1
    return q


def _point_equal(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int]) -> bool:
    return ((a[0] * b[2] - b[0] * a[2]) % _P == 0) and ((a[1] * b[2] - b[1] * a[2]) % _P == 0)


def _decompress(s: bytes) -> Optional[Tuple[int, int, int, int]]:
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


_GY = 4 * _inv(5) % _P
_GX = _recover_x(_GY, 0)
assert _GX is not None
_BASE = (_GX, _GY, 1, _GX * _GY % _P)


def ed25519_verify(public_key: bytes, signature: bytes, message: bytes) -> bool:
    """True only for a valid Ed25519 signature (RFC 8032) of `message` under `public_key`."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    a_pt = _decompress(public_key)
    r_pt = _decompress(signature[:32])
    if a_pt is None or r_pt is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _L
    return _point_equal(_point_mul(s, _BASE), _point_add(r_pt, _point_mul(k, a_pt)))


def public_key_from_pem(pem: str) -> bytes:
    """Raw 32-byte key from a PEM SubjectPublicKeyInfo (what `openssl pkey -pubout` writes)."""
    body = "".join(line.strip() for line in pem.splitlines()
                   if line.strip() and not line.startswith("-----"))
    try:
        der = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ManifestError("public key is not valid base64 PEM") from exc
    if len(der) != 44 or not der.startswith(_ED25519_SPKI_PREFIX):
        raise ManifestError("public key is not an Ed25519 SubjectPublicKeyInfo")
    return der[12:]


def key_id(raw_public_key: bytes) -> str:
    """Short, stable identifier of a public key (first 16 hex of its SHA-256)."""
    return hashlib.sha256(raw_public_key).hexdigest()[:16]


def read_signature(path: Path) -> bytes:
    """A .sig file holds the 64 signature bytes as base64 text."""
    try:
        sig = base64.b64decode(Path(path).read_text(encoding="ascii").strip(), validate=True)
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise ManifestError("signature file is not valid base64") from exc
    if len(sig) != 64:
        raise ManifestError("signature must be 64 bytes (Ed25519)")
    return sig


def verify_manifest_signature(manifest: Mapping, signature: bytes, raw_public_key: bytes) -> bool:
    return ed25519_verify(raw_public_key, signature, canonical_manifest_bytes(manifest))


# --------------------------------------------------------------------------- runtime check

def find_manifest(environ: Mapping[str, str], repo_root: Path, backend_dir: Path) -> Optional[Path]:
    explicit = environ.get("PULSEAI_RELEASE_MANIFEST_PATH", "").strip()
    if explicit:
        return Path(explicit)
    for cand in (repo_root / "release" / "manifest.json", backend_dir / "release_data" / "manifest.json"):
        if cand.is_file():
            return cand
    return None


def _locate(rel: str, repo_root: Path, backend_dir: Path, overrides: Mapping[str, Path]) -> Optional[Path]:
    if rel in overrides:
        return Path(overrides[rel])
    candidates = [repo_root / rel]
    if rel.startswith("backend/"):
        candidates.append(backend_dir / rel[len("backend/"):])  # Docker image: backend/ is the app dir
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _safe_rel(rel: object) -> bool:
    return (isinstance(rel, str) and rel != "" and not rel.startswith(("/", "\\")) and ".." not in Path(rel).parts
            and ":" not in rel)


def _flag(value: Optional[str], default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def check_release(manifest_path: Optional[Path] = None, *, environ: Optional[Mapping[str, str]] = None,
                  repo_root: Optional[Path] = None, backend_dir: Optional[Path] = None,
                  overrides: Optional[Mapping[str, Path]] = None,
                  live_algorithm_version: Optional[str] = None,
                  pubkey_path: Optional[Path] = None, require_signature: Optional[bool] = None) -> dict:
    """Verify the files the backend runs against the manifest. Never raises on bad input:
    every failure becomes an entry in `problems` and `verified` is False.

    signature: "valid" | "invalid" | "missing" (key present, .sig absent) | "not_configured"
    (no public key available, so only integrity is established).
    """
    env = os.environ if environ is None else environ
    repo_root = Path(repo_root) if repo_root else REPO_ROOT
    backend_dir = Path(backend_dir) if backend_dir else BACKEND_DIR
    overrides = dict(overrides or {})
    if require_signature is None:
        require_signature = _flag(env.get("PULSEAI_REQUIRE_RELEASE_SIGNATURE"), False)

    st: dict = {"manifest_present": False, "verified": False, "signature": "not_configured",
                "algorithm_version": live_algorithm_version, "manifest_id": None,
                "files_checked": 0, "files_not_checked": 0, "problems": [], "mismatched": [],
                "missing": [], "manifest_path": None}
    problems: List[str] = st["problems"]

    path = Path(manifest_path) if manifest_path else find_manifest(env, repo_root, backend_dir)
    if path is None or not path.is_file():
        problems.append("release manifest not found" + (f" at {path}" if path else ""))
        return st
    st["manifest_present"] = True
    st["manifest_path"] = str(path)

    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        content = manifest["content"]
        files = content["files"]
        m_version = content["algorithm"]["version"]
        if manifest.get("schema") != SCHEMA:
            raise ManifestError(f"unsupported manifest schema {manifest.get('schema')!r}")
        if not isinstance(files, dict):
            raise ManifestError("files is not an object")
        if manifest.get("content_sha256") != manifest_id(content):
            problems.append("manifest content_sha256 does not match its content (edited by hand?)")
        st["manifest_id"] = manifest_id(content)[:16]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        problems.append(f"manifest unreadable or malformed: {type(exc).__name__}: {exc}")
        return st

    if live_algorithm_version and live_algorithm_version != m_version:
        problems.append(f"algorithm version running ({live_algorithm_version}) differs from the manifest ({m_version})")

    for rel in sorted(files):
        info = files[rel]
        if not _safe_rel(rel) or not isinstance(info, dict):
            problems.append(f"unsafe or malformed manifest entry: {rel!r}")
            continue
        if info.get("role") not in RUNTIME_ROLES:
            st["files_not_checked"] += 1
            continue
        st["files_checked"] += 1
        loc = _locate(rel, repo_root, backend_dir, overrides)
        if loc is None:
            st["missing"].append(rel)
            problems.append(f"{rel}: file the release requires is missing")
            continue
        try:
            actual = file_sha256(loc)
        except OSError as exc:
            st["missing"].append(rel)
            problems.append(f"{rel}: unreadable ({exc.__class__.__name__})")
            continue
        if actual != info.get("sha256"):
            st["mismatched"].append(rel)
            problems.append(f"{rel}: sha256 differs from the manifest")
    for rel, role in MANIFEST_FILES:
        if role in RUNTIME_ROLES and rel not in files:
            problems.append(f"{rel}: not listed in the manifest")

    # --- signature (trust anchor = the public key file) ---
    env_key = env.get("PULSEAI_RELEASE_PUBKEY_PATH", "").strip()
    explicit_key = bool(pubkey_path or env_key)
    key_path = Path(pubkey_path) if pubkey_path else (Path(env_key) if env_key else path.parent / PUBKEY_NAME)
    sig_path = Path(str(path) + ".sig")
    if key_path.is_file():
        try:
            raw = public_key_from_pem(key_path.read_text(encoding="ascii"))
            if not sig_path.is_file():
                st["signature"] = "missing"
                problems.append("public key present but manifest signature (.sig) is missing")
            elif verify_manifest_signature(manifest, read_signature(sig_path), raw):
                st["signature"] = "valid"
                st["key_id"] = key_id(raw)
            else:
                st["signature"] = "invalid"
                problems.append("manifest signature does not verify against the public key")
        except (OSError, ManifestError, UnicodeDecodeError) as exc:
            st["signature"] = "invalid"
            problems.append(f"signature check failed: {exc}")
    elif explicit_key:
        problems.append("public key path is configured but the file does not exist")
    if require_signature and st["signature"] != "valid":
        problems.append(f"a valid signature is required (state: {st['signature']})")

    st["verified"] = not problems
    return st


def _live_inputs() -> Tuple[Dict[str, Path], Optional[str]]:
    """The files this process really loaded (rhythm.py, the params file in force, the replay
    pack in force) and the algorithm version in memory."""
    overrides: Dict[str, Path] = {}
    version: Optional[str] = None
    try:
        import rhythm  # type: ignore
        overrides[RHYTHM_REL] = Path(rhythm.__file__).resolve()
        overrides[PARAMS_REL] = Path(rhythm._PARAMS_PATH)  # the file load_params() read (may be env-overridden)
        version = rhythm.ALGORITHM_VERSION
    except Exception as exc:  # pragma: no cover - rhythm failing to import is fatal elsewhere
        logger.error("release check could not inspect rhythm module: %s", exc)
    try:
        import replay  # type: ignore
        overrides[REPLAY_PACK_REL] = Path(replay.PACK_PATH)
    except Exception as exc:  # pragma: no cover
        logger.error("release check could not inspect replay module: %s", exc)
    return overrides, version


_cache: Optional[dict] = None


def _run(**kwargs) -> dict:
    overrides, version = _live_inputs()
    kwargs.setdefault("overrides", overrides)
    kwargs.setdefault("live_algorithm_version", version)
    return check_release(**kwargs)


def status(refresh: bool = False) -> dict:
    """Cached result of the check for the running process (the files are hashed once)."""
    global _cache
    if _cache is None or refresh:
        _cache = _run()
    return _cache


def reset_cache() -> None:
    global _cache
    _cache = None


def health_block() -> dict:
    """The `release` object for /health. No paths, no file names: it is an open endpoint."""
    st = status()
    return {"algorithm_version": st["algorithm_version"], "manifest_present": st["manifest_present"],
            "verified": st["verified"], "signature": st["signature"], "manifest_id": st["manifest_id"],
            "key_id": st.get("key_id")}


def startup_check(deployment_env: Optional[str] = None, *, environ: Optional[Mapping[str, str]] = None,
                  **kwargs) -> dict:
    """Run the check at startup. Production (or PULSEAI_REQUIRE_RELEASE_MANIFEST=1) refuses to
    start when it fails; development logs a warning and carries on."""
    env = os.environ if environ is None else environ
    deployment = (deployment_env if deployment_env is not None
                  else env.get("PULSEAI_DEPLOYMENT_ENV", "development")).strip().lower() or "development"
    required = _flag(env.get("PULSEAI_REQUIRE_RELEASE_MANIFEST"), default=(deployment == "production"))
    global _cache
    st = _cache = _run(environ=env, **kwargs)
    if st["verified"]:
        logger.info("Release verified: algorithm %s, manifest %s, signature %s",
                    st["algorithm_version"], st["manifest_id"], st["signature"])
        if st["signature"] == "not_configured":
            logger.warning("Release manifest matches, but no public key is configured: integrity only, no provenance.")
        return st
    detail = "; ".join(st["problems"]) or "unknown problem"
    if required:
        raise ReleaseIntegrityError(f"Release integrity check failed: {detail}")
    if deployment == "production":
        logger.error("Release integrity check FAILED and PULSEAI_REQUIRE_RELEASE_MANIFEST=0 lets production start: %s", detail)
    else:
        logger.warning("Release integrity check did not pass (development, continuing): %s", detail)
    return st
