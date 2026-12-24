#!/usr/bin/env bash
# The "checks" step of cloudbuild.yaml: scripts/ci_local.sh, all stages, on a clean Debian container.
# Runs as root in the backend's Python image, with Node in /node. Not meant for your own machine:
# it installs packages. Use scripts/ci_local.sh there.
#
# Stricter than ci_local.sh in one way: a check that did not run fails the build. Otherwise a tool
# missing from the image would look like a pass.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# g++ (runs the ESP32 sketch on this machine), mosquitto, nginx, openssl and shellcheck: without them pytest skips the
# tests that use them.
apt-get update -qq
apt-get install -y -qq --no-install-recommends g++ git mosquitto nginx-light openssl shellcheck >/dev/null

cp -a "$repo" /src && cd /src     # the source folder itself stays clean for the other steps
git config --global --add safe.directory /src
# The claims gate asks git for the file list. A build started with `gcloud builds submit` has no .git.
git rev-parse --verify -q HEAD >/dev/null || { git init -q . && git add -A -f; }

python -m venv /venv
export PATH="/venv/bin:/node/bin:$PATH" PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
pip install -q --require-hashes -r requirements-ci.lock
pip install -q uv==0.14.0         # only builds the throwaway venv of the audit stage

rc=0
CONTINUE=1 CI_LOCAL_OUT=/tmp/ci PYTEST_ADDOPTS=-rsfE scripts/ci_local.sh --no-evidence || rc=1
while IFS=$'\t' read -r stage status _; do
  case "$status" in
    FAIL) printf '\n--- %s\n' "$stage"; tail -n 60 "/tmp/ci/$stage.log" ;;
    PASS) ;;
    *) echo "FAIL: stage $stage is $status, not PASS"; rc=1 ;;
  esac
done </tmp/ci/results.tsv
# One test may be skipped: it needs Docker Compose, and the "stack" step runs the real thing.
if grep '^SKIPPED' /tmp/ci/pytest.log | grep -v 'docker compose CLI not installed'; then
  echo "FAIL: the tests above were skipped"; rc=1
fi
exit "$rc"
