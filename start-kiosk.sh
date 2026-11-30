#!/usr/bin/env bash
# Bring the kiosk back without rebooting.
DIR="$(cd "$(dirname "$0")" && pwd)"
systemctl --user start office-kiosk.service
pgrep -f "$DIR/kiosk-browser.sh" >/dev/null || \
  setsid "$DIR/kiosk-browser.sh" >/dev/null 2>&1 < /dev/null &
echo "Kiosk starting."
