# release/

Integrity and provenance record for the screening algorithm (GAP-10). Procedure and change
classes: [`docs/regulatory/change-control.md`](../docs/regulatory/change-control.md).

| File | Meaning |
|---|---|
| `manifest.json` | SHA-256 of `backend/rhythm.py`, `rhythm_params.json`, the replay pack, the evaluation JSONs cited in the documents and the frontend lockfile. `content` is the hashed part (no timestamps); `build` is informational (git commit, commit date) |
| `manifest.json.sig` | Detached Ed25519 signature over the canonical bytes of the whole manifest. **Absent until the owner signs a release** |
| `release_public_key.pem` | Owner's public key. **Absent until the owner runs `--keygen`.** The private key is never kept in this repository |

What a green check means: the files match the manifest (integrity). With a valid signature it also
means the manifest was made by the holder of the private key (provenance). It is not a regulator's
certificate and says nothing about clinical performance.

## Commands

```bash
python scripts/release_manifest.py --check                 # CI: manifest still matches the tree (exit 1 if not)
python scripts/release_manifest.py --generate              # after an intended change; read the git diff
python scripts/release_manifest.py --check --verify        # also verify manifest.json.sig with the public key

# owner, offline machine (needs openssl 3.x):
python scripts/release_manifest.py --keygen --private-key ~/keys/pulseai-release.pem --public-key release/release_public_key.pem
python scripts/release_manifest.py --generate --sign --private-key ~/keys/pulseai-release.pem
python scripts/release_manifest.py --verify --openssl      # independent cross-check with the openssl command
```

Same signature with plain openssl (the signed bytes are the canonical JSON of the manifest, see
`canonical_manifest_bytes` in `backend/release.py`): `openssl pkeyutl -sign -rawin -inkey KEY -in canonical.json`.
Hand-check one hash: `tr -d '\r' < backend/rhythm_params.json | sha256sum` (line endings are folded to LF).

## At startup

`backend/release.py` hashes the `rhythm.py`, params file and replay pack the process really
loaded (so a `PULSEAI_RHYTHM_PARAMS` override is caught) and compares them with the manifest.
`GET /health` and `/api/health` report:

```json
"release": {"algorithm_version": "pulseai-rhythm-1.0.0", "manifest_present": true, "verified": true,
            "signature": "not_configured", "manifest_id": "<16 hex>", "key_id": null}
```

`signature` is `valid`, `invalid`, `missing` (key present, `.sig` absent) or `not_configured`
(no public key: integrity only). Production refuses to start when the check fails.

| Variable | Default | Meaning |
|---|---|---|
| `PULSEAI_REQUIRE_RELEASE_MANIFEST` | `1` in production, else `0` | Refuse to start when the check fails (development only warns) |
| `PULSEAI_RELEASE_MANIFEST_PATH` | `release/manifest.json`, then `backend/release_data/manifest.json` | Manifest to use |
| `PULSEAI_RELEASE_PUBKEY_PATH` | `release_public_key.pem` beside the manifest | Trust anchor; point it at a read-only mount in production |
| `PULSEAI_REQUIRE_RELEASE_SIGNATURE` | `0` | Make a valid signature mandatory even when no key file is beside the manifest |

## Docker

`docker-compose.prod.yml` builds the backend from `./backend`, so `release/` is not in the image.
Either build from the repository root, or copy `manifest.json`, `manifest.json.sig` and
`release_public_key.pem` into `backend/release_data/` before the build. Only the three runtime
files (rhythm.py, params, replay pack) are checked there; the evaluation JSONs and the lockfile
are not in the image and are checked by `--check` against the full tree in CI.
