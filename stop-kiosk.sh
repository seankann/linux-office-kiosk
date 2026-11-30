#!/usr/bin/env bash
# Stop the kiosk for this session only. Nothing is disabled:
# logging in again or rebooting brings the kiosk back automatically.
DIR="$(cd "$(dirname "$0")" && pwd)"
pkill -f "$DIR/kiosk-browser.sh"                                          # the relaunch loop first
pkill -f -- "--profile $HOME/.local/share/office-kiosk/firefox-profile"  # then kiosk Firefox
systemctl --user stop office-kiosk.service                                # dashboard server + keep-awake
echo "Kiosk stopped until next login/reboot."
