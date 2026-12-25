#!/bin/sh
# The licence texts of all code that goes into a Go program, for whoever is handed the image (docs/LICENCES.md).
# Run it where the program is compiled:  sh licences.sh <folder to write> <build tags> <package>...
#
# go list names the packages that are really compiled in. A text can also lie in a folder below the module's own.
# deploy/caddy/program and deploy/monitoring/program hold the same file, because each image has its own build folder.
set -eu
out="$1"; tags="$2"; shift 2
list="$(mktemp)"
go list -mod=readonly -deps -tags "$tags" -f '{{with .Module}}{{if not .Main}}{{.Path}} {{.Dir}} {{$.Dir}}{{end}}{{end}}' "$@" | sort -u > "$list"

missing=0
while read -r module root folder; do
  while :; do
    for text in "$folder"/LICEN[CS]E* "$folder"/COPYING* "$folder"/NOTICE*; do
      [ -f "$text" ] || continue
      mkdir -p "$out/$module${folder#"$root"}"
      cp "$text" "$out/$module${folder#"$root"}/"
    done
    [ "$folder" != "$root" ] || break
    folder="${folder%/*}"
  done
  [ -d "$out/$module" ] || { echo "$module has no licence text"; missing=1; }
done < "$list"
mkdir -p "$out/std" && cp "$(go env GOROOT)/LICENSE" "$out/std/"
chmod -R u+w,a+rX "$out"
exit "$missing"
