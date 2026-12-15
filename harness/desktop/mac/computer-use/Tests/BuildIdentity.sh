#!/usr/bin/env bash
# Run on macOS with bash Tests/BuildIdentity.sh. Never replace the installed or
# development helper, or edit the real desktop package to simulate an upgrade.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d "${TMPDIR:-/tmp}/nanomuse-helper-identity.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT
helper="$tmp/desktop/mac/computer-use"
mkdir -p "$helper" "$tmp/desktop/resources"
cp -R "$here"/{build.sh,Info.plist,AppIcon.icns,Sources} "$helper/"
cp "$here/../../resources/app-icon.png" "$tmp/desktop/resources/"

unset COMPUTER_USE_VERSION
export ARCHS="$(uname -m)" SIGN_IDENTITY=-
for version in 1.0.12 2.0.0; do
  printf '{"version":"%s"}\n' "$version" > "$tmp/desktop/package.json"
  VERSION="$version" OUT_DIR="$tmp/$version" bash "$helper/build.sh"
  app="$tmp/$version/nanoMuse Computer Use.app"
  codesign --verify --strict "$app"
  codesign -d --verbose=4 "$app" 2>&1 | sed -n 's/^CDHash=//p' > "$tmp/$version.hash"
  test -s "$tmp/$version.hash"
done

diff -u "$tmp/1.0.12.hash" "$tmp/2.0.0.hash"
diff -rq "$tmp/1.0.12/nanoMuse Computer Use.app" "$tmp/2.0.0/nanoMuse Computer Use.app"
echo "Identical signed helpers across desktop versions (CDHash $(cat "$tmp/1.0.12.hash"))"
