#!/bin/bash
#
# Build a universal (arm64 + x86_64) Ssmbox.app bundle without requiring Xcode.
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$SCRIPT_DIR/Ssmbox.app"
CONTENTS_DIR="$APP_DIR/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BUILD_DIR="$SCRIPT_DIR/.build-bundle"
SRC_DIR="$SCRIPT_DIR/Sources/SsmboxApp"

DEPLOYMENT_TARGET="13.0"
ARCHS=("arm64" "x86_64")

VERSION="$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' "$SCRIPT_DIR/../ssmbox/__init__.py")"
VERSION="${VERSION:-0.0.0}"
BUILD_NUMBER="$(date -u +%Y%m%d%H%M)"

command -v xcrun >/dev/null 2>&1 || { echo "error: xcrun not found. Install Xcode Command Line Tools." >&2; exit 1; }
SDK_PATH="$(xcrun --show-sdk-path)"

echo "Building Ssmbox.app ${VERSION} (${BUILD_NUMBER})"

rm -rf "$APP_DIR" "$BUILD_DIR"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR" "$BUILD_DIR"

cat > "$CONTENTS_DIR/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>Ssmbox</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>io.github.mlepriberluti.ssmbox</string>
    <key>CFBundleName</key>
    <string>Ssmbox</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>${VERSION}</string>
    <key>CFBundleVersion</key>
    <string>${BUILD_NUMBER}</string>
    <key>LSMinimumSystemVersion</key>
    <string>${DEPLOYMENT_TARGET}</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSAppleEventsUsageDescription</key>
    <string>Ssmbox uses Apple Events to open SSM sessions in iTerm2 or Terminal.app.</string>
    <key>NSHumanReadableCopyright</key>
    <string>Copyright (c) 2026 Mattia Lepri Berluti. MIT License.</string>
</dict>
</plist>
EOF

echo "  generating app icon"
ICONSET_DIR="$BUILD_DIR/AppIcon.iconset"
swift "$SCRIPT_DIR/assets/generate_icon.swift" "$ICONSET_DIR"
iconutil -c icns "$ICONSET_DIR" -o "$RESOURCES_DIR/AppIcon.icns"

SLICES=()
for arch in "${ARCHS[@]}"; do
    echo "  compiling ${arch}"
    swiftc -sdk "$SDK_PATH" \
           -target "${arch}-apple-macosx${DEPLOYMENT_TARGET}" \
           -O \
           -framework AppKit \
           -framework SwiftUI \
           -framework Combine \
           -framework Network \
           -framework Foundation \
           "$SRC_DIR/"*.swift \
           -o "$BUILD_DIR/Ssmbox-${arch}"
    SLICES+=("$BUILD_DIR/Ssmbox-${arch}")
done

echo "  linking universal binary"
lipo -create "${SLICES[@]}" -output "$MACOS_DIR/Ssmbox"
chmod +x "$MACOS_DIR/Ssmbox"

# Signing identity defaults to ad-hoc (`-`). Pass CODESIGN_IDENTITY="..." to
# sign with a local Keychain certificate or Apple Developer ID.
CODESIGN_IDENTITY="${CODESIGN_IDENTITY:--}"
if [ "$CODESIGN_IDENTITY" = "-" ]; then
    echo "  signing (ad-hoc)"
else
    echo "  signing ($CODESIGN_IDENTITY)"
fi
codesign --force --deep --sign "$CODESIGN_IDENTITY" "$APP_DIR"

echo
echo "Verifying:"
BUILT_ARCHS="$(lipo -archs "$MACOS_DIR/Ssmbox")"
echo "  architectures: ${BUILT_ARCHS}"
for arch in "${ARCHS[@]}"; do
    case " ${BUILT_ARCHS} " in
        *" ${arch} "*) ;;
        *) echo "error: ${arch} slice missing from built binary" >&2; exit 1 ;;
    esac
done
codesign --verify --verbose=1 "$APP_DIR" 2>&1 | sed 's/^/  /'

rm -rf "$BUILD_DIR"

echo
echo "Build complete: $APP_DIR"
