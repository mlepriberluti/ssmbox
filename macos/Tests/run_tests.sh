#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$SCRIPT_DIR/../Sources/SsmboxApp"
TMP_UNIT="$(mktemp "${TMPDIR:-/tmp}/ssmbox_unit_tests.XXXXXX")"
TMP_UI="$(mktemp "${TMPDIR:-/tmp}/ssmbox_ui_tests.XXXXXX")"
trap 'rm -f "$TMP_UNIT" "$TMP_UI"' EXIT

SDK_PATH="$(xcrun --show-sdk-path)"

# 1. Core unit tests (JSON models, 2,500-host filter engine, redaction, terminal quoting, menu bar)
swiftc -sdk "$SDK_PATH" \
    -framework Foundation \
    -framework Combine \
    -framework AppKit \
    -framework Network \
    "$SRC_DIR/Models.swift" \
    "$SRC_DIR/LogRedactor.swift" \
    "$SRC_DIR/ConfigManager.swift" \
    "$SRC_DIR/ProcessRunner.swift" \
    "$SRC_DIR/TunnelManager.swift" \
    "$SRC_DIR/MenuBarIconRenderer.swift" \
    "$SRC_DIR/SsmboxBackend.swift" \
    "$SRC_DIR/TerminalLauncher.swift" \
    "$SCRIPT_DIR/SsmboxAppTests.swift" \
    -o "$TMP_UNIT"

"$TMP_UNIT"

# 2. Headless AppKit/SwiftUI layout, scale (2,500-host fleet), and edge-case tests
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
    "$SCRIPT_DIR/SsmboxUITests.swift" \
    -o "$TMP_UI"

"$TMP_UI"
