#!/usr/bin/env bash
# The "stack" step of cloudbuild.yaml: scripts/compose_smoke.sh, unchanged, from inside a build step.
#
# A build step is a container that talks to the machine's Docker daemon. The daemon looks up bind
# mounts (secrets, broker configuration) on the machine, not in the step, and the backup check reads
# Docker's volume folder directly. So the test runs in a second container that sees Docker's volume
# folder under the machine's own path, with a copy of the repository in a volume there: every path
# then means the same file on both sides.
#
# SMOKE_DOCKER_ARGS: extra `docker run` options, e.g. proxy settings on a developer machine. BROWSER_DOCKER_ARGS
# (the same for the browser container that compose_smoke.sh starts) is passed on.
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
vol="pulseai-smoke-build-$$"
base="$(docker volume inspect -f '{{.Mountpoint}}' "$(docker volume create "$vol")")"
trap 'docker volume rm -f "$vol" >/dev/null' EXIT
volumes="$(dirname "$(dirname "$base")")"

read -r -a extra <<< "${SMOKE_DOCKER_ARGS:-}"
# shellcheck disable=SC2016  # expanded in the container
tar -C "$repo" --exclude=./.git -cf - . | docker run --rm -i --network host \
  -v /var/run/docker.sock:/var/run/docker.sock -v "$volumes:$volumes" \
  -e BASE="$base" -e TMPDIR="$base/tmp" -e BROWSER_DOCKER_ARGS ${extra[@]:+"${extra[@]}"} \
  --entrypoint bash gcr.io/cloud-builders/docker -euc '
    mkdir "$BASE/src" "$TMPDIR"
    tar -C "$BASE/src" -xf -
    cd "$BASE/src" && scripts/compose_smoke.sh </dev/null'
