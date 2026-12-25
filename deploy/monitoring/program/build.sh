#!/bin/sh
# Build stage of deploy/monitoring/Dockerfile: compiles Prometheus and Alertmanager together with their web pages.
#
# The Go modules hold the programs without the finished web pages, which upstream publishes next to each release.
# So: copy the module source that go.sum has checked, add the page (checked against web-pages.sha256) and compile
# that copy.
set -eu
here="$PWD"

source_with_page() {   # <name> <directory of the page's parent>
  name="$1"
  cd "$here/$name"
  cp -R "$(go list -m -f '{{.Dir}}' "github.com/prometheus/$name")" "/$name"
  chmod -R u+w "/$name"
  version="$(cat "/$name/VERSION")"
  page="$name-web-ui-$version.tar.gz"
  # Stop here, and not with a program that has no page, when the file does not list this release.
  grep -F "  $page" "$here/web-pages.sha256" > /tmp/sum
  wget -q -O "/tmp/$page" "https://github.com/prometheus/$name/releases/download/v$version/$page"
  ( cd /tmp && sha256sum -c sum )
  mkdir -p "$2"
  tar -xzf "/tmp/$page" -C "$2"
  go mod edit -replace "github.com/prometheus/$name=/$name"
  mkdir -p "/out/usr/share/licenses/$name"
  cp "/$name/LICENSE" "/$name/NOTICE" "/out/usr/share/licenses/$name/"
}

compile() {   # <command> <build tags>
  # readonly: the build stops when it would need a library that go.sum does not name.
  CGO_ENABLED=0 go build -trimpath -mod=readonly -tags "$2" -o /out/usr/local/bin/ -ldflags="-s -w \
    -X github.com/prometheus/common/version.Version=$version \
    -X github.com/prometheus/common/version.BuildUser=pulseai" "github.com/prometheus/$name/cmd/$1"
}

mkdir -p /out/usr/local/bin

source_with_page prometheus /prometheus/web/ui
# As upstream's scripts/compress_assets.sh: every file compressed, and each one named in embed.go.
cd /prometheus/web/ui
find static -type f ! -name '*.gz' -exec gzip -9 {} \;
{ cat embed.go.tmpl; find static -type f | sort | sed 's|^|//go:embed |'; echo 'var EmbedFS embed.FS'; } > embed.go
cd "$here/prometheus"
# remove_all_sd leaves out the clients of about two dozen cloud services that Prometheus could ask for targets.
compile prometheus netgo,builtinassets,remove_all_sd
compile promtool netgo,builtinassets,remove_all_sd

source_with_page alertmanager /alertmanager/ui/app
cd "$here/alertmanager"
compile alertmanager netgo
compile amtool netgo
