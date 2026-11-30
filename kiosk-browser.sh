#!/usr/bin/env bash
# Launch Firefox fullscreen on the dashboard; restart it if it ever exits/crashes.
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
PORT="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("port",8080))' "$DIR/config.json")"
URL="http://127.0.0.1:${PORT}/"
PROFILE="$HOME/.local/share/office-kiosk/firefox-profile"
mkdir -p "$PROFILE"

# Profile prefs: no crash/restore prompts, no first-run pages, no update nags.
cat > "$PROFILE/user.js" <<'PREFS'
user_pref("browser.sessionstore.resume_from_crash", false);
user_pref("browser.sessionstore.max_resumed_crashes", 0);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("browser.aboutwelcome.enabled", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("app.update.auto", false);
user_pref("browser.tabs.warnOnClose", false);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("browser.translations.automaticallyPopup", false);
user_pref("media.autoplay.default", 0);
// enable add-ons dropped into the profile's extensions/ folder (Ignore X-Frame-Options)
user_pref("extensions.autoDisableScopes", 14);
PREFS

# Wait for the local server (up to ~2 min) so the first paint isn't an error page.
for _ in $(seq 1 60); do curl -fs "$URL/api/status" >/dev/null && break; sleep 2; done

# At login GNOME is still starting up and shows the Activities overview; a window
# that asks for fullscreen during that time often doesn't get it. Close the
# overview, wait until it's really gone, then give the shell a few more seconds.
overview_active() {
  gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
    --method org.freedesktop.DBus.Properties.Get org.gnome.Shell OverviewActive 2>/dev/null \
    | grep -q true
}
for _ in $(seq 1 30); do
  gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
    --method org.freedesktop.DBus.Properties.Set org.gnome.Shell OverviewActive "<false>" \
    >/dev/null 2>&1
  overview_active || break
  sleep 1
done
sleep 8

while true; do
  firefox --kiosk --no-remote --profile "$PROFILE" "$URL"
  sleep 5
done
