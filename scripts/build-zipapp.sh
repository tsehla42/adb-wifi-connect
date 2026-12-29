#!/usr/bin/env bash
# Build dist/awc.pyz — the lean self-contained awc zipapp.
#
# Stages .[qr,mdns] with pip into a throwaway dir, strips what zipimport
# can never load from inside a zip (native binaries, __pycache__, *.pyc)
# plus the pip bin/ entry scripts and dist-info (build-path PII), then
# zips. Run from the repo root:
#
#   scripts/build-zipapp.sh [output.pyz]      # default output: dist/awc.pyz
#
# AWC_ZIPAPP_STAGE=<dir> skips the pip step and zips <dir> as the staged
# tree (test seam — <dir> is copied first and left untouched).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$ROOT/dist/awc.pyz}"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

if [ -n "${AWC_ZIPAPP_STAGE:-}" ]; then
  # Copy the supplied tree: the strip below must never touch it.
  cp -a "$AWC_ZIPAPP_STAGE/." "$STAGE/"
else
  (cd "$ROOT" && pip install --target "$STAGE" '.[qr,mdns]')
fi

# Native extensions cannot be imported from inside a zip, and a Linux
# build's .so files are dead weight anywhere else — same for bytecode and
# the pip bin/ entry scripts. Drop them all before archiving.
find "$STAGE" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$STAGE" -type f \( -name '*.so' -o -name '*.pyd' -o -name '*.dll' \
  -o -name '*.dylib' -o -name '*.pyc' -o -name '*.pyo' \) -delete
rm -rf "$STAGE/bin"
# dist-info carries pip build metadata, including the local source path in
# direct_url.json — PII that must never ship, and nothing reads it at runtime.
rm -rf "$STAGE"/*.dist-info

mkdir -p "$(dirname "$OUT")"
rm -f "$OUT"
python -m zipapp "$STAGE" -m adb_wifi_connect.cli:run -o "$OUT"

SIZE="$(wc -c < "$OUT" | tr -d '[:space:]')"
echo "Built $OUT ($SIZE bytes)"
