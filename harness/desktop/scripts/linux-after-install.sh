#!/bin/sh
set -e
# Ensure Electron's SUID sandbox helper has proper mode on systems with
# kernel.unprivileged_userns_clone=0 (e.g. UOS 20, Kylin, Debian 10).
for candidate in "/opt/nanoMuse/chrome-sandbox" "/opt/nanomuse-desktop/chrome-sandbox"; do
  if [ -f "$candidate" ]; then
    chown root:root "$candidate" 2>/dev/null || true
    chmod 4755 "$candidate" 2>/dev/null || true
  fi
done
exit 0
