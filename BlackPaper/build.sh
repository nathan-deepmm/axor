#!/bin/sh
set -eu
cd "$(dirname "$0")"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
pandoc --from=markdown --to=html5 --standalone --mathml --toc --toc-depth=2 \
  --wrap=none --template=reader.html --fail-if-warnings AxorBlackPaper.Rmd > "$tmp"
case "${1:-build}" in
  build) cp "$tmp" AxorBlackPaper.html ;;
  --check) cmp "$tmp" AxorBlackPaper.html ;;
  *) printf '%s\n' 'Usage: sh build.sh [--check]' >&2; exit 2 ;;
esac
