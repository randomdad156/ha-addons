"""Courier tracking by AWB number.

eMAG's API only reports AWBs created through the API. Labels made in the eMAG portal
("4EMG..." numbers, eMAG Courier / EasyBox) are carried by Sameday, whose public tracking
answers by AWB number. Every few minutes this looks at the Atelier orders that have an
AWB number and are not finished yet (at most every 30 minutes per parcel), stores the
latest courier status and history on the order, moves the order to Shipped / Delivered,
and notifies about deliveries, failed delivery attempts, parcels waiting in a locker and
parcels on their way back.

Python stdlib only. Only the AWB number is sent to the courier.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SAMEDAY_URL = "https://api.sameday.ro/api/public/awb/%s/awb-history"
TRACK_PAGE = "https://sameday.ro/#awb=%s"

DELIVERED = 5
FAILED_ATTEMPT = 10
AT_PICKUP_POINT = 18
CHECK_EVERY_S = 30 * 60
GIVE_UP_S = 45 * 86400
MAX_MISSES = 3            # "AWB not found" this many times (hours apart) -> stop asking
MAX_PER_RUN = 25
MAX_HISTORY = 20
FINAL_STATUSES = ("Cancelled", "Returned")
RANK = {"Pending": 0, "In Progress": 1, "Shipped": 2, "Delivered": 3}


def log(msg):
    print("[tracking] " + msg, flush=True)


def clean_awb(v):
    return re.sub(r"[^0-9A-Za-z]", "", str(v or "")).upper()


def order_awb(o):
    """The AWB number to follow for an order: typed in the order editor, or the label made in Atelier."""
    t = o.get("tracking") or {}
    if t.get("number"):
        return clean_awb(t["number"])
    awb = (o.get("emag") or {}).get("awb") or {}
    return clean_awb(awb.get("number"))


def advance(current, new):
    if current in RANK and new in RANK and RANK[new] <= RANK[current]:
        return current
    if current in FINAL_STATUSES:
        return current
    return new


class TrackError(Exception):
    pass


def parse(data):
    """Sameday awb-history answer -> summary dict with the newest event first."""
    events = []
    for e in (data or {}).get("awbHistory") or []:
        try:
            sid = int(e.get("statusStateId"))
        except (TypeError, ValueError):
            sid = None
        events.append({
            "date": str(e.get("statusDate") or ""),
            "stateId": sid,
            "state": str(e.get("statusState") or "").strip(),
            "text": str(e.get("status") or "").strip(),
            "place": str(e.get("county") or "").strip(),
            "reason": str(e.get("reason") or "").strip(),
        })
    events.sort(key=lambda x: x["date"], reverse=True)
    last = events[0] if events else {}
    return {
        "courier": "Sameday",
        "stateId": last.get("stateId"),
        "state": last.get("state") or "",
        "text": last.get("text") or "",
        "date": last.get("date") or "",
        "isReturn": bool((data or {}).get("isReturn")),
        "locker": bool((data or {}).get("isLockerService")),
        "history": events[:MAX_HISTORY],
    }


class Tracker:
    def __init__(self, store, notifier, urlopen=None, clock=time.time):
        self.store = store
        self.notifier = notifier
        self._urlopen = urlopen or urllib.request.urlopen
        self.clock = clock
        self._wake = threading.Event()
        self._lock = threading.Lock()

    # ---------- courier ----------
    def fetch(self, awb):
        """Sameday history for an AWB, or None when the courier does not know the number."""
        url = SAMEDAY_URL % urllib.parse.quote(awb)
        req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "Atelier-HA-addon"})
        try:
            with self._urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise TrackError("courier tracking answered HTTP %d" % e.code)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise TrackError("courier tracking unreachable (%s)" % e)

    # ---------- which orders ----------
    def due(self, o, now):
        awb = order_awb(o)
        if not awb:
            return False
        t = o.get("tracking") or {}
        if clean_awb(t.get("number")) != awb or not t.get("checked"):
            return True       # new or changed number: check now, even for finished orders
        if t.get("final") or o.get("status") in FINAL_STATUSES:
            return False
        if now - float(t.get("first") or now) > GIVE_UP_S:
            return False
        return now - float(t.get("checked") or 0) >= CHECK_EVERY_S

    # ---------- one pass ----------
    def run_once(self):
        with self._lock:
            now = self.clock()
            d = self.store.read() or {}
            todo = [(o.get("id"), order_awb(o)) for o in d.get("orders") or [] if self.due(o, now)][:MAX_PER_RUN]
            for oid, awb in todo:
                try:
                    data = self.fetch(awb)
                except TrackError as e:
                    log("%s: %s" % (awb, e))
                    continue
                notes = []
                self.store.mutate(lambda dd, i=oid, a=awb, r=data: self._apply(dd, i, a, r, now, notes))
                for title, msg, tag in notes:
                    self.notifier.send(title, msg, tag)
            return len(todo)

    def _apply(self, d, oid, awb, data, now, notes):
        o = next((x for x in d.get("orders") or [] if x.get("id") == oid), None)
        if o is None or order_awb(o) != awb:
            return False     # deleted or edited meanwhile
        old = o.get("tracking") or {}
        same = clean_awb(old.get("number")) == awb
        t = {"number": awb, "first": old.get("first") if same and old.get("first") else now, "checked": now}
        if data is None:
            misses = (old.get("misses") or 0) + 1 if same else 1
            t.update({"error": "The courier (Sameday) does not know this AWB number.", "misses": misses,
                      "final": misses >= MAX_MISSES})
            o["tracking"] = t
            return True
        info = parse(data)
        t.update(info)
        t["final"] = info["stateId"] == DELIVERED
        o["tracking"] = t
        first_look = not (same and old.get("checked") and not old.get("error"))
        # Atelier status follows the parcel
        if info["stateId"] == DELIVERED and not info["isReturn"]:
            o["status"] = advance(o.get("status"), "Delivered")
        elif info["history"] and not info["isReturn"] and info["stateId"] not in (None, 1):
            o["status"] = advance(o.get("status"), "Shipped")
        # notifications on changes only (not for the first look, and not for labels the eMAG sync follows)
        if first_look or (o.get("emag") or {}).get("awb") or old.get("date") == info["date"]:
            return True
        who = o.get("pointOfContact") or ""
        em = o.get("emag") or {}
        ref = ("eMAG #%s" % em["id"]) if em.get("id") else ""
        label = " - ".join(x for x in (who, ref) if x) or "order"
        tag = "track-" + awb
        if info["isReturn"] and not old.get("isReturn"):
            notes.append(("Parcel coming back", "%s (AWB %s): %s" % (label, awb, info["text"] or info["state"]), tag))
        elif info["stateId"] == DELIVERED and not info["isReturn"]:
            notes.append(("Parcel delivered", "%s (AWB %s) was delivered." % (label, awb), tag))
        elif info["stateId"] == FAILED_ATTEMPT:
            reason = info["history"][0].get("reason") if info["history"] else ""
            notes.append(("Delivery attempt failed", "%s (AWB %s)%s" % (label, awb, ": " + reason if reason else ""), tag))
        elif info["stateId"] == AT_PICKUP_POINT and old.get("stateId") != AT_PICKUP_POINT:
            notes.append(("Parcel waiting at the pickup point", "%s (AWB %s) is in the locker / pickup point, "
                          "waiting for the customer." % (label, awb), tag))
        return True

    # ---------- thread ----------
    def trigger(self):
        self._wake.set()

    def loop(self, every_s=300):
        time.sleep(10)
        while True:
            try:
                self.run_once()
            except Exception as e:  # never let the thread die
                log("unexpected error: %r" % e)
            self._wake.wait(every_s)
            self._wake.clear()


def start(store, notifier):
    tracker = Tracker(store, notifier)
    threading.Thread(target=tracker.loop, name="tracking", daemon=True).start()
    log("courier tracking started (Sameday / eMAG Courier AWBs)")
    return tracker
