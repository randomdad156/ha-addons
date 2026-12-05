"""Working hours for the Atelier add-on.

Set in the Atelier app (Settings > Working hours), stored in the Atelier data as
settings.workHours:

    {"enabled": true,
     "weekdays": {"from": "09:00", "to": "18:00"},          # Monday - Friday
     "weekend": {"open": false, "from": "10:00", "to": "14:00"},
     "holdNotifications": true,
     "followComputer": false}       # also closed while the computer with the print relay is off

Outside working hours Atelier still checks eMAG for new orders, imports them and moves
statuses, but it does nothing that makes noise or calls a courier: no label is made or
printed (unless you explicitly ask for it), new orders are not acknowledged on eMAG
(that waits for the next opening) and, with holdNotifications, notifications are kept and
sent as one summary when working hours start.
"""
import json
import os
import threading
import time
import urllib.request
from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except ImportError:         # very old Python: fall back to the container clock
    ZoneInfo = None

DEFAULT = {"enabled": False,
           "weekdays": {"from": "09:00", "to": "18:00"},
           "weekend": {"open": False, "from": "10:00", "to": "14:00"},
           "holdNotifications": True,
           "followComputer": False}
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MAX_HELD = 50


def log(msg):
    print("[hours] " + msg, flush=True)


# Home Assistant's time zone. The add-on container's own clock can be on UTC (seen 2026-12-05:
# Saturday 12:11 in Bucharest was 10:11 there, so 11:00 working hours looked closed), so the
# zone is asked from Home Assistant at start (find_zone) and every time check goes through local().
ZONE = None


# Daylight-saving rules (POSIX TZ) for the eMAG countries' zones, for when the time zone
# database cannot be used in the container: time.localtime follows them without any files.
POSIX_RULES = {
    "Europe/Bucharest": "EET-2EEST,M3.5.0/3,M10.5.0/4",
    "Europe/Sofia": "EET-2EEST,M3.5.0/3,M10.5.0/4",
    "Europe/Budapest": "CET-1CEST,M3.5.0,M10.5.0/3",
}
ZONE_DIRS = ("/usr/share/zoneinfo", "/usr/lib/zoneinfo", "/usr/share/lib/zoneinfo", "/etc/zoneinfo")


def use_zone(name, env=os.environ):
    """Make local() use this zone. Tries the zoneinfo database, the zone file itself, then the
    built-in rules (POSIX_RULES). Returns True when the zone is in use."""
    global ZONE
    if not name:
        return False
    name = str(name)
    problems = []
    if ZoneInfo is not None:
        try:
            ZONE = ZoneInfo(name)
            return True
        except Exception as e:
            problems.append("zoneinfo: %r" % e)
        for base in ZONE_DIRS:
            path = os.path.join(base, *name.split("/"))
            if os.path.isfile(path):
                try:
                    with open(path, "rb") as f:
                        ZONE = ZoneInfo.from_file(f, key=name)
                    return True
                except Exception as e:
                    problems.append("%s: %r" % (path, e))
    else:
        problems.append("no zoneinfo module")
    rule = POSIX_RULES.get(name)
    if rule and hasattr(time, "tzset"):
        env["TZ"] = rule
        time.tzset()
        ZONE = None
        log("time zone %s from built-in rules (%s)" % (name, "; ".join(problems)))
        return True
    log("time zone %s not usable: %s" % (name, "; ".join(problems) or "unknown"))
    return False


def find_zone(urlopen=urllib.request.urlopen, env=os.environ):
    """Use Home Assistant's time zone (its config, else TZ). Returns the zone name or None."""
    token = env.get("SUPERVISOR_TOKEN")
    if not token:
        log("no Supervisor token: cannot ask Home Assistant for its time zone")
    else:
        try:
            req = urllib.request.Request("http://supervisor/core/api/config",
                                         headers={"Authorization": "Bearer " + token})
            with urlopen(req, timeout=10) as r:
                tz = json.loads(r.read()).get("time_zone")
            if not tz:
                log("Home Assistant did not say its time zone")
            elif use_zone(tz, env):
                return tz
        except Exception as e:
            log("could not read Home Assistant's time zone: %r" % e)
    tz = env.get("TZ")
    if tz and use_zone(tz, env):
        return tz
    return None


def local(ts=None):
    """time.struct_time in Home Assistant's time zone (the container clock if it is unknown)."""
    ts = time.time() if ts is None else ts
    if ZONE is not None:
        return datetime.fromtimestamp(ts, ZONE).timetuple()
    return time.localtime(ts)


def config(data):
    """The working-hours settings from the Atelier data, with defaults filled in."""
    wh = (((data or {}).get("settings") or {}).get("workHours")) or {}
    out = {"enabled": bool(wh.get("enabled")),
           "weekdays": dict(DEFAULT["weekdays"], **(wh.get("weekdays") or {})),
           "weekend": dict(DEFAULT["weekend"], **(wh.get("weekend") or {})),
           "holdNotifications": wh.get("holdNotifications", True) is not False,
           "followComputer": bool(wh.get("followComputer"))}
    return out


def minutes(hhmm):
    try:
        h, m = str(hhmm).strip().split(":")
        h, m = int(h), int(m)
    except (ValueError, AttributeError):
        return None
    if not (0 <= h <= 24 and 0 <= m < 60) or h * 60 + m > 24 * 60:
        return None
    return h * 60 + m


def _window(cfg, weekday):
    """(from, to) in minutes for that weekday (0 = Monday), or None when closed all day."""
    if weekday >= 5:
        w = cfg["weekend"]
        if not w.get("open"):
            return None
    else:
        w = cfg["weekdays"]
    a, b = minutes(w.get("from")), minutes(w.get("to"))
    if a is None or b is None or a == b:
        return None
    return a, b


def is_open(cfg, now=None):
    """True when Atelier may make noise / book couriers. Always True when working hours are off.
    A window whose end is before its start runs past midnight (e.g. 20:00 - 02:00)."""
    if not cfg.get("enabled"):
        return True
    t = now if isinstance(now, time.struct_time) else local(now)
    m = t.tm_hour * 60 + t.tm_min
    today = _window(cfg, t.tm_wday)
    if today:
        a, b = today
        if (a < b and a <= m < b) or (a > b and m >= a):
            return True
    yesterday = _window(cfg, (t.tm_wday - 1) % 7)
    if yesterday:
        a, b = yesterday
        if a > b and m < b:
            return True
    return False


def describe(cfg):
    if not cfg.get("enabled"):
        return "while your computer is on" if cfg.get("followComputer") else "always"
    wd, we = cfg["weekdays"], cfg["weekend"]
    s = "Mon-Fri %s-%s" % (wd.get("from"), wd.get("to"))
    s += (", Sat-Sun %s-%s" % (we.get("from"), we.get("to"))) if we.get("open") else ", closed at weekends"
    if cfg.get("followComputer"):
        s += ", while your computer is on"
    return s


def closed_message(cfg, what, computer_off=False):
    why = "your computer is off" if computer_off else describe(cfg)
    return "%s outside working hours (%s)." % (what, why)


class Presence:
    """Whether the computer with the print relay is on, checked in the background (cached, so
    asking is free). check() returns True when the relay answers."""

    def __init__(self, check, every=30, on_change=None):
        self.check = check
        self.every = every
        self.on_change = on_change      # called with True/False when it changes
        self.state = None               # unknown until the first check
        self.since = None
        self._wake = threading.Event()

    def online(self):
        return bool(self.state)

    def poll(self):
        try:
            now = bool(self.check())
        except Exception:
            now = False
        if now != self.state:
            first = self.state is None
            self.state, self.since = now, time.time()
            log("computer %s" % ("on (print relay reachable)" if now else "off (print relay not reachable)"))
            # report every change, and a first look that finds it on (waiting labels can print)
            if self.on_change and (not first or now):
                try:
                    self.on_change(now)
                except Exception as e:
                    log("presence callback failed: %r" % e)
        return now

    def wake(self):
        self._wake.set()

    def loop(self):
        while True:
            self.poll()
            self._wake.wait(self.every)
            self._wake.clear()


class Gate:
    """Reads the working hours from the Atelier data each time it is asked."""

    def __init__(self, store, clock=time.time, presence=None):
        self.store = store
        self.clock = clock
        self.presence = presence        # Presence of the print-relay computer, or None

    def cfg(self):
        try:
            return config(self.store.read())
        except Exception:
            return config({})

    def computer_off(self, cfg=None):
        cfg = cfg or self.cfg()
        return bool(cfg.get("followComputer") and self.presence is not None and not self.presence.online())

    def open(self, cfg=None):
        cfg = cfg or self.cfg()
        return is_open(cfg, self.clock()) and not self.computer_off(cfg)

    def require(self, what, force=False):
        """Raise PermissionError outside working hours unless forced (an explicit choice in the app)."""
        if force:
            return
        cfg = self.cfg()
        if not self.open(cfg):
            raise PermissionError(closed_message(cfg, what, self.computer_off(cfg)) +
                                  " Press it again to do it anyway.")


class QuietNotifier:
    """Wraps a notifier: outside working hours (with holdNotifications) messages are kept on disk and
    sent as one summary once working hours start."""

    def __init__(self, notifier, gate, path):
        self.notifier = notifier
        self.gate = gate
        self.path = path
        self._lock = threading.Lock()
        self.held = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                held = json.load(f)
            return held if isinstance(held, list) else []
        except Exception:
            return []

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.held, f)
        os.replace(tmp, self.path)

    def holding(self):
        cfg = self.gate.cfg()
        return bool((cfg["enabled"] or cfg["followComputer"]) and cfg["holdNotifications"] and not self.gate.open(cfg))

    def send(self, title, message, tag=None):
        if not self.holding():
            return self.notifier.send(title, message, tag)
        with self._lock:
            # a newer message with the same tag replaces the older one (as on the phone)
            if tag:
                self.held = [h for h in self.held if h.get("tag") != tag]
            self.held.append({"title": title, "message": message, "tag": tag, "at": self.gate.clock()})
            self.held = self.held[-MAX_HELD:]
            self._save()
        log("held until working hours: %s" % title)
        return True

    def flush(self):
        """Send what was held, if working hours have started. Returns the number of messages sent."""
        with self._lock:
            if not self.held or self.holding():
                return 0
            held, self.held = self.held, []
            self._save()
        if len(held) == 1:
            h = held[0]
            self.notifier.send(h["title"], h["message"], h.get("tag"))
        else:
            lines = ["%s: %s" % (h["title"], h["message"].split("\n")[0]) for h in held]
            self.notifier.send("Atelier: %d updates while closed" % len(held), "\n".join(lines),
                               "atelier-held")
        return len(held)

    def loop(self, every=60):
        while True:
            time.sleep(every)
            try:
                self.flush()
            except Exception as e:
                log("flush failed: %s" % e)
