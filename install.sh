#!/usr/bin/env bash
# Install or update the office kiosk for the current user.
# Run as the kiosk user (NOT root), from a terminal inside the GNOME desktop session.
#
#   ./install.sh [options]
#     --yes              answer yes to every question (sudo steps included)
#     --dir PATH         where to install (default: ~/office-kiosk)
#     --replace-config   use the packaged settings even if this kiosk already has its own
#     --no-system        skip the steps that need sudo (packages, firewall, auto-login)
#     --ask-password     type the settings-page password yourself instead of getting a random one
#     --new-password     replace an existing settings-page password with a new random one
#     --update           used by update.sh: no questions, no sudo steps, keep everything local
#
# Re-running it is safe: it updates the app and keeps this kiosk's settings, password,
# HTTPS certificate and images.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/office-kiosk"
YES=0 REPLACE_CONFIG=0 SYSTEM=1 ASK_PW=0 NEW_PW=0 UPDATE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) YES=1 ;;
    --ask-password) ASK_PW=1 ;;
    --new-password) NEW_PW=1 ;;
    --dir) DEST="${2:?--dir needs a path}"; shift ;;
    --replace-config) REPLACE_CONFIG=1 ;;
    --no-system) SYSTEM=0 ;;
    --update) UPDATE=1 YES=1 SYSTEM=0 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)"; exit 2 ;;
  esac
  shift
done
mkdir -p "$DEST"
DEST="$(cd "$DEST" && pwd)"

say()  { printf '\n== %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
ask() {  # ask "question" -> 0 for yes
  [ "$YES" = 1 ] && return 0
  [ -t 0 ] || return 1
  local a; read -r -p "$1 [Y/n] " a
  [[ -z "$a" || "$a" =~ ^[Yy] ]]
}
SKIPPED=()

# ------------------------------------------------------------------ 0. checks
[ "$(id -u)" -ne 0 ] || { echo "Run this as the kiosk user, not root (it uses sudo when needed)."; exit 1; }
if ! systemctl --user show-environment >/dev/null 2>&1 || { [ "$UPDATE" = 0 ] && [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; }; then
  echo "Run this from a terminal inside the kiosk user's desktop session (not over plain SSH):"
  echo "it sets up a user service, autostart and GNOME settings for that session."
  exit 1
fi
[ "$UPDATE" = 1 ] || case "${XDG_CURRENT_DESKTOP:-}" in *GNOME*) ;; *) warn "this doesn't look like a GNOME session; power and lock settings may not apply." ;; esac
GIT_VERSION="" GIT_REPO=""
if [ ! -f "$SRC/VERSION" ] && [ -d "$SRC/.git" ] && command -v git >/dev/null; then
  # Run from a git clone: the release tag on this commit (v1.2.0 -> 1.2.0) is the version;
  # an untagged commit gets git-<id>, which the nightly updater replaces with the newest release.
  tag="$(git -C "$SRC" describe --tags --exact-match 2>/dev/null || true)"
  if [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then GIT_VERSION="${tag#v}"
  else GIT_VERSION="git-$(git -C "$SRC" rev-parse --short HEAD 2>/dev/null || echo unknown)"; fi
  url="$(git -C "$SRC" remote get-url origin 2>/dev/null || true)"
  [[ "$url" =~ github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$ ]] && GIT_REPO="${BASH_REMATCH[1]%.git}"
  [ "$SRC" != "$DEST" ] || warn "installing in place in a git clone: nightly updates skip it (update with git pull)."
fi
VERSION="$(cat "$SRC/VERSION" 2>/dev/null || echo "${GIT_VERSION:-unpackaged}")"
echo "Office kiosk $VERSION -> $DEST"

# ------------------------------------------------------------------ 1. system packages
say "Prerequisites"
declare -A PKG_FOR=([python3]=python3 [firefox]=firefox [curl]=curl [gdbus]=glib2 [gsettings]=glib2 [openssl]=openssl)
missing_cmds() { for c in "${!PKG_FOR[@]}"; do command -v "$c" >/dev/null || echo "$c"; done; }
mapfile -t missing < <(missing_cmds)
if [ ${#missing[@]} -gt 0 ]; then
  pkgs=$(for c in "${missing[@]}"; do echo "${PKG_FOR[$c]}"; done | sort -u | tr '\n' ' ')
  echo "Missing: ${missing[*]}"
  if [ "$SYSTEM" = 1 ] && command -v dnf >/dev/null && ask "Install them now with: sudo dnf install -y $pkgs?"; then
    # shellcheck disable=SC2086
    sudo dnf install -y $pkgs
  fi
  mapfile -t missing < <(missing_cmds)
  [ ${#missing[@]} -eq 0 ] || { echo "Still missing: ${missing[*]}. Install them and run this again."; exit 1; }
fi
python3 -c 'import venv, ensurepip' 2>/dev/null || { echo "python3 can't create virtual environments (install python3-pip / python3-venv)."; exit 1; }
echo "All present."

# ------------------------------------------------------------------ 2. app files
say "App files"
APP_FILES=(server.py requirements.txt config.example.json README.md VERSION UPDATE_REPO
           install.sh update.sh kiosk-browser.sh make-package.sh set-password.sh start-kiosk.sh stop-kiosk.sh)
if [ "$SRC" != "$DEST" ]; then
  for f in "${APP_FILES[@]}"; do [ -f "$SRC/$f" ] && cp -p "$SRC/$f" "$DEST/"; done
  for d in static admin wheels; do
    [ -d "$SRC/$d" ] || continue
    rm -rf "$DEST/$d.new"; cp -rp "$SRC/$d" "$DEST/$d.new"
    rm -rf "${DEST:?}/$d"; mv "$DEST/$d.new" "$DEST/$d"
  done
  if [ -f "$SRC/config.json" ]; then
    if [ ! -f "$DEST/config.json" ]; then
      cp -p "$SRC/config.json" "$DEST/config.json"; echo "Settings: copied from the package."
    elif [ "$REPLACE_CONFIG" = 1 ]; then
      cp -p "$DEST/config.json" "$DEST/config.json.bak"
      cp -p "$SRC/config.json" "$DEST/config.json"; echo "Settings: replaced with the package's (old ones in config.json.bak)."
    else
      echo "Settings: kept this kiosk's existing settings (use --replace-config to overwrite)."
    fi
  fi
  if [ -d "$SRC/media" ]; then
    mkdir -p "$DEST/media"
    cp -pn "$SRC/media/"* "$DEST/media/" 2>/dev/null || true
  fi
  rm -rf "$DEST/systemd"  # old unused copies of the service files
  if [ -n "$GIT_VERSION" ]; then  # from a git clone: record what was installed, for update.sh
    echo "$GIT_VERSION" > "$DEST/VERSION"
    [ -z "$GIT_REPO" ] || echo "$GIT_REPO" > "$DEST/UPDATE_REPO"
  fi
  echo "Copied version $VERSION."
else
  echo "Installing in place."
fi
DIR="$DEST"
if [ ! -f "$DIR/config.json" ]; then
  cp "$DIR/config.example.json" "$DIR/config.json"
  echo "Settings: started from the example; change them on the settings page after install."
fi
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$DIR/config.json" \
  || { echo "config.json is not valid JSON; fix it (or restore config.json.bak) and run again."; exit 1; }
chmod +x "$DIR"/*.sh "$DIR/server.py"
cfg_get() { python3 -c 'import json,sys; c=json.load(open(sys.argv[1]))
v=c
for k in sys.argv[2].split("."): v=v.get(k, {}) if isinstance(v, dict) else {}
print(v if v != {} else sys.argv[3])' "$DIR/config.json" "$1" "$2"; }

# ------------------------------------------------------------------ 3. python environment
say "Python packages"
if [ -d "$DIR/.venv" ] && ! "$DIR/.venv/bin/python" -c 'import sys' 2>/dev/null; then
  echo "Existing Python environment is broken (Python was probably upgraded); rebuilding it."
  rm -rf "$DIR/.venv"
fi
[ -d "$DIR/.venv" ] || python3 -m venv "$DIR/.venv"
PIP=("$DIR/.venv/bin/pip" install -q --disable-pip-version-check -r "$DIR/requirements.txt")
if compgen -G "$DIR/wheels/*.whl" >/dev/null; then
  "${PIP[@]}" --no-index --find-links "$DIR/wheels"   # bundled: no internet needed
else
  "${PIP[@]}"
fi
"$DIR/.venv/bin/python" -c 'import icalendar, recurring_ical_events' && echo "Installed."

# ------------------------------------------------------------------ 4. service
say "Kiosk service"
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/office-kiosk.service <<EOF
[Unit]
Description=Office kiosk dashboard server
After=graphical-session.target network-online.target
PartOf=graphical-session.target

[Service]
WorkingDirectory=$DIR
ExecStart="$DIR/.venv/bin/python" "$DIR/server.py"
Restart=always
RestartSec=5

[Install]
WantedBy=graphical-session.target
EOF
systemctl --user daemon-reload
systemctl --user enable -q office-kiosk.service
echo "Enabled."

# ------------------------------------------------------------------ 5. autostart + launchers
say "Automatic updates"
cat > ~/.config/systemd/user/office-kiosk-update.service <<EOF
[Unit]
Description=Office kiosk: install the newest GitHub release (after business hours)
After=network-online.target

[Service]
Type=oneshot
ExecStart="$DIR/update.sh" --auto
EOF
cat > ~/.config/systemd/user/office-kiosk-update.timer <<EOF
[Unit]
Description=Office kiosk: nightly update check

[Timer]
OnCalendar=*-*-* 02:00
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl --user daemon-reload
systemctl --user enable -q --now office-kiosk-update.timer
UPD_REPO="$(cfg_get update.repo "")"
[ -n "$UPD_REPO" ] || UPD_REPO="$(cat "$DIR/UPDATE_REPO" 2>/dev/null || true)"
if [ -n "$UPD_REPO" ]; then
  echo "Nightly check (2-3 am, installs only outside business hours) against github.com/$UPD_REPO."
else
  echo "Timer on, but no GitHub repo is set yet; updates start once a release package is installed."
fi

say "Autostart and launchers"
mkdir -p ~/.config/autostart ~/.local/share/applications
cat > ~/.config/autostart/office-kiosk-browser.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Office Kiosk Browser
Exec="$DIR/kiosk-browser.sh"
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=5
NoDisplay=true
EOF
cat > ~/.local/share/applications/office-kiosk-stop.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Stop Kiosk
Comment=Stop the office kiosk until next login or reboot
Exec="$DIR/stop-kiosk.sh"
Icon=process-stop
Terminal=false
EOF
cat > ~/.local/share/applications/office-kiosk-start.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Start Kiosk
Comment=Start the office kiosk again without rebooting
Exec="$DIR/start-kiosk.sh"
Icon=media-playback-start
Terminal=false
EOF
echo "Done (the browser opens at login; 'Stop Kiosk' / 'Start Kiosk' are in the app search)."

# ------------------------------------------------------------------ 6. GNOME power/lock
# Never suspend, never lock; blank after 10 min idle. During business hours the server holds
# an idle inhibitor (after hours too if "Turn the screen off" is unticked in the settings),
# so blanking only happens after hours.
say "Power and lock settings"
gs() { gsettings set "$@" 2>/dev/null || warn "couldn't set $*"; }
gs org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'
gs org.gnome.settings-daemon.plugins.power sleep-inactive-battery-type 'nothing'
gs org.gnome.desktop.session idle-delay 600
gs org.gnome.desktop.screensaver lock-enabled false
gs org.gnome.desktop.screensaver idle-activation-enabled true
gs org.gnome.desktop.notifications show-banners false
gs org.gnome.desktop.lockdown disable-lock-screen true
echo "Done."

# ------------------------------------------------------------------ 7. settings password
say "Settings page password"
PASSWORD=""        # shown once in the summary when this run created it
PW_STATE="kept"
if [ -f "$DIR/admin_password.json" ] && [ "$NEW_PW" = 0 ]; then
  echo "Already set; keeping it (--new-password makes a new one, ./set-password.sh lets you type one)."
elif [ "$UPDATE" = 1 ]; then
  warn "no settings password is set; run $DIR/set-password.sh."
elif [ "$ASK_PW" = 1 ] && [ -t 0 ]; then
  until "$DIR/.venv/bin/python" "$DIR/server.py" --set-password; do echo "Try again."; done
  PW_STATE="typed"
else
  PASSWORD="$("$DIR/.venv/bin/python" "$DIR/server.py" --generate-password)"
  PW_STATE="new"
  echo "Created a new random password (shown at the end)."
fi

# start (or restart onto the new code); on first start the server makes its HTTPS certificate
systemctl --user restart office-kiosk.service

# ------------------------------------------------------------------ 8. steps that need sudo
ADMIN_PORT="$(cfg_get admin.port 8090)"
say "System settings (need sudo)"
if [ "$UPDATE" = 1 ]; then
  echo "Skipped (update)."
elif [ "$SYSTEM" = 0 ]; then
  echo "Skipped (--no-system)."
  SKIPPED+=("Open the firewall: sudo firewall-cmd --permanent --add-port=${ADMIN_PORT}/tcp && sudo firewall-cmd --reload")
  SKIPPED+=("Auto-login: in /etc/gdm/custom.conf under [daemon] add AutomaticLoginEnable=True and AutomaticLogin=$USER")
else
  # firewall: let other computers reach the settings page
  if command -v firewall-cmd >/dev/null && systemctl is-active --quiet firewalld; then
    if ask "Open port $ADMIN_PORT in the firewall so other computers can reach the settings page?"; then
      sudo firewall-cmd -q --permanent --add-port="${ADMIN_PORT}/tcp" && sudo firewall-cmd -q --reload && echo "Firewall: port $ADMIN_PORT open."
    else
      SKIPPED+=("Open the firewall: sudo firewall-cmd --permanent --add-port=${ADMIN_PORT}/tcp && sudo firewall-cmd --reload")
    fi
  else
    echo "Firewall: firewalld isn't running; nothing to open."
  fi

  # auto-login: the kiosk user logs in by itself at boot
  GDM=/etc/gdm/custom.conf
  USER_RE='^[a-z_][a-z0-9_.-]*$'
  if [ -f "$GDM" ] && grep -Eq "^\s*AutomaticLogin\s*=\s*$USER\s*$" "$GDM" \
       && grep -Eq '^\s*AutomaticLoginEnable\s*=\s*[Tt]rue\s*$' "$GDM"; then
    echo "Auto-login: already on for $USER."
  elif [ ! -d /etc/gdm ]; then
    warn "GDM not found; set up automatic login for $USER in your display manager."
    SKIPPED+=("Turn on automatic login for $USER in your display manager")
  elif [[ "$USER" =~ $USER_RE ]] && ask "Log $USER in automatically at boot (edits $GDM, keeps a backup)?"; then
    sudo python3 - "$GDM" "$USER" <<'PY'
import os, shutil, sys
path, user = sys.argv[1], sys.argv[2]
lines = open(path).read().splitlines() if os.path.exists(path) else []
if os.path.exists(path):
    shutil.copy2(path, path + ".bak-office-kiosk")
out, in_daemon, done = [], False, False
for line in lines:
    s = line.strip()
    if s.startswith("["):
        in_daemon = s.lower() == "[daemon]"
        out.append(line)
        if in_daemon and not done:
            out += ["AutomaticLoginEnable=True", f"AutomaticLogin={user}"]
            done = True
        continue
    if in_daemon and s.split("=")[0].strip() in ("AutomaticLoginEnable", "AutomaticLogin"):
        continue  # replaced above
    out.append(line)
if not done:
    out = ["[daemon]", "AutomaticLoginEnable=True", f"AutomaticLogin={user}", ""] + out
tmp = path + ".tmp"
with open(tmp, "w") as f:
    f.write("\n".join(out) + "\n")
os.chmod(tmp, 0o644)
os.replace(tmp, path)
PY
    echo "Auto-login: on for $USER (previous file: $GDM.bak-office-kiosk)."
  else
    SKIPPED+=("Auto-login: in $GDM under [daemon] add AutomaticLoginEnable=True and AutomaticLogin=$USER")
  fi
fi

# ------------------------------------------------------------------ 9. check it works
say "Checking"
PORT="$(cfg_get port 8080)"
ok=0
for _ in $(seq 1 20); do
  curl -fs "http://127.0.0.1:$PORT/api/status" >/dev/null && { ok=1; break; }
  sleep 1
done
if [ "$ok" = 1 ]; then echo "Dashboard: running."; else
  warn "the dashboard isn't answering; see: journalctl --user -u office-kiosk -n 50"; fi
if [ "$(cfg_get admin.enabled True)" = "True" ]; then
  if curl -fsk -o /dev/null "https://127.0.0.1:$ADMIN_PORT/"; then
    echo "Settings page: running (HTTPS)."
  else
    warn "the settings page isn't answering on port $ADMIN_PORT."
  fi
fi

mapfile -t IPS < <(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+(\.[0-9]+){3}$' | grep -v '^127\.')
IP="${IPS[0]:-<this-machine-IP>}"
LINE="============================================================"
echo
echo "$LINE"
echo "  Office kiosk $VERSION installed in $DIR"
echo "$LINE"
echo "  Settings page (copy into a browser on any office computer):"
echo
echo "    https://$IP:$ADMIN_PORT"
echo
echo "  IP address:  $IP"
for extra in "${IPS[@]:1}"; do echo "               $extra  (also works)"; done
echo "  Port:        $ADMIN_PORT"
case "$PW_STATE" in
  new)   echo "  Password:    $PASSWORD"
         echo
         echo "  Save this password now (e.g. in your password manager): it is shown only"
         echo "  this once and can't be looked up later. To change it: $DIR/set-password.sh" ;;
  typed) echo "  Password:    the one you just typed" ;;
  *)     echo "  Password:    unchanged from the earlier install (it can't be shown;"
         echo "               re-run with --new-password to get a new one)" ;;
esac
if [ -f "$DIR/admin_tls_cert.pem" ]; then
  echo
  echo "  The browser warns about the certificate the first time. It is genuine if"
  echo "  its SHA-256 fingerprint is:"
  echo "    $(openssl x509 -in "$DIR/admin_tls_cert.pem" -noout -fingerprint -sha256 | cut -d= -f2)"
fi
echo "$LINE"
if [ ${#SKIPPED[@]} -gt 0 ]; then
  echo
  echo "Still to do:"
  for s in "${SKIPPED[@]}"; do echo "  - $s"; done
fi
cat <<EOF

Then reboot. On the TV itself, turn off its eco/auto-standby and "no signal" sleep features.
EOF
