#!/usr/bin/env bash
# Set (or change) the password for the kiosk settings page.
cd "$(dirname "$0")" && .venv/bin/python server.py --set-password && systemctl --user restart office-kiosk.service
