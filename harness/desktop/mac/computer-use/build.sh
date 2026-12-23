#!/usr/bin/env bash
# Build "nanoMuse Computer Use.app" — the helper that holds the hands' macOS permissions
# (Sources/main.swift says what it does; docs/desktop.md "macOS permissions" says why).
#
#   harness/desktop/mac/computer-use/build.sh            → build/nanoMuse Computer Use.app
#
# Plain swiftc, no Xcode project: one binary per architecture (arm64 and x86_64, or ARCHS
# to pick), joined with lipo; the frameworks (AppKit, Network, CoreGraphics, ScreenCaptureKit)
# come in through the imports; Info.plist and the icon belong to this helper; an ad-hoc
# signature so the bundle runs at all — scripts/desktop-app/package-mac.sh signs it again
# with the release identity before the outer app. electron-builder copies the result into
# nanoMuse.app/Contents/Helpers (electron-builder.yml, mac.extraFiles).
#
#   COMPUTER_USE_VERSION        override the helper's own bundle version
#   ARCHS                       "arm64 x86_64" (default) — one of them for a quicker local build
#   MACOSX_DEPLOYMENT_TARGET    12.3 by default — the first macOS with ScreenCaptureKit, which the
#                               binary links; the SCK capture itself runs on 14+ (availability-guarded,
#                               Sources/ScreenCapture.swift), CoreGraphics before that, and the
#                               deprecations of CGDisplayCreateImage (15) / CGWindowListCreateImage (14)
#                               stay quiet below 14
#   OUT_DIR                     where build/ goes
#
# Warnings: compiler output is kept, surfaced as a GitHub annotation and fails the build.
# The helper is nanoMuse code, so the release cannot carry a warning from either architecture.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="${OUT_DIR:-$here/build}"
name="nanoMuse Computer Use"
app="$out/$name.app"
min="${MACOSX_DEPLOYMENT_TARGET:-12.3}"
archs="${ARCHS:-arm64 x86_64}"
# An ad-hoc signature seals both Info.plist and the resources. Keep the helper's
# version independent of desktop releases so an unchanged helper keeps its CDHash.
version="${COMPUTER_USE_VERSION:-1.0.12}"

command -v swiftc >/dev/null || { echo "swiftc is not here — this builds on macOS with the Xcode command line tools" >&2; exit 1; }
sdk="$(xcrun --show-sdk-path --sdk macosx)"

rm -rf "$app" "$out/obj"
mkdir -p "$out/obj" "$app/Contents/MacOS" "$app/Contents/Resources"

echo "== swiftc ($archs, macOS $min+)"
binaries=()
for arch in $archs; do
  log="$out/obj/swiftc-$arch.log"
  if ! swiftc -O -swift-version 5 -target "$arch-apple-macos$min" -sdk "$sdk" \
      -module-name NanoMuseComputerUse "$here"/Sources/*.swift -o "$out/obj/$arch" 2> "$log"; then
    cat "$log" >&2
    echo "swiftc failed for $arch" >&2
    exit 1
  fi
  if grep -q "warning:" "$log"; then
    cat "$log" >&2
    echo "::error file=harness/desktop/mac/computer-use/build.sh::Swift warnings in the $arch build of $name (see the step's log)"
    exit 1
  fi
  binaries+=("$out/obj/$arch")
done
if [ "${#binaries[@]}" -gt 1 ]; then
  lipo -create "${binaries[@]}" -output "$app/Contents/MacOS/$name"
else
  cp "${binaries[0]}" "$app/Contents/MacOS/$name"
fi
chmod 755 "$app/Contents/MacOS/$name"

echo "== bundle"
sed -e "s/__VERSION__/$version/g" -e "s/__MIN__/$min/g" "$here/Info.plist" > "$app/Contents/Info.plist"
printf 'APPL????' > "$app/Contents/PkgInfo"
# This is the 1.0.12 helper icon made from desktop/resources/app-icon.png.
# sips embeds the current time in the PNGs' ICC profiles, changing the signed
# resources on every build. Only when updating the artwork, resize that PNG to
# 16/32/128/256/512 pt at 1x and 2x in AppIcon.iconset, run
# `iconutil -c icns AppIcon.iconset` and commit the resulting AppIcon.icns here.
cp "$here/AppIcon.icns" "$app/Contents/Resources/AppIcon.icns"

sign_identity="${SIGN_IDENTITY:-${MAC_SIGN_IDENTITY:--}}"
echo "== signature ($sign_identity)"
sign_flags=()
if [ "$sign_identity" = "-" ]; then
  sign_flags=(--timestamp=none)
elif [[ "$sign_identity" == *"Developer ID Application"* ]]; then
  sign_flags=(--timestamp --options runtime)
else
  sign_flags=(--timestamp=none)
fi
codesign --force --sign "$sign_identity" "${sign_flags[@]}" --identifier io.github.nanomuse.desktop.computer-use "$app"
codesign --verify --strict "$app"
echo "signature ok"
"$app/Contents/MacOS/$name" --version
lipo -info "$app/Contents/MacOS/$name" 2>/dev/null || true
echo "built $app"
