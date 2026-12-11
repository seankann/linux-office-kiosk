# Office kiosk dashboard

A TV dashboard that rotates through screens: calendar (side list or full-week grid), Grafana
dashboards, weather, upcoming birthdays, NHL/NFL/NBA/MLB and soccer team schedules, notice boards or any web page. It starts at login,
refreshes itself, and keeps the screen awake only during business hours. A password-protected
HTTPS settings page on the office network lets you change everything without touching files, and
the kiosk updates itself from GitHub releases overnight.

> **Tested on:** Rocky Linux 10.3 with the GNOME desktop, driving a TV at 1920×1080 (1080p).
> 1080p is the recommended resolution; the layout is designed for a 16:9 screen.

![Dashboard overview](docs/screenshots/01-dashboard.png)

## Contents
- [On the TV](#on-the-tv)
- [Settings page](#settings-page)
- [Install on a new machine](#install-on-a-new-machine)
- [Updates](#updates)
- [Files](#files)
- [Calendar](#calendar)
- [Grafana](#grafana)
- [Sports](#sports)
- [Troubleshooting](#troubleshooting)

## On the TV
The kiosk cycles through the screens you set up on the settings page. Every screen has the same
header: the title from the settings page, today's date and a large clock. The dots at the bottom
show where you are in the rotation, and the bottom-right corner shows when the data was last
refreshed. Screenshots are at 1080p, with the company name, city and calendar entries masked.

### Overview: upcoming events + weather
Any mix of the Calendar, Grafana, Weather and Birthdays panels can share one screen. This one pairs
the upcoming-events list (grouped under Today, Tomorrow and then each date) with the weather.

![Overview](docs/screenshots/01-dashboard.png)

### This week: full-week calendar grid
A calendar-only screen switches to a seven-day grid starting today. Today is highlighted, each
event shows its time (or "All day"), and empty days say "No events". Each calendar feed keeps its
own colour.

![Week calendar](docs/screenshots/02-week-calendar.png)

### Weather: hourly + 7-day forecast
Current conditions (temperature, feels like, high/low, wind and gusts, humidity, sunrise and
sunset), the next 12 hours, and 7 days ahead with the chance of rain. Units are °C or °F.

![Weather](docs/screenshots/03-weather.png)

### Upcoming birthdays
Birthdays coming up within the window you set, with a friendly "This Tuesday"-style countdown.

![Birthdays](docs/screenshots/04-birthdays.png)

### Webboard: notices and announcements
A notice written on the settings page, shown full screen under its board name.

![Webboard announcement](docs/screenshots/05-announcement.png)

### Sports: your teams' next 7 days
NHL, NFL, NBA, MLB and soccer teams you follow, as a week grid (a row per team) or side-by-side team
cards, with start times and TV channels, results, and live scores during games. See [Sports](#sports).

Image slideshows (from the **Images** tab) and any web page can also be screens.

## Settings page
Open `https://<kiosk-ip>:8090` from any computer on the office network. The kiosk makes its own
self-signed certificate on first start, so the browser warns once; check and accept it. Plain
`http://` links redirect to HTTPS. After 5 wrong passwords (within 15 minutes) that computer is
locked out for 3 minutes. If the kiosk's IP address changes, delete `admin_tls_*.pem` and restart
the service (`systemctl --user restart office-kiosk`) to get a certificate for the new address.

It opens on a **Status** tab: the installed version next to the newest GitHub release, the last
update run, whether the TV browser, calendars, weather and sports feeds are working, and the
machine's uptime, memory and disk.

Changes appear on the TV within 30 seconds. Change the password with
`~/office-kiosk/set-password.sh`.

### Screens
The rotation. The kiosk shows these in order, then starts over. For each screen set a name, how
long to show it (seconds) and a type. A **Dashboard** screen shows any of the Calendar, Grafana,
Weather and Birthdays panels (tick the ones you want); a **Webboard** screen shows one of your
boards; a **Sports** screen shows teams picked on the Sports tab. Use ↑ ↓ to reorder, ✕ to remove, and **+ Add screen** to add one.

![Screens tab](docs/screenshots/admin-01-screens.png)

### Webboards
Write news or notices with a small editor: styles and sizes, bold/italic/underline/strikethrough,
text and highlight colour, lists, indent and alignment, links, images and dividers, plus undo/redo.
The dark box is the TV's shape: what you see is what the TV shows. The board name becomes its
heading on the TV. Use **+ New board** for more boards, then add a Webboard screen on the
**Screens** tab to put one in the rotation.

![Webboards tab](docs/screenshots/admin-02-webboards.png)

### Images
Upload JPG/PNG images for an image slideshow screen. Uploads and deletions take effect right away.

### Calendar
One or more iCal (.ics) feeds, each with a name and its own colour, plus how many days ahead to
show. See [Calendar](#calendar) for where to find the ICS link in Outlook or Google.

![Calendar tab](docs/screenshots/admin-03-calendar.png)

### Grafana
Dashboards by their external share link (Share → Share externally), each with a heading shown on
the TV. See [Grafana](#grafana) for embedding notes.

![Grafana tab](docs/screenshots/admin-04-grafana.png)

### Birthdays
Names with a month and day, and how many days ahead to show them ("Show the next (days)"). Add a
screen showing **Birthdays** on the **Screens** tab to put them in the rotation.

![Birthdays tab](docs/screenshots/admin-05-birthdays.png)

### Sports
Pick a league (NHL, NFL, NBA, MLB or a soccer league) and tick the teams to follow; there's a search box. Then add a
**Sports** screen on the **Screens** tab. See [Sports](#sports).

### Settings
- **General:** the title shown at the top of every screen.
- **Business hours:** the days and the from/until times. Outside these hours the dashboard is
  replaced by a dim clock and, if **Turn the screen off outside business hours** is ticked, the
  display turns off so the TV can sleep. Untick it if the TV doesn't wake by itself in the morning
  (many TVs go into standby when the signal stops): the screen then stays on all night.
- **Weather:** turn it on or off, the city (add a province or country if needed, e.g.
  "London, Ontario") and units (°C or °F).

![Settings tab](docs/screenshots/admin-06-settings.png)

## Install on a new machine
Requirements: Linux with a GNOME desktop (tested on Rocky Linux 10.3 at 1080p). The installer
offers to install anything missing (python3, firefox, curl, glib2, openssl) with dnf. The installer
file bundles the Python packages; installing from a git clone downloads them instead.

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
4. Set the display to 1920×1080 (GNOME Settings → Displays) if it isn't already, then reboot. On
   the TV itself, turn off its eco/auto-standby and "no signal" sleep features.

Options: `--yes` answers yes to every question, `--no-system` skips the sudo steps (it lists
them for you to do by hand), `--dir PATH` installs somewhere else, `--replace-config` overwrites
an existing kiosk's settings with the packaged ones, `--ask-password` lets you type the password
instead, `--new-password` replaces an existing kiosk's password with a new random one.

**Updating a kiosk:** run a newer `office-kiosk-installer.sh` on it the same way. It replaces the
app but keeps that kiosk's settings, password, HTTPS certificate and images.

The settings password and HTTPS certificate are never copied; each kiosk gets its own.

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
- `docs/screenshots/` - the images used in this README.

## Calendar
Any iCal (.ics) feed works.
- **Outlook / Microsoft 365:** Settings -> Calendar -> Shared calendars -> Publish a calendar ->
  copy the **ICS** link.
- **Google:** Calendar settings -> Integrate calendar -> "Secret address in iCal format".

Treat the ICS link like a password: anyone with it can read the calendar.

## Grafana
Use a dashboard's external share link (Share -> Share externally). Grafana Cloud refuses to be
embedded, so the kiosk loads it through a local proxy (`grafana_proxy` in config.json) that removes
the blocking headers. If Grafana support enables `allow_embedding` on the stack, delete
`grafana_proxy` to load Grafana directly. Externally shared dashboards don't support template
variables; remove them from the queries or panels show "No data".

## Sports
On the **Sports** tab, pick a league and tick the teams to follow. Leagues: NHL, NFL, NBA and MLB,
plus soccer: MLS (e.g. Toronto FC), Premier League, La Liga, Serie A, Bundesliga, Ligue 1, Champions
League and Liga MX. A club that plays in two competitions (say, the Premier League and the Champions
League) is picked once per league to see both sets of matches. Then on the
**Screens** tab add a screen of type **Sports**, tick which of those teams it shows (up to 8), put
them in order with the arrows, and choose a layout:
- **Week grid:** a row per team and a column per day, for the next 7 days.
- **Team cards:** the teams side by side, each listing its games.

Each team shows its last result; games show the opponent, home (vs) or away (@), start time and
TV channels, then the final score afterwards (W/L, D for a soccer draw, T for a tie). While a team is playing the score updates
every couple of minutes. Schedules come from ESPN's public data feeds (no account or key); these
aren't an official API, so if ESPN changes them the screen shows the last schedule it fetched and
the Status tab shows the error.

## Troubleshooting
- Server logs: `journalctl --user -u office-kiosk -f`
- Test without the TV: open http://127.0.0.1:8080 on the kiosk.
- Preview one screen: http://127.0.0.1:8080/?screen=N
- Leave kiosk mode: press the Super key, search "Stop Kiosk". Reboot (or "Start Kiosk") to bring it back.
- Layout looks cramped or stretched: check the display is set to 1920×1080 in GNOME Settings → Displays.
- Screen asleep in the morning: tick off **Turn the screen off outside business hours** (Settings tab) so the TV never loses signal.
