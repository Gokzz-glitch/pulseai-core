#!/usr/bin/env bash
# Move the monitoring image (deploy/monitoring/program) to the newest Prometheus 3.13 and the newest Alertmanager, with
# the newest version of the libraries in which holes are found most often. Checksums go to go.sum, those of the web
# pages to web-pages.sha256. Needs Docker and the network.
#
#   scripts/deps/update_monitoring.sh                    newest of both
#   scripts/deps/update_monitoring.sh 3.13.7 0.35.1      these: Prometheus, Alertmanager
#
# Prometheus 3.13 gets security fixes until 31 July 2027; the releases in between only until the next one, six weeks
# later. Move LTS below when the next long-term release is out: https://prometheus.io/docs/introduction/release-cycle/
#
# Upstream tests its releases with the library versions in its own go.mod. Newer ones close known holes and are not
# tested by upstream, so run scripts/compose_smoke.sh and scripts/scan_images.sh before you commit the change. When
# the scan names another library: add it to the matching `move` line below.
# GO_DOCKER_ARGS: extra `docker run` options, e.g. proxy settings.
set -euo pipefail
cd "$(dirname "$0")/../.."
image="$(sed -n 's/^FROM \(golang:[^ ]*\) AS build$/\1/p' deploy/monitoring/Dockerfile)"
LTS=v0.313   # release 3.13.x is version v0.313.x of the Go module
prometheus=$LTS alertmanager=latest
if [ $# -gt 0 ]; then
  [[ $# -eq 2 && "$1 $2" =~ ^3\.([0-9]+)\.([0-9]+)\ [0-9]+\.[0-9]+\.[0-9]+$ ]] || { sed -n '6,7p' "$0"; exit 2; }
  prometheus="$(printf 'v0.3%02d.%d' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}")" alertmanager="v$2"
fi
read -r -a extra <<< "${GO_DOCKER_ARGS:-}"
# shellcheck disable=SC2016  # expanded in the container
docker run --rm ${extra[@]:+"${extra[@]}"} -e OWNER="$(id -u):$(id -g)" -e PROMETHEUS="$prometheus" \
  -e ALERTMANAGER="$alertmanager" -v "$PWD/deploy/monitoring/program:/src" -w /src "$image" sh -euc '
    : > /tmp/pages
    move() {   # <name> <version> [<library>...]
      name="$1" release="$2"; shift 2
      cd "/src/$name"
      go get "github.com/prometheus/$name@$release" golang.org/x/net@latest golang.org/x/crypto@latest "$@"
      go mod tidy
      go mod verify
      version="$(cat "$(go list -m -f "{{.Dir}}" "github.com/prometheus/$name")/VERSION")"
      wget -q -O /tmp/sums "https://github.com/prometheus/$name/releases/download/v$version/sha256sums.txt"
      grep -F "  $name-web-ui-$version.tar.gz" /tmp/sums >> /tmp/pages
      chown "$OWNER" go.mod go.sum
    }
    move prometheus "$PROMETHEUS" github.com/go-openapi/swag/yamlutils@latest
    move alertmanager "$ALERTMANAGER"
    cat /tmp/pages > /src/web-pages.sha256'
cat deploy/monitoring/program/web-pages.sha256
