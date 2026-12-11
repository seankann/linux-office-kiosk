#!/usr/bin/env python3
"""Office kiosk server.

- Serves the dashboard page from ./static
- /api/config    -> display settings (no secrets beyond what's in config.json)
- /api/calendar  -> upcoming events merged from the ICS feeds in config.json
- /api/sports    -> next 7 days of games for teams on Sports screens (ESPN: NHL, MLB, NBA, NFL, soccer)
- /api/status    -> whether we're inside business hours
- settings page (/api/system) -> machine health and installed vs newest GitHub release
- Keeps the GNOME session awake during business hours (idle inhibitor) and
  lets the screen blank normally outside them.
"""
import datetime as dt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
STATIC = os.path.join(BASE, "static")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
try:  # written by make-package.sh; the dashboard reloads itself when this changes after an update
    with open(os.path.join(BASE, "VERSION")) as _f:
        APP_VERSION = _f.read().strip() or "dev"
except OSError:
    APP_VERSION = "dev"
STARTED_AT = time.time()


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


def tz(cfg):
    return ZoneInfo(cfg.get("timezone", "UTC"))


def in_business_hours(cfg, now=None):
    bh = cfg["business_hours"]
    now = now or dt.datetime.now(tz(cfg))
    if DAYS[now.weekday()] not in [d.lower()[:3] for d in bh["days"]]:
        return False
    start = dt.time.fromisoformat(bh["start"])
    end = dt.time.fromisoformat(bh["end"])
    return start <= now.time() < end


def keep_screen_on(cfg, now=None):
    """Hold the display awake: always during business hours, and after hours too unless the
    settings let it sleep (some TVs go into standby when the signal stops and stay there)."""
    return in_business_hours(cfg, now) or not cfg["business_hours"].get("sleep_after_hours", True)


# ---------------------------------------------------------------- calendar
_cal_cache = {"at": 0.0, "data": None}
_cal_lock = threading.Lock()


def _to_dt(value, zone):
    """Normalise ICS date/datetime values to aware datetimes in `zone`."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=zone)
        return value.astimezone(zone), False
    # all-day event (plain date)
    return dt.datetime.combine(value, dt.time.min, zone), True


def fetch_events(cfg):
    zone = tz(cfg)
    now = dt.datetime.now(zone)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + dt.timedelta(days=int(cfg.get("calendar_days_ahead", 7)) + 1)
    events, errors = [], []

    for cal in cfg.get("calendars", []):
        try:
            req = urllib.request.Request(cal["ics_url"], headers={"User-Agent": "office-kiosk/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                ical = icalendar.Calendar.from_ical(r.read())
            for ev in recurring_ical_events.of(ical).between(start, end):
                s, all_day = _to_dt(ev.get("DTSTART").dt, zone)
                e_raw = ev.get("DTEND")
                e = _to_dt(e_raw.dt, zone)[0] if e_raw else s
                if e <= now and not all_day:
                    continue  # already finished today
                if all_day and e <= start:
                    continue
                events.append({
                    "title": str(ev.get("SUMMARY", "(no title)")),
                    "location": str(ev.get("LOCATION", "") or ""),
                    "start": s.isoformat(),
                    "end": e.isoformat(),
                    "all_day": all_day,
                    "calendar": cal.get("name", ""),
                    "color": cal.get("color", "#4f8ff7"),
                })
        except Exception as exc:  # keep the dashboard alive if one feed fails
            log("calendar error:", cal.get("name"), exc)
            errors.append(f"{cal.get('name', 'calendar')}: {exc.__class__.__name__}")

    events.sort(key=lambda x: (x["start"], not x["all_day"]))
    return {"events": events, "errors": errors, "updated": now.isoformat()}


def get_calendar(cfg):
    ttl = 60 * float(cfg.get("calendar_refresh_minutes", 5))
    with _cal_lock:
        if _cal_cache["data"] is None or time.time() - _cal_cache["at"] > ttl:
            fresh = fetch_events(cfg)
            # if every feed failed, keep showing the last good data
            if fresh["events"] or not _cal_cache["data"] or not fresh["errors"]:
                _cal_cache["data"] = fresh
            else:
                _cal_cache["data"]["errors"] = fresh["errors"]
            _cal_cache["at"] = time.time()
        return _cal_cache["data"]


# ---------------------------------------------------------------- weather
# Open-Meteo: free, no API key. Location comes from config "weather": {"city": ...}
# (or explicit "latitude"/"longitude").
_wx_cache = {"at": 0.0, "key": None, "data": None, "error": None}
_wx_lock = threading.Lock()
_geo_cache = {}


def _get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "office-kiosk/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def _locate(wcfg):
    if "latitude" in wcfg and "longitude" in wcfg:
        return float(wcfg["latitude"]), float(wcfg["longitude"]), wcfg.get("label") or wcfg.get("city", "")
    city = wcfg.get("city", "Toronto")
    if city not in _geo_cache:
        q = urllib.parse.urlencode({"name": city.split(",")[0].strip(), "count": 10})
        res = _get_json(f"https://geocoding-api.open-meteo.com/v1/search?{q}").get("results") or []
        if not res:
            raise ValueError(f"city not found: {city}")
        # "Toronto, ON" / "London, Ontario" / "Paris, FR": prefer a result matching the extra part
        extra = city.split(",", 1)[1].strip().lower() if "," in city else ""
        best = next((r for r in res if extra and extra in
                     (str(r.get("admin1", "")) + " " + str(r.get("country", "")) + " " +
                      str(r.get("country_code", ""))).lower()), res[0])
        _geo_cache[city] = (best["latitude"], best["longitude"], best["name"])
    lat, lon, name = _geo_cache[city]
    return lat, lon, wcfg.get("label") or name


def fetch_weather(cfg):
    wcfg = cfg.get("weather") or {}
    lat, lon, label = _locate(wcfg)
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "timezone": cfg.get("timezone", "auto"),
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,"
                   "wind_speed_10m,wind_gusts_10m,is_day,precipitation",
        "hourly": "temperature_2m,weather_code,precipitation_probability,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,sunrise,sunset",
        "forecast_days": 7, "wind_speed_unit": "kmh",
        "temperature_unit": "fahrenheit" if wcfg.get("units") == "imperial" else "celsius",
    })
    data = _get_json(f"https://api.open-meteo.com/v1/forecast?{q}")
    data["label"] = label
    return data


def get_weather(cfg):
    ttl = 60 * float((cfg.get("weather") or {}).get("refresh_minutes", 15))
    key = json.dumps(cfg.get("weather"), sort_keys=True)
    with _wx_lock:
        stale = _wx_cache["data"] is None or _wx_cache["key"] != key or time.time() - _wx_cache["at"] > ttl
        if stale:
            try:
                _wx_cache.update(data=fetch_weather(cfg), key=key, at=time.time(), error=None)
            except Exception as exc:  # keep showing the last good forecast
                log("weather error:", exc)
                _wx_cache["error"] = str(exc)
                if _wx_cache["data"] is None or _wx_cache["key"] != key:
                    return {"error": str(exc)}
                _wx_cache["at"] = time.time() - ttl + 120  # retry in 2 min
        return _wx_cache["data"]


# ---------------------------------------------------------------- sports
# ESPN's public site API: free, no key. Teams picked on the settings page are kept in
# config "sports": {"teams": [{"league": "nhl", "id": "21", "name": ..., "abbr": ...}]}; a screen
# {"sports": {"teams": ["nhl:21", ...], "layout": "grid" | "cards"}} shows their next 7 days.
SPORTS = {"nhl": "hockey/nhl", "mlb": "baseball/mlb", "nba": "basketball/nba", "nfl": "football/nfl",
          "mls": "soccer/usa.1", "epl": "soccer/eng.1", "laliga": "soccer/esp.1", "seriea": "soccer/ita.1",
          "bundesliga": "soccer/ger.1", "ligue1": "soccer/fra.1", "ucl": "soccer/uefa.champions", "ligamx": "soccer/mex.1"}
SOCCER = {k for k, v in SPORTS.items() if v.startswith("soccer/")}  # draws; fixtures listed separately
SPORTS_TEAM_ID_RE = re.compile(r"^\d{1,6}$")
ESPN_API = "https://site.api.espn.com/apis/site/v2/sports"
ESPN_LOGO_RE = re.compile(r"^https://a\.espncdn\.com/[A-Za-z0-9/._-]{1,200}\.png$")
SPORTS_SCHEDULE_TTL = 30 * 60   # a team's season schedule
SPORTS_LIVE_TTL = 60            # today's scoreboard, only fetched while a picked team is playing
_sports_cache = {}              # url -> (fetched_at, data)
_sports_lock = threading.Lock()
_sports_status = {"at": 0.0, "error": None}


def _espn(path, ttl):
    """GET an ESPN feed, cached for ttl seconds; on failure keep using the last good copy."""
    url = f"{ESPN_API}/{path}"
    with _sports_lock:
        hit = _sports_cache.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        data = _get_json(url)
    except Exception as exc:
        log("sports error:", url, exc)
        _sports_status["error"] = str(exc)
        if not hit:
            raise
        with _sports_lock:  # try again in 2 minutes
            _sports_cache[url] = (time.time() - ttl + min(ttl, 120), hit[1])
        return hit[1]
    with _sports_lock:
        now = time.time()
        for k in [k for k, (at, _) in _sports_cache.items() if now - at > 2 * 86400]:
            del _sports_cache[k]  # old daily scoreboards
        _sports_cache[url] = (now, data)
    _sports_status.update(at=time.time(), error=None)
    return data


def _espn_logos(team):
    """(logo for light backgrounds, logo for dark backgrounds), ESPN CDN links only."""
    light = dark = ""
    for lg in team.get("logos") or []:
        rel, href = lg.get("rel") or [], str(lg.get("href", ""))
        if not ESPN_LOGO_RE.match(href) or "scoreboard" in rel:
            continue
        if "dark" in rel and not dark:
            dark = href
        elif "default" in rel and not light:
            light = href
    return light, dark or light


def sports_teams(league):
    """All teams in a league: [{id, name, abbr, color, logo, logo_dark}], sorted by name."""
    data = _espn(f"{SPORTS[league]}/teams", 24 * 3600)
    out = []
    for item in data["sports"][0]["leagues"][0]["teams"]:
        t = item["team"]
        light, dark = _espn_logos(t)
        color = str(t.get("color") or "")
        out.append({"id": str(t["id"]), "name": str(t.get("displayName", "")), "abbr": str(t.get("abbreviation", "")),
                    "color": "#" + color if re.fullmatch(r"[0-9a-fA-F]{6}", color) else "",
                    "logo": light, "logo_dark": dark})
    return sorted(out, key=lambda t: t["name"])


def _score(c):
    s = c.get("score")
    return str(s.get("displayValue", "")) if isinstance(s, dict) else ("" if s is None else str(s))


def _sports_game(event, team_id, tie="T"):
    """One game from the point of view of team_id (None if that team isn't in it)."""
    comp = (event.get("competitions") or [{}])[0]
    teams = comp.get("competitors") or []
    us = next((c for c in teams if str(c.get("team", {}).get("id")) == team_id), None)
    them = next((c for c in teams if c is not us), None)
    if not us or not them:
        return None
    st = (comp.get("status") or {}).get("type") or {}
    opp = them.get("team") or {}
    light, dark = _espn_logos(opp)
    tv = []
    for b in comp.get("broadcasts") or []:
        for n in ([b.get("media", {}).get("shortName")] if b.get("media") else b.get("names") or []):
            if n and n not in tv:
                tv.append(str(n))
    off = st.get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_SUSPENDED", "STATUS_ABANDONED")
    result = ""
    if st.get("state") == "post" and not off:
        if us.get("winner") is True:
            result = "W"
        elif them.get("winner") is True:
            result = "L"
        elif _score(us) != "" and _score(us) == _score(them):
            result = tie  # T, or D for a soccer draw
    return {
        "id": str(event.get("id")),
        "start": dt.datetime.fromisoformat(event["date"].replace("Z", "+00:00")).isoformat(),
        "state": st.get("state", "pre"),          # pre / in / post
        "detail": str(st.get("shortDetail", "")),  # "Final/OT", "2nd 10:32", "Postponed"
        "off": off, "result": result,
        "home": us.get("homeAway") == "home",
        "opp": {"abbr": str(opp.get("abbreviation", "")), "name": str(opp.get("shortDisplayName") or opp.get("displayName", "")),
                "logo": light, "logo_dark": dark},
        "us": _score(us), "them": _score(them), "win": us.get("winner"),
        "tv": tv[:3],
    }


def _sports_live(league, games):
    """Put live scores from the league's scoreboard onto games that are on now."""
    now = dt.datetime.now(dt.timezone.utc)
    eastern = ZoneInfo("America/New_York")  # ESPN's scoreboard days are US Eastern dates
    for g in games:
        start = dt.datetime.fromisoformat(g["start"])
        if g["state"] == "post" or g["off"] or not (now - dt.timedelta(hours=8) <= start <= now + dt.timedelta(minutes=10)):
            continue
        day = start.astimezone(eastern).strftime("%Y%m%d")
        try:
            board = _espn(f"{SPORTS[league]}/scoreboard?dates={day}", SPORTS_LIVE_TTL)
        except Exception:
            continue
        ev = next((e for e in board.get("events") or [] if str(e.get("id")) == g["id"]), None)
        team_id = g.get("_team")
        live = _sports_game(ev, team_id, "D" if league in SOCCER else "T") if ev else None
        if live:
            g.update({k: live[k] for k in ("state", "detail", "off", "result", "us", "them", "win")})


def get_sports(cfg):
    """The next 7 days (kiosk time) for every team shown on a Sports screen."""
    zone = tz(cfg)
    today = dt.datetime.now(zone).date()
    days = [today + dt.timedelta(days=d) for d in range(7)]
    start = dt.datetime.combine(today, dt.time(), zone)
    end = start + dt.timedelta(days=7)
    wanted = {k for s in cfg.get("screens", []) for k in ((s.get("sports") or {}).get("teams") or [])}
    picked = {f"{t['league']}:{t['id']}": t for t in (cfg.get("sports") or {}).get("teams", [])}
    teams, errors = {}, []
    for key in sorted(wanted & set(picked)):
        t = picked[key]
        league, tid = t["league"], t["id"]
        info = {"league": league, "name": t.get("name", ""), "abbr": t.get("abbr", ""), "color": "", "logo": "",
                "logo_dark": "", "games": [], "last": None}
        try:
            meta = next((m for m in sports_teams(league) if m["id"] == tid), None)
            if meta:
                info.update({k: meta[k] for k in ("name", "abbr", "color", "logo", "logo_dark")})
            events = _espn(f"{SPORTS[league]}/teams/{tid}/schedule", SPORTS_SCHEDULE_TTL).get("events") or []
            if league in SOCCER:  # soccer lists results and upcoming fixtures separately
                events += _espn(f"{SPORTS[league]}/teams/{tid}/schedule?fixture=true", SPORTS_SCHEDULE_TTL).get("events") or []
        except Exception as exc:
            errors.append(f"{info['name'] or key}: {exc}")
            teams[key] = info
            continue
        games, seen = [], set()
        for ev in events:
            try:
                g = _sports_game(ev, tid, "D" if league in SOCCER else "T")
            except (KeyError, ValueError):
                continue
            if not g or g["id"] in seen:
                continue
            seen.add(g["id"])
            when = dt.datetime.fromisoformat(g["start"])
            if start <= when < end or g["state"] == "in":
                g["_team"] = tid
                games.append(g)
            elif when < start and g["state"] == "post" and not g["off"] and (
                    not info["last"] or g["start"] > info["last"]["start"]):
                info["last"] = g  # most recent result (soccer lists them newest first)
        _sports_live(league, games)
        for g in games:
            g.pop("_team", None)
        info["games"] = sorted(games, key=lambda g: g["start"])
        teams[key] = info
    return {"days": [d.isoformat() for d in days], "teams": teams, "errors": errors}


# ---------------------------------------------------------------- keep-awake
class AwakeKeeper(threading.Thread):
    """Holds a GNOME idle/suspend inhibitor during business hours (or always, if the
    settings say the screen should stay on after hours)."""

    daemon = True

    def __init__(self):
        super().__init__()
        self.proc = None

    def _start(self):
        if shutil.which("gnome-session-inhibit"):
            cmd = ["gnome-session-inhibit", "--inhibit", "idle:suspend",
                   "--reason", "Office kiosk business hours", "sleep", "infinity"]
        else:
            cmd = ["systemd-inhibit", "--what=idle:sleep", "--who=office-kiosk",
                   "--why=Business hours", "sleep", "infinity"]
        self.proc = subprocess.Popen(cmd)
        # wake the display if it blanked overnight
        subprocess.run(["gdbus", "call", "--session", "--dest", "org.gnome.ScreenSaver",
                        "--object-path", "/org/gnome/ScreenSaver",
                        "--method", "org.gnome.ScreenSaver.SetActive", "false"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log("keeping the screen awake (inhibiting idle/sleep)")

    def _stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=5)
            self.proc = None
            log("after hours: screen may blank")

    def run(self):
        while True:
            try:
                want = keep_screen_on(load_config())
                alive = self.proc is not None and self.proc.poll() is None
                if want and not alive:
                    self._start()
                elif not want and self.proc:
                    self._stop()
            except Exception as exc:
                log("awake keeper error:", exc)
            time.sleep(30)


# ---------------------------------------------------------------- grafana proxy
# Grafana Cloud sends "X-Frame-Options: deny", which stops the dashboard loading
# in the kiosk's iframe. This forwards requests to Grafana on a second local
# port and drops that header, so the browser sees an embeddable page.
# Remove once Grafana support enables allow_embedding on the stack.
DROP_RESPONSE_HEADERS = {"x-frame-options", "transfer-encoding", "connection",
                         "keep-alive", "content-length", "strict-transport-security",
                         "alt-svc"}
DROP_REQUEST_HEADERS = {"host", "connection", "keep-alive", "origin", "referer",
                        "upgrade", "proxy-connection", "te", "content-length",
                        # Firefox marks iframe loads with these; Grafana Cloud then adds
                        # "frame-ancestors 'none'" to its CSP, so don't send them
                        "sec-fetch-dest", "sec-fetch-site", "sec-fetch-mode", "sec-fetch-user"}


def strip_frame_ancestors(csp):
    """Remove the frame-ancestors directive from a Content-Security-Policy value."""
    parts = [p.strip() for p in csp.split(";")]
    return "; ".join(p for p in parts if p and not p.lower().startswith("frame-ancestors"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None  # pass redirects back to the browser instead of following them


_opener = urllib.request.build_opener(_NoRedirect)


def proxy_upstream(cfg):
    return (cfg.get("grafana_proxy") or {}).get("upstream", "").rstrip("/")


def proxy_port(cfg):
    return int((cfg.get("grafana_proxy") or {}).get("port", 8081))


class GrafanaProxy(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _forward(self):
        upstream = proxy_upstream(load_config())
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP_REQUEST_HEADERS}
        req = urllib.request.Request(upstream + self.path, data=body, headers=headers,
                                     method=self.command)
        try:
            resp = _opener.open(req, timeout=60)
        except urllib.error.HTTPError as err:  # 3xx/4xx/5xx: still pass through
            resp = err
        except Exception as exc:
            log("grafana proxy error:", self.path, exc)
            self.send_error(502, "Grafana unreachable")
            return
        with resp:
            data = resp.read()
            self.send_response(resp.status if hasattr(resp, "status") else resp.code)
            for k, v in resp.headers.items():
                lk = k.lower()
                if lk in DROP_RESPONSE_HEADERS:
                    continue
                if lk in ("content-security-policy", "content-security-policy-report-only"):
                    v = strip_frame_ancestors(v)
                    if not v:
                        continue
                if lk == "location" and v.startswith(upstream):
                    v = v[len(upstream):] or "/"
                if lk == "set-cookie":  # make cookies valid for the local origin
                    v = ";".join(p for p in v.split(";")
                                 if not p.strip().lower().startswith("domain="))
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _forward


def panel_url(cfg, url):
    """Point Grafana panel URLs at the local proxy when it's enabled."""
    upstream = proxy_upstream(cfg)
    if upstream and url.startswith(upstream):
        return f"http://127.0.0.1:{proxy_port(cfg)}{url[len(upstream):]}"
    return url


# ---------------------------------------------------------------- admin (settings web UI)
# A password-protected page on the office network (port 8090 by default) for
# editing the kiosk's settings. Saving writes config.json; the kiosk screen
# notices the change and reloads within ~30 seconds.
ADMIN_DIR = os.path.join(BASE, "admin")
PASSWORD_PATH = os.path.join(BASE, "admin_password.json")
EDITABLE_KEYS = ["title", "business_hours", "calendars", "calendar_days_ahead",
                 "grafana_panels", "weather", "birthdays", "birthdays_days_ahead", "webboards", "sports", "screens"]
COMPONENTS = {"calendar", "grafana", "weather", "birthdays"}
SESSION_SECONDS = 12 * 3600
LOGIN_MAX_FAILURES = 5          # wrong passwords allowed ...
LOGIN_FAILURE_WINDOW = 15 * 60  # ... within this many seconds ...
LOGIN_BAN_SECONDS = 3 * 60      # ... before that address is locked out for this long
_sessions = {}            # token -> expiry
_login_failures = {}      # ip -> [timestamps of attempts not yet proven right]
_login_bans = {}          # ip -> banned until
_admin_lock = threading.Lock()

# ---- HTTPS for the settings page (self-signed certificate made on first start)
TLS_CERT = os.path.join(BASE, "admin_tls_cert.pem")
TLS_KEY = os.path.join(BASE, "admin_tls_key.pem")


def ensure_tls_cert():
    """Create a self-signed certificate for the settings page if there isn't one yet."""
    if os.path.exists(TLS_CERT) and os.path.exists(TLS_KEY):
        return
    import socket
    names = {"localhost", socket.gethostname()}
    try:
        ips = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout.split()
    except Exception:
        ips = []
    san = ",".join([f"DNS:{n}" for n in sorted(names) if n] + [f"IP:{ip}" for ip in ["127.0.0.1", *ips]])
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-nodes", "-days", "3650", "-subj", "/CN=office-kiosk settings",
                    "-addext", f"subjectAltName={san}",
                    "-keyout", TLS_KEY, "-out", TLS_CERT],
                   check=True, capture_output=True, umask=0o077)
    os.chmod(TLS_KEY, 0o600)
    log(f"created self-signed certificate for the settings page ({san})")


class TLSAdminServer(ThreadingHTTPServer):
    """Settings-page server over HTTPS. The TLS handshake runs in each connection's own
    thread so a slow client can't stall the others; plain-HTTP visitors are redirected."""
    daemon_threads = True

    def __init__(self, addr, handler, ctx):
        self.ctx = ctx
        super().__init__(addr, handler)

    def finish_request(self, request, client_address):
        import ssl
        request.settimeout(30)
        try:
            import socket
            first = request.recv(1, socket.MSG_PEEK)
        except OSError:
            return
        if not first:
            return
        if first != b"\x16":  # not a TLS handshake: someone typed http://
            return self._redirect_to_https(request)
        try:
            tls = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return  # e.g. browser rejected the self-signed certificate on this attempt
        try:
            super().finish_request(tls, client_address)
        finally:
            tls.close()

    def _redirect_to_https(self, request):
        import re
        host = ""
        try:
            f = request.makefile("rb")
            for _ in range(100):
                line = f.readline(8192)
                if line in (b"\r\n", b"\n", b""):
                    break
                k, _, v = line.decode("latin-1").partition(":")
                if k.strip().lower() == "host":
                    host = v.strip()
            host = host.rsplit(":", 1)[0] if not host.endswith("]") else host
            if not re.fullmatch(r"[A-Za-z0-9.\-]{1,253}|\[[0-9A-Fa-f:.]+\]", host):
                host = "localhost"
            loc = f"https://{host}:{self.server_address[1]}/"
            request.sendall((f"HTTP/1.1 301 Moved Permanently\r\nLocation: {loc}\r\n"
                             "Content-Length: 0\r\nConnection: close\r\n\r\n").encode())
        except OSError:
            pass


def set_password(pw):
    import hashlib
    import secrets
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 300_000).hex()
    fd = os.open(PASSWORD_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"salt": salt, "hash": digest, "iterations": 300_000}, f)
    with _admin_lock:
        _sessions.clear()  # log everyone out when the password changes


def check_password(pw):
    import hashlib
    import hmac
    try:
        with open(PASSWORD_PATH) as f:
            rec = json.load(f)
    except FileNotFoundError:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(rec["salt"]), rec["iterations"]).hex()
    return hmac.compare_digest(digest, rec["hash"])


# ---- webboards: rich-text pages written on the settings page
MEDIA_DIR = os.path.join(BASE, "media")
MEDIA_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
MEDIA_NAME_RE = __import__("re").compile(r"^[a-f0-9]{24}\.(png|jpg|gif|webp)$")
BOARD_ID_RE = __import__("re").compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
ALLOWED_TAGS = {"p", "br", "b", "strong", "i", "em", "u", "s", "strike", "sub", "sup", "h1", "h2", "h3",
                "ul", "ol", "li", "blockquote", "a", "img", "span", "div", "hr", "font",
                "table", "thead", "tbody", "tr", "td", "th"}
VOID_TAGS = {"br", "img", "hr"}
DROP_CONTENT_TAGS = {"script", "style", "iframe", "object", "embed", "noscript", "template", "svg", "math",
                     "head", "title", "meta", "link", "form", "button", "input", "select", "textarea"}
STYLE_PROPS = {"color", "background-color", "text-align", "font-weight", "font-style",
               "text-decoration", "text-decoration-line", "font-size", "width", "max-width", "height"}


def sanitize_html(src):
    """Keep only simple formatting from editor HTML: no scripts, event handlers or remote content
    other than plain links and images."""
    import html as _html
    from html.parser import HTMLParser
    import re

    out, skip = [], [0]

    def clean_style(v):
        keep = []
        for decl in v.split(";"):
            prop, _, val = decl.partition(":")
            prop, val = prop.strip().lower(), val.strip()
            if prop in STYLE_PROPS and val and re.fullmatch(r"[#\w\s.,%()\-]+", val) and "url" not in val.lower() \
                    and "expression" not in val.lower():
                keep.append(f"{prop}: {val}")
        return "; ".join(keep)

    def clean_url(v, img=False):
        v = (v or "").strip()
        if img:
            return v if (v.startswith("/media/") and MEDIA_NAME_RE.match(v[7:])) or re.match(r"^https://", v) else None
        return v if re.match(r"^(https?://|mailto:)", v, re.I) else None

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag in DROP_CONTENT_TAGS:
                if tag not in VOID_TAGS:
                    skip[0] += 1
                return
            if skip[0] or tag not in ALLOWED_TAGS:
                return
            kept = []
            for k, v in attrs:
                k = k.lower()
                if v is None:
                    continue
                if k == "style":
                    v = clean_style(v)
                elif k == "href" and tag == "a":
                    v = clean_url(v)
                elif k == "src" and tag == "img":
                    v = clean_url(v, img=True)
                elif k in ("alt", "title"):
                    pass
                elif k in ("colspan", "rowspan", "width", "height") and v.isdigit():
                    pass
                elif k == "align" and v.lower() in ("left", "center", "right", "justify"):
                    pass
                elif k in ("color", "size") and tag == "font" and re.fullmatch(r"[#\w]{1,20}", v):
                    pass
                else:
                    continue
                if v:
                    kept.append(f' {k}="{_html.escape(v, quote=True)}"')
            if tag == "img" and not any(a.startswith(" src=") for a in kept):
                return
            if tag == "a":
                kept.append(' rel="noopener noreferrer"')
            out.append(f"<{tag}{''.join(kept)}>")

        def handle_startendtag(self, tag, attrs):
            self.handle_starttag(tag, attrs)
            if tag in DROP_CONTENT_TAGS and tag not in VOID_TAGS:
                skip[0] -= 1

        def handle_endtag(self, tag):
            if tag in DROP_CONTENT_TAGS:
                skip[0] = max(0, skip[0] - 1)
                return
            if not skip[0] and tag in ALLOWED_TAGS and tag not in VOID_TAGS:
                out.append(f"</{tag}>")

        def handle_data(self, data):
            if not skip[0]:
                out.append(_html.escape(data, quote=False))

        def handle_entityref(self, name):
            self.handle_data(_html.unescape(f"&{name};"))

        def handle_charref(self, name):
            self.handle_data(_html.unescape(f"&#{name};"))

    p = P(convert_charrefs=True)
    p.feed(src or "")
    p.close()
    return "".join(out)


def _is_url(v):
    return isinstance(v, str) and v.startswith(("http://", "https://")) and len(v) < 2000


def validate_settings(s):
    """Return a list of problems with the submitted settings (empty = OK)."""
    errs = []
    if not isinstance(s.get("title"), str) or not s["title"].strip():
        errs.append("Title is required.")
    bh = s.get("business_hours") or {}
    if not isinstance(bh.get("days"), list) or not all(d in DAYS for d in bh["days"]):
        errs.append("Business days are invalid.")
    for k in ("start", "end"):
        try:
            dt.time.fromisoformat(bh.get(k, ""))
        except (TypeError, ValueError):
            errs.append(f"Business hours {k} time must look like 07:30.")
    if not isinstance(bh.get("sleep_after_hours", True), bool):
        errs.append("Business hours: the screen-off setting must be true or false.")
    for i, c in enumerate(s.get("calendars") or [], 1):
        if not _is_url(c.get("ics_url")):
            errs.append(f"Calendar {i}: the ICS link must start with http:// or https://.")
    if not isinstance(s.get("calendar_days_ahead"), int) or not 1 <= s["calendar_days_ahead"] <= 60:
        errs.append("Calendar days ahead must be a number from 1 to 60.")
    for i, p in enumerate(s.get("grafana_panels") or [], 1):
        if not _is_url(p.get("url")):
            errs.append(f"Grafana dashboard {i}: the link must start with http:// or https://.")
    for i, b in enumerate(s.get("birthdays") or [], 1):
        if not isinstance(b, dict) or not str(b.get("name", "")).strip():
            errs.append(f"Birthday {i}: name is required.")
            continue
        try:
            dt.date.fromisoformat("2024-" + str(b.get("date", "")))  # 2024: allows Feb 29
        except ValueError:
            errs.append(f"Birthday for {b['name']}: pick a valid month and day.")
    if s.get("birthdays_days_ahead") is None:  # not set yet → use the default
        s["birthdays_days_ahead"] = 30
    bda = s["birthdays_days_ahead"]
    if not isinstance(bda, int) or not 1 <= bda <= 366:
        errs.append("Birthdays 'days ahead' must be a number from 1 to 366.")
    board_ids = set()
    boards = s.get("webboards") or []
    if not isinstance(boards, list):
        errs.append("Webboards are invalid.")
        boards = []
    for i, b in enumerate(boards, 1):
        if not isinstance(b, dict) or not str(b.get("name", "")).strip():
            errs.append(f"Webboard {i}: name is required.")
            continue
        if not BOARD_ID_RE.match(str(b.get("id", ""))) or b["id"] in board_ids:
            errs.append(f"Webboard {b['name']}: invalid id.")
            continue
        if not isinstance(b.get("html", ""), str) or len(b.get("html", "")) > 500_000:
            errs.append(f"Webboard {b['name']}: the content is too large.")
            continue
        board_ids.add(b["id"])
        b["html"] = sanitize_html(b.get("html", ""))  # cleaned before it is saved
    sp = s.get("sports")
    if sp is None:
        sp = s["sports"] = {"teams": []}
    picked = set()
    if not isinstance(sp, dict) or not isinstance(sp.get("teams"), list) or len(sp["teams"]) > 40:
        errs.append("Sports teams are invalid.")
    else:
        for t in sp["teams"]:
            if (not isinstance(t, dict) or t.get("league") not in SPORTS or not SPORTS_TEAM_ID_RE.match(str(t.get("id", "")))
                    or not isinstance(t.get("name", ""), str) or len(t.get("name", "")) > 80
                    or not isinstance(t.get("abbr", ""), str) or len(t.get("abbr", "")) > 8):
                errs.append("Sports teams are invalid.")
                break
            picked.add(f"{t['league']}:{t['id']}")
        sp["teams"] = [{k: str(t[k]) for k in ("league", "id", "name", "abbr") if k in t}
                       for t in sp["teams"] if isinstance(t, dict)]
    w = s.get("weather")
    if w is not None and (not isinstance(w, dict) or not str(w.get("city", "")).strip()):
        errs.append("Weather needs a city (or turn weather off).")
    screens = s.get("screens")
    if not isinstance(screens, list) or not screens:
        errs.append("Add at least one screen.")
    for i, sc in enumerate(screens or [], 1):
        secs = sc.get("seconds")
        if not isinstance(secs, int) or not 10 <= secs <= 3600:
            errs.append(f"Screen {i}: seconds must be from 10 to 3600.")
        if sc.get("board") is not None:
            if sc["board"] not in board_ids:
                errs.append(f"Screen {i}: pick which webboard to show.")
        elif sc.get("slideshow") is not None:
            ss = sc["slideshow"]
            lib = {im["file"] for im in load_config().get("images", [])}
            if not isinstance(ss, dict) or not isinstance(ss.get("per"), int) or not 3 <= ss["per"] <= 600:
                errs.append(f"Screen {i}: seconds per image must be from 3 to 600.")
            elif ss.get("files") != "all" and (not isinstance(ss.get("files"), list) or not ss["files"]):
                errs.append(f"Screen {i}: pick at least one image (or choose 'All uploaded images').")
            elif isinstance(ss.get("files"), list) and not set(ss["files"]) <= lib:
                errs.append(f"Screen {i}: some picked images were deleted; re-check its images.")
        elif sc.get("url") is not None:
            if not _is_url(sc["url"]):
                errs.append(f"Screen {i}: the web page link must start with http:// or https://.")
        elif sc.get("sports") is not None:
            ss = sc["sports"]
            keys = ss.get("teams") if isinstance(ss, dict) else None
            if not isinstance(keys, list) or not keys:
                errs.append(f"Screen {i}: pick at least one team to show.")
            elif len(keys) > 8 or len(set(keys)) != len(keys):
                errs.append(f"Screen {i}: show at most 8 teams.")
            elif not set(keys) <= picked:
                errs.append(f"Screen {i}: some of its teams aren't picked on the Sports tab anymore.")
            elif ss.get("layout", "grid") not in ("grid", "cards"):
                errs.append(f"Screen {i}: pick a layout.")
        else:
            show = sc.get("show")
            if not isinstance(show, list) or not show or not set(show) <= COMPONENTS:
                errs.append(f"Screen {i}: pick at least one thing to show.")
            elif "weather" in show and not w:
                errs.append(f"Screen {i} shows weather, but weather is turned off.")
            elif "grafana" in show and not s.get("grafana_panels"):
                errs.append(f"Screen {i} shows Grafana, but no Grafana dashboards are set up.")
    return errs


def serve_media(handler, path):
    """Serve an uploaded webboard image from media/. Returns True if handled."""
    if not path.startswith("/media/"):
        return False
    name = path[len("/media/"):]
    fpath = os.path.join(MEDIA_DIR, name)
    if not MEDIA_NAME_RE.match(name) or not os.path.isfile(fpath):
        handler.send_error(404)
        return True
    ctype = {v: k for k, v in MEDIA_TYPES.items()}["." + name.rsplit(".", 1)[1]]
    with open(fpath, "rb") as f:
        body = f.read()
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Cache-Control", "max-age=86400")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
    return True


def save_media(ctype, data):
    import secrets
    ext = MEDIA_TYPES.get(ctype)
    sig = {".png": b"\x89PNG", ".jpg": b"\xff\xd8\xff", ".gif": b"GIF8", ".webp": b"RIFF"}
    if not ext or not data.startswith(sig[ext]):
        raise ValueError("Only PNG, JPEG, GIF or WebP images can be uploaded.")
    os.makedirs(MEDIA_DIR, exist_ok=True)
    name = secrets.token_hex(12) + ext
    with open(os.path.join(MEDIA_DIR, name), "wb") as f:
        f.write(data)
    return "/media/" + name


_cfg_write_lock = threading.Lock()


def write_config(cfg):
    # keep one backup of the previous settings, then replace atomically
    shutil.copy2(CONFIG_PATH, CONFIG_PATH + ".bak")
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
    os.replace(tmp, CONFIG_PATH)


def save_settings(s):
    with _cfg_write_lock:
        cfg = load_config()
        for k in EDITABLE_KEYS:
            if k == "weather" and s.get("weather") is None:
                cfg.pop("weather", None)
            elif k in s:
                cfg[k] = s[k]
        write_config(cfg)


# ---- image library (Images tab): config["images"] = [{file, name, uploaded}]
LIBRARY_TYPES = {"image/jpeg", "image/png"}


def library_list(cfg=None):
    cfg = cfg or load_config()
    return [dict(im, url="/media/" + im["file"]) for im in cfg.get("images", [])]


def library_add(ctype, data, filename):
    import re
    if ctype not in LIBRARY_TYPES or not re.search(r"\.(jpe?g|png)$", filename, re.I):
        raise ValueError("Only JPG, JPEG or PNG files can be uploaded.")
    try:
        url = save_media(ctype, data)  # also checks the file really is a JPEG/PNG
    except ValueError:
        raise ValueError(f"{filename} isn't a valid JPG or PNG image.")
    name = re.sub(r"[\x00-\x1f]", "", filename)[:120] or "image"
    with _cfg_write_lock:
        cfg = load_config()
        cfg.setdefault("images", []).append(
            {"file": url[len("/media/"):], "name": name, "uploaded": dt.datetime.now().isoformat(timespec="seconds")})
        write_config(cfg)
        return library_list(cfg)


def library_delete(file):
    with _cfg_write_lock:
        cfg = load_config()
        if not any(im["file"] == file for im in cfg.get("images", [])):
            raise ValueError("That image is not in the library.")
        cfg["images"] = [im for im in cfg["images"] if im["file"] != file]
        for sc in cfg.get("screens", []):  # drop it from slideshows that picked it
            if isinstance((sc.get("slideshow") or {}).get("files"), list):
                sc["slideshow"]["files"] = [f for f in sc["slideshow"]["files"] if f != file]
        write_config(cfg)
    # remove the file unless a webboard also uses it
    if not any(("/media/" + file) in b.get("html", "") for b in cfg.get("webboards", [])):
        try:
            os.remove(os.path.join(MEDIA_DIR, file))
        except FileNotFoundError:
            pass
    return library_list(cfg)


# ---- status page: machine health and installed vs newest release
STATE_DIR = os.path.expanduser("~/.local/share/office-kiosk")  # update.sh writes update-status.json here
DEFAULT_REPO = "seankann/linux-office-kiosk"
RELEASE_TTL = 30 * 60   # ask GitHub at most this often (unauthenticated limit is 60/hour)
_release_cache = {"at": 0.0, "repo": None, "data": None}
_release_lock = threading.Lock()
_awake_keeper = None    # set in main()


def update_repo(cfg):
    """The GitHub repo updates come from, picked the same way as update.sh."""
    repo = str((cfg.get("update") or {}).get("repo") or "")
    if not repo:
        try:
            with open(os.path.join(BASE, "UPDATE_REPO")) as f:
                repo = f.read().strip()
        except OSError:
            pass
    repo = repo or DEFAULT_REPO
    return repo if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo) else None


def _semver(v):
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(v or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def latest_release(cfg, force=False):
    """Newest GitHub release, cached. force=True re-asks GitHub (but not more than every 15 s)."""
    repo = update_repo(cfg)
    if not repo:
        return {"repo": None, "error": "No valid GitHub repo is set (config.json \"update\": {\"repo\": ...})."}
    with _release_lock:
        c = _release_cache
        age = time.time() - c["at"]
        if c["data"] and c["repo"] == repo and (age < 15 or (not force and age < RELEASE_TTL)):
            return c["data"]
        prev = c["data"] if c["repo"] == repo and c["data"] else {}
        data = {"repo": repo, "checked": time.time(), "error": None}
        api = os.environ.get("KIOSK_UPDATE_API", "https://api.github.com")  # same override as update.sh
        try:
            req = urllib.request.Request(f"{api}/repos/{repo}/releases/latest",
                                         headers={"Accept": "application/vnd.github+json",
                                                  "User-Agent": "office-kiosk-status"})
            with urllib.request.urlopen(req, timeout=10) as r:
                rel = json.load(r)
            tag = str(rel.get("tag_name") or "")
            assets = {a.get("name") for a in rel.get("assets", [])}
            data.update(tag=tag, version=tag[1:] if tag.startswith("v") else tag,
                        published=rel.get("published_at"), url=rel.get("html_url"),
                        installable={"office-kiosk-installer.sh", "office-kiosk-installer.sh.sha256"} <= assets)
        except urllib.error.HTTPError as exc:
            data["error"] = {404: "No releases have been published yet.",
                             403: "GitHub's rate limit was reached; try again later.",
                             429: "GitHub's rate limit was reached; try again later."}.get(
                exc.code, f"GitHub answered {exc.code}.")
        except Exception as exc:
            log("release check error:", exc)
            data["error"] = "Couldn't reach GitHub."
        if data["error"] and prev.get("version"):  # keep the last good answer, flagged as stale
            data = dict(prev, error=data["error"], checked=data["checked"])
        c.update(at=time.time(), repo=repo, data=data)
        return data


def _read_file(path, default=""):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def _update_timer():
    """Next and last run of the nightly update timer, as unix times (None if unknown)."""
    try:
        out = subprocess.run(["systemctl", "--user", "show", "office-kiosk-update.timer", "--timestamp=unix",
                              "-p", "NextElapseUSecRealtime,LastTriggerUSec,ActiveState"],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return {"active": None, "next": None, "last": None}
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    ts = lambda v: int(v[1:]) if re.fullmatch(r"@\d+", v or "") else None  # noqa: E731
    return {"active": props.get("ActiveState") == "active",
            "next": ts(props.get("NextElapseUSecRealtime")), "last": ts(props.get("LastTriggerUSec"))}


def _browser_running():
    profile = os.path.join(STATE_DIR, "firefox-profile")
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            cmd = _read_file(f"/proc/{pid}/cmdline").replace("\0", " ")
            if "firefox" in cmd and profile in cmd:
                return True
    return False


def system_status(force_release=False):
    cfg = load_config()
    # ---- versions
    rel = latest_release(cfg, force=force_release)
    cur, new = _semver(APP_VERSION), _semver(rel.get("version"))
    if not new:
        state = "unknown"
    elif not cur:
        state = "local"       # dev checkout or git-<id> install: not comparable
    elif cur < new:
        state = "behind"
    elif cur > new:
        state = "ahead"
    else:
        state = "current"
    try:
        last_update = json.loads(_read_file(os.path.join(STATE_DIR, "update-status.json"), "null"))
    except ValueError:
        last_update = None
    # ---- machine
    mem = {}
    for line in _read_file("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable"):
            mem[k] = int(v.split()[0]) * 1024
    disk = shutil.disk_usage(BASE)
    os_name = next((ln.split("=", 1)[1].strip().strip('"') for ln in _read_file("/etc/os-release").splitlines()
                    if ln.startswith("PRETTY_NAME=")), platform.system())
    try:
        ips = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout.split()
    except Exception:
        ips = []
    try:
        uptime = float(_read_file("/proc/uptime", "0").split()[0])
    except (ValueError, IndexError):
        uptime = None
    # ---- dashboard feeds
    cal = _cal_cache["data"] or {}
    awake = _awake_keeper is not None and _awake_keeper.proc is not None and _awake_keeper.proc.poll() is None
    return {
        "version": {"installed": APP_VERSION, "latest": rel, "state": state,
                    "auto": bool((cfg.get("update") or {}).get("auto", True)),
                    "last_update": last_update, "timer": _update_timer(),
                    "dev_checkout": os.path.isdir(os.path.join(BASE, ".git"))},
        "system": {"hostname": platform.node(), "os": os_name, "kernel": platform.release(),
                   "python": platform.python_version(), "ips": ips[:4], "uptime": uptime,
                   "service_uptime": time.time() - STARTED_AT,
                   "load": list(os.getloadavg()), "cpus": os.cpu_count(),
                   "mem_total": mem.get("MemTotal"), "mem_available": mem.get("MemAvailable"),
                   "disk_total": disk.total, "disk_free": disk.free},
        "kiosk": {"business_hours": in_business_hours(cfg), "kept_awake": awake,
                  "inhibit_enabled": _awake_keeper is not None, "browser": _browser_running(),
                  "screens": len(cfg.get("screens", [])),
                  "calendars": len(cfg.get("calendars", [])),
                  "calendar_updated": _cal_cache["at"] or None, "calendar_errors": cal.get("errors", []),
                  "weather_enabled": bool(cfg.get("weather")),
                  "weather_updated": _wx_cache["at"] or None, "weather_error": _wx_cache.get("error"),
                  "sports_teams": len((cfg.get("sports") or {}).get("teams", [])),
                  "sports_updated": _sports_status["at"] or None, "sports_error": _sports_status["error"]},
        "now": time.time(),
    }


class AdminHandler(SimpleHTTPRequestHandler):
    timeout = 60           # drop idle/slow connections
    secure_cookie = False  # set when served over HTTPS

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200, cookie=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _token(self):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "kiosk_admin":
                return v
        return None

    def _authed(self):
        tok = self._token()
        with _admin_lock:
            exp = _sessions.get(tok)
            if exp and exp > time.time():
                return True
            _sessions.pop(tok, None)
        return False

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= 1_000_000:  # negative would mean "read until the client hangs up"
            raise ValueError("request too large")
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(os.path.join(ADMIN_DIR, "index.html"), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/session":
            return self._json({"authed": self._authed(), "password_set": os.path.exists(PASSWORD_PATH),
                               "version": APP_VERSION})
        if path.startswith("/media/"):
            return serve_media(self, path)
        if path == "/api/images":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            return self._json({"images": library_list()})
        if path == "/api/system":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            force = "refresh=1" in (self.path.split("?", 1)[1:] or [""])[0].split("&")
            return self._json(system_status(force_release=force))
        if path == "/api/sports/teams":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            league = urllib.parse.parse_qs(self.path.partition("?")[2]).get("league", [""])[0]
            if league not in SPORTS:
                return self._json({"error": "Unknown league."}, 400)
            try:
                return self._json({"teams": sports_teams(league)})
            except Exception as exc:
                return self._json({"error": f"Couldn't get the team list from ESPN: {exc}"}, 502)
        if path == "/api/settings":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            cfg = load_config()
            defaults = {"birthdays": [], "birthdays_days_ahead": 30, "calendar_days_ahead": 7, "webboards": [],
                        "sports": {"teams": []}}
            return self._json({k: cfg.get(k, defaults.get(k)) for k in EDITABLE_KEYS})
        self.send_error(404)

    def _mutating_ok(self):
        # browsers can't send this header cross-site without CORS approval (which we never give)
        return self.headers.get("X-Kiosk-Admin") == "1"

    def do_POST(self):
        path = self.path.split("?")[0]
        if not self._mutating_ok():
            return self._json({"error": "Bad request."}, 400)
        ip = self.client_address[0]
        if path == "/api/login":
            try:  # read the body first so every reply (even a lockout) reaches the browser cleanly
                pw = str(self._body().get("password", ""))
            except Exception:
                return self._json({"error": "Bad request."}, 400)
            now = time.time()
            banned_msg = "Too many wrong passwords. Try again in 3 minutes."
            with _admin_lock:
                if _login_bans.get(ip, 0) > now:
                    left = int(_login_bans[ip] - now) + 1
                    return self._json({"error": f"Too many wrong passwords. Try again in {left // 60}m {left % 60}s."}, 429)
                _login_bans.pop(ip, None)
                recent = [t for t in _login_failures.get(ip, []) if now - t < LOGIN_FAILURE_WINDOW]
                if len(recent) >= LOGIN_MAX_FAILURES:  # tries already used up (or still being checked)
                    _login_failures[ip] = recent
                    return self._json({"error": banned_msg}, 429)
                # count this attempt as a failure up front, so parallel guesses can't slip past the limit
                recent.append(now)
                _login_failures[ip] = recent
            if not os.path.exists(PASSWORD_PATH):
                return self._json({"error": "No password has been set yet. Run set-password.sh on the kiosk."}, 403)
            if not check_password(pw):
                time.sleep(1)
                with _admin_lock:
                    if len(_login_failures.get(ip, [])) >= LOGIN_MAX_FAILURES:
                        _login_bans[ip] = time.time() + LOGIN_BAN_SECONDS
                        _login_failures.pop(ip, None)
                        log(f"admin: {ip} locked out for {LOGIN_BAN_SECONDS}s after {LOGIN_MAX_FAILURES} wrong passwords")
                        return self._json({"error": "Wrong password. " + banned_msg}, 429)
                    left = LOGIN_MAX_FAILURES - len(_login_failures.get(ip, []))
                return self._json({"error": f"Wrong password. {left} {'try' if left == 1 else 'tries'} left."}, 401)
            import secrets
            tok = secrets.token_urlsafe(32)
            with _admin_lock:
                _sessions[tok] = now + SESSION_SECONDS
                _login_failures.pop(ip, None)
            log(f"admin: login from {ip}")
            secure = "; Secure" if self.secure_cookie else ""
            return self._json({"ok": True}, cookie=f"kiosk_admin={tok}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}{secure}")
        if path == "/api/media":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 15_000_000:
                return self._json({"error": "Images must be under 15 MB."}, 413)
            data = self.rfile.read(length)
            try:
                url = save_media(self.headers.get("X-Image-Type", ""), data)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 415)
            log(f"admin: image uploaded from {ip}: {url}")
            return self._json({"url": url})
        if path == "/api/images":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 15_000_000:
                return self._json({"error": "Images must be under 15 MB."}, 413)
            data = self.rfile.read(length)
            fname = urllib.parse.unquote(self.headers.get("X-File-Name", ""))
            try:
                images = library_add(self.headers.get("X-Image-Type", ""), data, fname)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 415)
            log(f"admin: library image '{fname}' uploaded from {ip}")
            return self._json({"images": images})
        if path == "/api/images/delete":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            try:
                images = library_delete(str(self._body().get("file", "")))
            except ValueError as exc:
                return self._json({"error": str(exc)}, 404)
            return self._json({"images": images})
        if path == "/api/logout":
            with _admin_lock:
                _sessions.pop(self._token(), None)
            return self._json({"ok": True}, cookie="kiosk_admin=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
        if path == "/api/settings":
            if not self._authed():
                return self._json({"error": "Please log in."}, 401)
            try:
                s = self._body()
            except Exception:
                return self._json({"error": "Bad request."}, 400)
            errs = validate_settings(s)
            if errs:
                return self._json({"error": "Not saved.", "problems": errs}, 422)
            try:
                save_settings(s)
            except Exception as exc:
                log("admin: save failed:", exc)
                return self._json({"error": f"Could not save: {exc}"}, 500)
            log(f"admin: settings saved from {ip}")
            return self._json({"ok": True})
        self.send_error(404)


# ---------------------------------------------------------------- http
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=STATIC, **kw)

    def log_message(self, fmt, *args):
        pass  # quiet; errors still logged via log()

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            cfg = load_config()
            path = self.path.split("?")[0]
            if path == "/api/config":
                return self._json({
                    "title": cfg.get("title", "Dashboard"),
                    "timezone": cfg.get("timezone", "UTC"),
                    "grafana_panels": [dict(p, url=panel_url(cfg, p.get("url", "")))
                                       for p in cfg.get("grafana_panels", [])],
                    "screens": [dict(s, url=panel_url(cfg, s["url"])) if s.get("url") else s
                                for s in cfg.get("screens", [])],
                    "weather_enabled": bool(cfg.get("weather")),
                    "birthdays": cfg.get("birthdays", []),
                    "birthdays_days_ahead": cfg.get("birthdays_days_ahead", 30),
                    "webboards": cfg.get("webboards", []),
                    "images": [{"file": im["file"], "url": "/media/" + im["file"]} for im in cfg.get("images", [])],
                    "grafana_reload_minutes": cfg.get("grafana_reload_minutes", 30),
                    "calendar_refresh_minutes": cfg.get("calendar_refresh_minutes", 5),
                    "calendar_days_ahead": cfg.get("calendar_days_ahead", 7),
                    "full_page_reload_hours": cfg.get("full_page_reload_hours", 6),
                    "config_mtime": os.path.getmtime(CONFIG_PATH),
                    "version": APP_VERSION,
                })
            if path == "/api/calendar":
                return self._json(get_calendar(cfg))
            if path == "/api/weather":
                return self._json(get_weather(cfg))
            if path == "/api/sports":
                return self._json(get_sports(cfg))
            if path.startswith("/media/"):
                serve_media(self, path)
                return
            if path == "/api/status":
                return self._json({"business_hours": in_business_hours(cfg),
                                   "keep_awake": keep_screen_on(cfg),
                                   "config_mtime": os.path.getmtime(CONFIG_PATH),
                                   "version": APP_VERSION})
        except Exception as exc:
            log("request error:", exc)
            return self._json({"error": str(exc)}, 500)
        return super().do_GET()


def generate_password():
    """A random password that's easy to read and type: 4 groups of 4, no look-alike characters
    (about 79 bits)."""
    import secrets
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4))


def main():
    if "--generate-password" in sys.argv:  # used by install.sh; prints only the new password
        pw = generate_password()
        set_password(pw)
        print(pw)
        return
    if "--set-password" in sys.argv:
        import getpass
        pw = getpass.getpass("New kiosk settings password: ")
        if len(pw) < 6:
            sys.exit("Password must be at least 6 characters.")
        if pw != getpass.getpass("Type it again: "):
            sys.exit("Passwords didn't match; nothing changed.")
        set_password(pw)
        print("Password set. (If the kiosk server is running, restart it to log out existing sessions:"
              " systemctl --user restart office-kiosk)")
        return
    cfg = load_config()
    admin = cfg.get("admin", {})
    if admin.get("enabled", True):
        ap = int(admin.get("port", 8090))
        addr = (admin.get("bind", "0.0.0.0"), ap)
        if admin.get("tls", True):
            import ssl
            ensure_tls_cert()
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(TLS_CERT, TLS_KEY)
            AdminHandler.secure_cookie = True
            admin_srv = TLSAdminServer(addr, AdminHandler, ctx)
        else:
            admin_srv = ThreadingHTTPServer(addr, AdminHandler)
        threading.Thread(target=admin_srv.serve_forever, daemon=True).start()
        log(f"settings page on {'https' if admin.get('tls', True) else 'http'}://<this-machine>:{ap}")
    if "--no-inhibit" not in sys.argv:
        global _awake_keeper
        _awake_keeper = AwakeKeeper()
        _awake_keeper.start()
    if proxy_upstream(cfg):
        pp = proxy_port(cfg)
        threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", pp), GrafanaProxy).serve_forever,
                         daemon=True).start()
        log(f"grafana proxy on http://127.0.0.1:{pp} -> {proxy_upstream(cfg)}")
    port = int(cfg.get("port", 8080))
    log(f"serving on http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
