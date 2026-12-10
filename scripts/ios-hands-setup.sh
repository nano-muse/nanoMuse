#!/usr/bin/env bash
# Helper to launch open-source Appium WebDriverAgent on a USB-connected iPhone
# for nanoMuse iPhone Hands (Experimental).
#
# Prerequisites on your iPhone:
#   1. Settings -> Privacy & Security -> Developer Mode: ON
#   2. Settings -> Developer -> Enable UI Automation: ON
#   3. Install a local loopback VPN app (e.g. LocalDevVPN from App Store) so
#      on-device traffic to 10.7.0.1 loops back to the iPhone.
#
# Prerequisites on this Mac:
#   - Xcode + Apple Developer Team ID (or free Personal Team)
#   - Open-source WebDriverAgent cloned locally (e.g. git clone https://github.com/appium/WebDriverAgent)
#
# Usage:
#   WDA_DIR=~/src/WebDriverAgent TEAM_ID=YOUR_TEAM_ID ./scripts/ios-hands-setup.sh
#
set -euo pipefail

WDA_DIR="${WDA_DIR:-$HOME/WebDriverAgent}"
WDA_PORT="${WDA_PORT:-8100}"
TEAM_ID="${TEAM_ID:-}"
BUNDLE_PREFIX="${BUNDLE_PREFIX:-com.nanomuse.wda}"

if ! command -v xcodebuild >/dev/null 2>&1; then
  echo "Error: xcodebuild not found. Install Xcode first." >&2
  exit 1
fi

if [ ! -d "$WDA_DIR/WebDriverAgent.xcodeproj" ]; then
  echo "WebDriverAgent not found at $WDA_DIR"
  echo "Clone open-source Appium WebDriverAgent first:"
  echo "  git clone --depth 1 https://github.com/appium/WebDriverAgent.git \"$WDA_DIR\""
  exit 1
fi

UDID="${UDID:-$(xcrun devicectl list devices 2>/dev/null | awk '/connected/{print $3; exit}' || true)}"
if [ -z "$UDID" ]; then
  UDID="$(system_profiler SPUSBDataType 2>/dev/null | awk '/Serial Number:/{gsub(/-/, "", $3); if (length($3) >= 24) { print $3; exit }}' || true)"
fi
if [ -z "$UDID" ]; then
  echo "Error: no USB-connected iPhone detected. Connect via USB, unlock, and trust this Mac, or set UDID=..." >&2
  exit 1
fi

echo "Target iPhone UDID: $UDID"
echo "Starting WebDriverAgentRunner on port $WDA_PORT ..."
echo "After WDA starts, enable your loopback VPN (10.7.0.1), open nanoMuse -> Settings -> Hands,"
echo "turn on 'iPhone Hands (Experimental)', and tap 'Test connection'."

EXTRA_ARGS=()
if [ -n "$TEAM_ID" ]; then
  EXTRA_ARGS+=("DEVELOPMENT_TEAM=$TEAM_ID")
  EXTRA_ARGS+=("PRODUCT_BUNDLE_IDENTIFIER=${BUNDLE_PREFIX}.runner")
fi

exec xcodebuild \
  -project "$WDA_DIR/WebDriverAgent.xcodeproj" \
  -scheme WebDriverAgentRunner \
  -destination "id=$UDID" \
  -allowProvisioningUpdates \
  USE_PORT="$WDA_PORT" \
  "${EXTRA_ARGS[@]}" \
  test
