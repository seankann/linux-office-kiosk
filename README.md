# Office kiosk dashboard

A TV dashboard that rotates through screens: calendar (side list or full-week grid), Grafana
dashboards, weather, upcoming birthdays, or any web page. It starts at login, refreshes itself,
and keeps the screen awake only during business hours. A password-protected settings page on the
office network lets you change everything without touching files.

## Install on a new machine
Requirements: Linux with a GNOME desktop (tested on Rocky Linux 10). The installer offers to
install anything missing (python3, firefox, curl, glib2, openssl) with dnf. The installer file
bundles the Python packages; installing from a git clone downloads them instead.

**Easiest: straight from GitHub.** On the new machine, logged in to the desktop as the kiosk user,
open a terminal and either download the newest release:
```
curl -fLO https://github.com/seankann/linux-office-kiosk/releases/latest/download/office-kiosk-installer.sh
bash office-kiosk-installer.sh
```
or clone the repo with git (`sudo dnf install -y git` first if needed):
```
git clone https://github.com/seankann/linux-office-kiosk.git ~/linux-office-kiosk
cd ~/linux-office-kiosk && git checkout "$(git describe --tags --abbrev=0)"   # newest release
./install.sh
```
Either way it installs to `~/office-kiosk` (the clone is only the source; you can delete it
afterwards) and the kiosk starts with blank settings. Nightly updates work for both. Then see step 3
below for what the installer does.

**Or copy a kiosk's setup** (its settings and images) to a new machine:

1. **On the existing kiosk**, build the installer:
   ```
   cd ~/office-kiosk && ./make-package.sh              # copies this kiosk's settings and images
   cd ~/office-kiosk && ./make-package.sh --no-config  # or: start blank
   ```
   This makes `office-kiosk-installer.sh`, one file holding the current version of everything
   (`office-kiosk.tar.gz` is the same thing as a plain archive).
2. **Copy** `office-kiosk-installer.sh` to the new machine (USB stick, or
   `scp office-kiosk-installer.sh user@new-machine:`).
3. **On the new machine**, logged in to the desktop as the kiosk user, open a terminal:
   ```
   bash office-kiosk-installer.sh
   ```
   It installs to `~/office-kiosk`: the app, the background service, autostart, Stop/Start Kiosk
   launchers, and GNOME power/lock settings. It creates a random settings-page password, then asks
   before each step that needs sudo (installing missing packages, opening the firewall port, turning
   on auto-login). At the end it checks the kiosk is running and shows the settings-page address,
   IP, port and password ready to copy. Save the password then: it is shown only once.
4. Reboot. On the TV itself, turn off its eco/auto-standby and "no signal" sleep features.

Options: `--yes` answers yes to every question, `--no-system` skips the sudo steps (it lists
them for you to do by hand), `--dir PATH` installs somewhere else, `--replace-config` overwrites
an existing kiosk's settings with the packaged ones, `--ask-password` lets you type the password
instead, `--new-password` replaces an existing kiosk's password with a new random one.

**Updating a kiosk:** run a newer `office-kiosk-installer.sh` on it the same way. It replaces the
app but keeps that kiosk's settings, password, HTTPS certificate and images.

The settings password and HTTPS certificate are never copied; each kiosk gets its own.

## Settings page
`https://<kiosk-ip>:8090` from any computer on the network. The kiosk makes its own self-signed
certificate on first start, so the browser warns once; check and accept it. Plain `http://` links
redirect to HTTPS. After 5 wrong passwords (within 15 minutes) that computer is locked out for
3 minutes. If the kiosk's IP address changes, delete `admin_tls_*.pem` and restart the service
(`systemctl --user restart office-kiosk`) to get a certificate for the new address.
Edit screens, business hours, calendars, Grafana links, weather city and birthdays.
Changes appear on the TV within 30 seconds.
Change the password with `~/office-kiosk/set-password.sh`.

## Updates
Kiosks update themselves from the GitHub releases of
[seankann/linux-office-kiosk](https://github.com/seankann/linux-office-kiosk/releases).
Every night between 2 and 3 am a timer checks for a newer release. It installs it only outside
business hours, so the TV never restarts mid-day, and the dashboard reloads itself afterwards.
Settings, password, HTTPS certificate and images are kept.

Each update is checked before it's installed: the download must match its published SHA-256
checksum and carry the expected version. The current version is saved first, and if the new one
doesn't start within a minute the kiosk puts the old one back.

- Update now: `~/office-kiosk/update.sh` (or `--check` to only see if one is available)
- Last result: `~/.local/share/office-kiosk/update-status.json`
- Logs: `journalctl --user -u office-kiosk-update`
- Turn automatic updates off: add `"update": {"auto": false}` to `config.json`
- Use another repo (e.g. a fork): add `"update": {"repo": "owner/name"}` to `config.json`

## Files
- `config.json` - all settings (the settings page edits this; `config.json.bak` is the previous version).
- `server.py` - the kiosk server: dashboard (127.0.0.1:8080), Grafana proxy (127.0.0.1:8081),
  settings page (port 8090, network), calendar and weather fetching, keep-awake during business hours.
- `static/index.html` - the dashboard page. Add `?screen=N` to preview one screen.
- `admin/index.html` - the settings page.
- `kiosk-browser.sh` - starts Firefox full screen and restarts it if it crashes.
- `stop-kiosk.sh` / `start-kiosk.sh` - also in the app search as "Stop Kiosk" / "Start Kiosk".
- `update.sh` - installs the newest GitHub release (run nightly by `office-kiosk-update.timer`).
- `make-package.sh` - builds the installer; `.github/workflows/` builds releases on GitHub.

## Calendar
Any iCal (.ics) feed works.
- **Outlook / Microsoft 365:** Settings -> Calendar -> Shared calendars -> Publish a calendar ->
  copy the **ICS** link.
- **Google:** Calendar settings -> Integrate calendar -> "Secret address in iCal format".

## Grafana
Use a dashboard's external share link (Share -> Share externally). Grafana Cloud refuses to be
embedded, so the kiosk loads it through a local proxy (`grafana_proxy` in config.json) that removes
the blocking headers. If Grafana support enables `allow_embedding` on the stack, delete
`grafana_proxy` to load Grafana directly. Externally shared dashboards don't support template
variables; remove them from the queries or panels show "No data".

## Troubleshooting
- Server logs: `journalctl --user -u office-kiosk -f`
- Test without the TV: open http://127.0.0.1:8080 on the kiosk.
- Leave kiosk mode: press the Super key, search "Stop Kiosk". Reboot (or "Start Kiosk") to bring it back.
