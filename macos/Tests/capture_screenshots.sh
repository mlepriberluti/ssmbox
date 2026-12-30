#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
SRC_DIR="$SCRIPT_DIR/../Sources/SsmboxApp"
OUT_DIR="${1:-$REPO_DIR/docs/screenshots}"

TMP_BIN="$(mktemp "${TMPDIR:-/tmp}/ssmbox_screenshots.XXXXXX")"
trap 'rm -f "$TMP_BIN"' EXIT

SDK_PATH="$(xcrun --show-sdk-path)"

APP_SOURCES=()
for f in "$SRC_DIR"/*.swift; do
    if [ "$(basename "$f")" != "main.swift" ]; then
        APP_SOURCES+=("$f")
    fi
done

swiftc -sdk "$SDK_PATH" \
    -framework Foundation \
    -framework Combine \
    -framework AppKit \
    -framework SwiftUI \
    -framework Network \
    "${APP_SOURCES[@]}" \
    "$SCRIPT_DIR/CaptureScreenshots.swift" \
    -o "$TMP_BIN"

"$TMP_BIN" "$OUT_DIR"
ls -lh "$OUT_DIR"
