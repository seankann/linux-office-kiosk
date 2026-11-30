#!/usr/bin/env bash
# Update this kiosk to the newest GitHub release.
#
#   ./update.sh            install the newest release now (if it's newer than this one)
#   ./update.sh --check    only say whether an update is available
#   ./update.sh --force    reinstall even if this version is already the newest
#   ./update.sh --auto     what the nightly timer runs: skips if updates are turned off
#                          (config.json "update": {"auto": false}) or it's business hours
#
# Settings, password, HTTPS certificate and images are kept. Before installing it saves the
# current version; if the new one doesn't come up, it puts the old one back.
# Logs: journalctl --user -u office-kiosk-update
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
STATE="$HOME/.local/share/office-kiosk"
ASSET="office-kiosk-installer.sh"
MODE=install AUTO=0 FORCE=0
for a in "$@"; do
  case "$a" in
    --check) MODE=check ;;
    --auto) AUTO=1 ;;
    --force) FORCE=1 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Unknown option: $a (see --help)"; exit 2 ;;
  esac
done
log() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
mkdir -p "$STATE"
exec 9>"$STATE/update.lock"
flock -n 9 || { log "Another update is already running."; exit 0; }

cfg() { python3 -c 'import json,sys; c=json.load(open(sys.argv[1]))
v=c
for k in sys.argv[2].split("."): v=v.get(k, {}) if isinstance(v, dict) else {}
print(v if v != {} else sys.argv[3])' "$DIR/config.json" "$1" "$2"; }
status() {  # remember the last result (for people and, later, the settings page)
  python3 -c 'import json,sys,time; json.dump({"when": time.strftime("%Y-%m-%dT%H:%M:%S"), "result": sys.argv[2],
  "version": sys.argv[3], "detail": sys.argv[4]}, open(sys.argv[1], "w"))' "$STATE/update-status.json" "$1" "${2:-}" "${3:-}"
}
semver() { [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; }

if [ "$AUTO" = 1 ] && [ "$(cfg update.auto True)" != "True" ]; then
  log "Automatic updates are turned off in config.json."; exit 0
fi
REPO="$(cfg update.repo "")"
[ -n "$REPO" ] || REPO="$(cat "$DIR/UPDATE_REPO" 2>/dev/null || true)"
[ -n "$REPO" ] || REPO="seankann/linux-office-kiosk"
if ! [[ "$REPO" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  log "No GitHub repo set. Add \"update\": {\"repo\": \"owner/linux-office-kiosk\"} to config.json."
  status error "" "no repo set"; exit 1
fi
CUR="$(cat "$DIR/VERSION" 2>/dev/null || true)"

# ---- newest release
API="${KIOSK_UPDATE_API:-https://api.github.com}/repos/$REPO/releases/latest"  # override is for testing
if ! REL="$(curl -fsSL --proto '=https' --max-time 30 -H 'Accept: application/vnd.github+json' \
             -A 'office-kiosk-updater' "$API")"; then
  log "Couldn't reach GitHub ($API)."; status error "" "GitHub unreachable"; exit 1
fi
read -r TAG URL SUM_URL < <(python3 -c 'import json,sys; r=json.loads(sys.argv[1]); a={x["name"]: x["browser_download_url"] for x in r.get("assets", [])}
print(r.get("tag_name", "-"), a.get(sys.argv[2], "-"), a.get(sys.argv[2] + ".sha256", "-"))' "$REL" "$ASSET")
NEW="${TAG#v}"
if ! semver "$NEW" || [ "$URL" = "-" ] || [ "$SUM_URL" = "-" ]; then
  log "The newest release ($TAG) isn't a kiosk release with $ASSET and its .sha256; skipping."
  status error "$NEW" "bad release"; exit 1
fi

# ---- is it newer?
if semver "$CUR"; then
  newest="$(printf '%s\n%s\n' "$CUR" "$NEW" | sort -V | tail -n1)"
  if [ "$FORCE" = 0 ] && { [ "$CUR" = "$NEW" ] || [ "$newest" = "$CUR" ]; }; then
    log "Up to date ($CUR)."; status ok "$CUR" "up to date"; exit 0
  fi
else
  log "This kiosk runs a local build (${CUR:-unknown version}); release $NEW is available."
fi
if [ "$MODE" = check ]; then
  log "Update available: ${CUR:-unknown} -> $NEW"; exit 0
fi

# ---- safety checks before touching anything
if [ -d "$DIR/.git" ]; then
  log "$DIR is a development checkout (has .git); update it with git instead."; exit 1
fi
if [ -z "$CUR" ] && [ "$FORCE" = 0 ]; then
  log "This kiosk wasn't installed from a package (no VERSION file). Run with --force to install $NEW."; exit 1
fi
if [ "$AUTO" = 1 ] && [ -x "$DIR/.venv/bin/python" ] && [ "$("$DIR/.venv/bin/python" -c 'import sys; sys.path.insert(0, sys.argv[1]); import server
print(server.in_business_hours(server.load_config()))' "$DIR" 2>/dev/null || echo False)" = "True" ]; then
  log "Update $NEW available; waiting until after business hours."; status waiting "$NEW" "business hours"; exit 0
fi

# ---- download and verify
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
log "Downloading $TAG from $REPO"
curl -fsSL --proto '=https' --max-time 300 -A 'office-kiosk-updater' -o "$TMP/$ASSET" "$URL"
curl -fsSL --proto '=https' --max-time 30 -A 'office-kiosk-updater' -o "$TMP/$ASSET.sha256" "$SUM_URL"
want="$(awk '{print $1; exit}' "$TMP/$ASSET.sha256")"
got="$(sha256sum "$TMP/$ASSET" | awk '{print $1}')"
if ! [[ "$want" =~ ^[0-9a-f]{64}$ ]] || [ "$want" != "$got" ]; then
  log "Checksum mismatch for $ASSET; not installing."; status error "$NEW" "checksum mismatch"; exit 1
fi
mkdir "$TMP/new"
LINE=$(awk '/^__PAYLOAD_BELOW__$/ { print NR + 1; exit }' "$TMP/$ASSET")
[ -n "$LINE" ] || { log "$ASSET isn't a kiosk installer; not installing."; status error "$NEW" "bad installer"; exit 1; }
tail -n +"$LINE" "$TMP/$ASSET" | tar -xz -C "$TMP/new"
PKG="$TMP/new/office-kiosk"
if [ "$(cat "$PKG/VERSION" 2>/dev/null)" != "$NEW" ] || [ ! -f "$PKG/install.sh" ]; then
  log "The downloaded package isn't version $NEW; not installing."; status error "$NEW" "version mismatch"; exit 1
fi

# ---- keep the current version so it can be put back
RB="$TMP/rollback/office-kiosk"
mkdir -p "$RB"
for f in server.py requirements.txt config.example.json README.md VERSION UPDATE_REPO install.sh update.sh \
         kiosk-browser.sh make-package.sh set-password.sh start-kiosk.sh stop-kiosk.sh; do
  [ -f "$DIR/$f" ] && cp -p "$DIR/$f" "$RB/"
done
for d in static admin wheels; do [ -d "$DIR/$d" ] && cp -rp "$DIR/$d" "$RB/"; done
tar -czf "$STATE/rollback-${CUR:-unknown}.tar.gz" -C "$TMP/rollback" office-kiosk

# ---- install, then make sure the new version is really running
healthy() {
  local port; port="$(cfg port 8080)"
  for _ in $(seq 1 60); do
    v="$(curl -fs --max-time 3 "http://127.0.0.1:$port/api/status" 2>/dev/null \
         | python3 -c 'import json,sys; print(json.load(sys.stdin).get("version", ""))' 2>/dev/null || true)"
    [ "$v" = "$1" ] && return 0
    sleep 1
  done
  return 1
}
log "Installing $NEW (was ${CUR:-unknown})"
if bash "$PKG/install.sh" --update --dir "$DIR" < /dev/null 9>&- && healthy "$NEW"; then  # 9>&-: children must not hold the lock
  log "Updated to $NEW. The TV reloads within 30 seconds."
  status ok "$NEW" "updated from ${CUR:-unknown}"
  ls -1t "$STATE"/rollback-*.tar.gz 2>/dev/null | tail -n +4 | xargs -r rm -f  # keep the last 3
  exit 0
fi

log "Version $NEW didn't start properly; putting ${CUR:-the previous version} back."
bash "$RB/install.sh" --yes --no-system --dir "$DIR" < /dev/null 9>&- || true
if [ -n "$CUR" ] && healthy "$CUR"; then
  log "Rolled back to $CUR."; status rolled-back "$CUR" "$NEW failed to start"
else
  log "Rollback didn't come up cleanly either; check: journalctl --user -u office-kiosk -n 50"
  status error "$CUR" "update and rollback failed"
fi
exit 1
