#!/usr/bin/env bash
# Move the HTTPS entrance (deploy/caddy/program) to the newest Caddy release and the newest version of every
# library in it, with checksums in go.sum. Needs Docker and the network.
#
#   scripts/deps/update_caddy.sh             newest release
#   scripts/deps/update_caddy.sh v2.11.9     that release
#
# Caddy tests its releases with the library versions in its own go.mod. Newer ones close known holes and are
# not tested by Caddy, so run scripts/compose_smoke.sh and scripts/scan_images.sh before you commit the change.
# smallstep/certificates is named because 0.30 pulls in go-jose v3, which has a hole that nobody fixes any more.
# GO_DOCKER_ARGS: extra `docker run` options, e.g. proxy settings.
set -euo pipefail
cd "$(dirname "$0")/../.."
image="$(sed -n 's/^FROM \(golang:[^ ]*\) AS build$/\1/p' deploy/caddy/Dockerfile)"
read -r -a extra <<< "${GO_DOCKER_ARGS:-}"
# shellcheck disable=SC2016  # expanded in the container
docker run --rm ${extra[@]:+"${extra[@]}"} -e OWNER="$(id -u):$(id -g)" -e CADDY="${1:-latest}" \
  -v "$PWD/deploy/caddy/program:/src" -w /src "$image" sh -euc '
    go get "github.com/caddyserver/caddy/v2@$CADDY" golang.org/x/net@latest golang.org/x/crypto@latest \
      github.com/klauspost/compress@latest github.com/smallstep/certificates@latest \
      go.opentelemetry.io/otel/sdk/log@latest
    go mod tidy
    go build -mod=readonly -o /dev/null .
    chown "$OWNER" go.mod go.sum'
grep -E "^require|caddyserver/caddy" deploy/caddy/program/go.mod
