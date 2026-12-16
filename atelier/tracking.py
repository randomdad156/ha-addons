"""Courier tracking by AWB number.

eMAG's API only reports AWBs created through it, and the eMAG portal itself only shows
"AWB created / handed to the courier". The couriers know much more, and both carriers
behind eMAG labels answer publicly by number:

- Sameday ("4EMG..." eMAG Courier / EasyBox labels, RO and BG): JSON tracking API;
- Packeta (Pactic Packeta labels for Hungary, 10-digit numbers or "Z" + 10 digits): its
  tracking page carries the parcel data as embedded JSON.
- FAN Courier (13-digit numbers, e.g. FANbox lockers): its site has no open tracking API, so
  these parcels follow the AWB status eMAG reports (kept on the order by the eMAG sync as
  emag.awbHistory); nothing is sent to FAN Courier.

Every few minutes this looks at the Atelier orders that have an AWB number and are not
finished yet (at most every 30 minutes per parcel), stores the latest courier status and
history on the order, moves the order to Shipped / Delivered, and notifies about
deliveries, failed delivery attempts, parcels waiting in a locker and parcels coming back.

Python stdlib only. Only the AWB number is sent to the courier.
"""
import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SAMEDAY_URL = "https://api.sameday.ro/api/public/awb/%s/awb-history"
SAMEDAY_PAGE = "https://sameday.ro/#awb=%s"
PACKETA_PAGE = "https://tracking.packeta.com/en/Z%s"
FAN_PAGE = "https://www.fancourier.ro/awb-tracking/?tracking=%s"
GLS_PAGE = "https://gls-group.com/%s/en/parcel-tracking/?match=%s"
COURIER_NAME = {"sameday": "Sameday", "packeta": "Packeta", "fan": "FAN Courier", "gls": "GLS"}
VIA_EMAG = ("fan", "gls")  # no open tracking (GLS needs a registered API account): follow eMAG's AWB statuses

CHECK_EVERY_S = 30 * 60
GIVE_UP_S = 45 * 86400
MAX_MISSES = 3            # "AWB not found" this many times (30 min apart) -> stop asking
MAX_PER_RUN = 25
BURST_PAUSE_S = 30        # more never-checked AWBs waiting: next batch this soon (instead of 5 min)
REQUEST_GAP_S = 0.5       # between two courier requests
DONE_STATUSES = ("Delivered", "Returned", "Cancelled")   # finished in Atelier: an unknown AWB is just old
MAX_HISTORY = 20
FINAL_STATUSES = ("Cancelled", "Returned")
RANK = {"Pending": 0, "In Progress": 1, "Shipped": 2, "Delivered": 3}
UA = "Mozilla/5.0 (compatible; Atelier-HA-addon)"

# kinds: created, transit, out, pickup, failed, delivered, cancelled (+ isReturn flag)
SAMEDAY_KIND = {1: "created", 4: "out", 5: "delivered", 10: "failed", 18: "pickup"}


def log(msg):
    print("[tracking] " + msg, flush=True)


def clean_awb(v):
    return re.sub(r"[^0-9A-Za-z]", "", str(v or "")).upper()


def courier_for(awb):
    """FAN Courier AWBs are 13 digits; Packeta barcodes are 10 digits (shown as Z + 10 digits);
    everything else goes to Sameday."""
    if re.fullmatch(r"\d{13}", awb or ""):
        return "fan"
    return "packeta" if re.fullmatch(r"Z?\d{10}", awb or "") else "sameday"


def courier_of(o, awb):
    """The courier of an order's parcel: the one eMAG names in its AWB statuses when it is known
    (a 10-digit GLS number would otherwise look like Packeta), else guessed from the number."""
    for h in reversed((o.get("emag") or {}).get("awbHistory") or []):
        name = str((h or {}).get("courier") or "").lower()
        if not name:
            continue
        if "gls" in name:
            return "gls"
        if "fan" in name:
            return "fan"
        if "packeta" in name or "zasilkovna" in name:
            return "packeta"
        if "sameday" in name or "easybox" in name:
            return "sameday"
        break
    return courier_for(awb)


EMAG_DELIVERED = re.compile(r"(?<!ne)(?<!un)\b(livrat|delivered)", re.I)
EMAG_RETURN = re.compile(r"refuz|refused|returnat|returned|retur", re.I)
EMAG_CREATED = re.compile(r"\b(new|nou|creat|created|generat|inregistrat)\b", re.I)
EMAG_PICKUP = re.compile(r"(locker|easybox|fanbox|punct|pickup|ridicare).*(depus|disponibil|available|ready|asteapta)|"
                         r"(depus|disponibil|available|ready).*(locker|easybox|fanbox|punct|pickup)", re.I)


def emag_summary(o, courier="FAN Courier"):
    """Tracking summary for a parcel eMAG follows (FAN Courier, GLS): from the AWB statuses eMAG reported."""
    hist = [h for h in ((o.get("emag") or {}).get("awbHistory") or []) if isinstance(h, dict) and h.get("text")]
    events = [{"date": str(h.get("date") or ""), "stateId": None, "state": h["text"], "text": h["text"],
               "place": "", "reason": ""} for h in hist]
    events.sort(key=lambda x: x["date"], reverse=True)
    last = events[0] if events else {}
    text = last.get("text") or ""
    is_return = bool(EMAG_RETURN.search(text))
    if not events or (EMAG_CREATED.search(text) and len(events) == 1):
        kind = "created"
    elif EMAG_DELIVERED.search(text) and not is_return:
        kind = "delivered"
    elif EMAG_PICKUP.search(text):
        kind = "pickup"
    else:
        kind = "transit"
    return {"courier": courier, "via": "eMAG", "stateId": None, "kind": kind,
            "state": text or "AWB created, waiting for the courier", "text": text, "date": last.get("date") or "",
            "isReturn": is_return, "history": events[:MAX_HISTORY], "events": len(hist)}


def order_awb(o):
    """The AWB number to follow for an order: typed in the order editor, or the label made in Atelier."""
    t = o.get("tracking") or {}
    if t.get("number"):
        return clean_awb(t["number"])
    awb = (o.get("emag") or {}).get("awb") or {}
    return clean_awb(awb.get("number"))


def advance(current, new):
    if current in FINAL_STATUSES:
        return current
    if current in RANK and new in RANK and RANK[new] <= RANK[current]:
        return current
    return new


def strip_html(s):
    return html.unescape(re.sub(r"<[^>]+>", "", str(s or ""))).strip()


def iso(s):
    """'2026-12-02 21:10:18' -> '2026-12-02T21:10:18' (ISO strings pass through)."""
    s = str(s or "").strip()
    return s.replace(" ", "T", 1) if re.match(r"\d{4}-\d\d-\d\d \d", s) else s


class TrackError(Exception):
    pass


# ---------- Sameday ----------
def parse_sameday(data):
    events = []
    for e in (data or {}).get("awbHistory") or []:
        try:
            sid = int(e.get("statusStateId"))
        except (TypeError, ValueError):
            sid = None
        events.append({"date": str(e.get("statusDate") or ""), "stateId": sid,
                       "state": str(e.get("statusState") or "").strip(), "text": str(e.get("status") or "").strip(),
                       "place": str(e.get("county") or "").strip(), "reason": str(e.get("reason") or "").strip()})
    events.sort(key=lambda x: x["date"], reverse=True)
    last = events[0] if events else {}
    sid = last.get("stateId")
    kind = SAMEDAY_KIND.get(sid, "transit" if events else "created")
    return {"courier": "Sameday", "stateId": sid, "kind": kind, "state": last.get("state") or "",
            "text": last.get("text") or "", "date": last.get("date") or "",
            "isReturn": bool((data or {}).get("isReturn")), "history": events[:MAX_HISTORY]}


# ---------- Packeta ----------
NUXT_TAGS = {"ShallowReactive", "Reactive", "Ref", "ShallowRef"}


def nuxt_payload(page):
    """Decode Nuxt's __NUXT_DATA__ (devalue: a flat array, values are indexes into it)."""
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        raise TrackError("Packeta page without parcel data (page layout changed?)")
    arr = json.loads(m.group(1))

    def r(i, depth=0):
        if depth > 60 or not isinstance(i, int) or isinstance(i, bool) or i < 0 or i >= len(arr):
            return None
        v = arr[i]
        if isinstance(v, list):
            if v and isinstance(v[0], str) and v[0] in NUXT_TAGS:
                return r(v[1], depth + 1) if len(v) > 1 else None
            return [r(x, depth + 1) for x in v]
        if isinstance(v, dict):
            return {k: r(x, depth + 1) for k, x in v.items()}
        return v
    return r(0)


def packeta_kind(text):
    t = (text or "").lower()
    if re.search(r"return|sent back|back to the sender", t):
        return "transit", True
    if re.search(r"cancel", t):
        return "cancelled", False
    if re.search(r"has been delivered|was delivered|picked up by|collected", t):
        return "delivered", False
    if re.search(r"ready for pick|ready to be picked|waiting for (you|the recipient)|can be picked|stored until", t):
        return "pickup", False
    if re.search(r"out for delivery|on (its|the) way to you|courier (will|is) deliver", t):
        return "out", False
    if re.search(r"waiting for the (package|parcel) handover|waiting for the sender|data received", t):
        return "created", False
    return "transit", False


def parse_packeta(payload):
    """Packeta tracking-page data -> the same summary shape as Sameday, or None when unknown."""
    pk = (((payload or {}).get("data") or {}).get("getPacket")) or {}
    item = pk.get("item") if pk.get("status") == "success" else None
    if not isinstance(item, dict) or not item.get("barcode"):
        return None
    events = []
    for d in item.get("trackingDetails") or []:
        txt = strip_html(d.get("text"))
        events.append({"date": iso(d.get("time")), "stateId": None, "state": txt, "text": "", "place": "",
                       "reason": ""})
    for carrier in ((pk.get("extTracking") or {}).get("items") or []):
        for e in carrier.get("events") or []:
            events.append({"date": iso(e.get("date")), "stateId": None,
                           "state": "%s: %s" % (carrier.get("carrierName") or "carrier", strip_html(e.get("status"))),
                           "text": strip_html(e.get("note")), "place": "", "reason": ""})
    events.sort(key=lambda x: x["date"][:19], reverse=True)
    state = strip_html(item.get("packetStatus"))
    kind, is_return = packeta_kind(state)
    return {"courier": "Packeta", "stateId": None, "kind": kind, "state": state,
            "text": "Pickup point: %s" % item["branchAddress"] if item.get("branchAddress") else "",
            "date": events[0]["date"] if events else "", "isReturn": is_return, "history": events[:MAX_HISTORY]}


def page_url(courier, awb, country="ro"):
    if courier == "gls":
        return GLS_PAGE % ((country or "ro").upper(), awb)
    if courier == "fan":
        return FAN_PAGE % awb
    if courier == "packeta":
        return PACKETA_PAGE % awb.lstrip("Z")
    return SAMEDAY_PAGE % awb


class Tracker:
    def __init__(self, store, notifier, urlopen=None, clock=time.time):
        self.store = store
        self.notifier = notifier
        self._urlopen = urlopen or urllib.request.urlopen
        self.clock = clock
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self.backlog = 0          # never-checked AWBs left for the next pass
        self.gap = REQUEST_GAP_S

    # ---------- couriers ----------
    def _get(self, url, accept):
        req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": UA})
        try:
            with self._urlopen(req, timeout=20) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise TrackError("courier tracking answered HTTP %d" % e.code)
        except (urllib.error.URLError, OSError) as e:
            raise TrackError("courier tracking unreachable (%s)" % e)

    def fetch(self, awb, courier=None):
        """Summary for an AWB, or None when the courier does not know the number."""
        courier = courier or courier_for(awb)
        if courier == "packeta":
            page = self._get(PACKETA_PAGE % awb.lstrip("Z"), "text/html")
            if page is None:
                return None
            try:
                info = parse_packeta(nuxt_payload(page))
            except ValueError as e:
                raise TrackError("Packeta page not readable (%s)" % e)
        else:
            body = self._get(SAMEDAY_URL % urllib.parse.quote(awb), "application/json")
            if body is None:
                return None
            try:
                info = parse_sameday(json.loads(body))
            except ValueError as e:
                raise TrackError("Sameday answer not readable (%s)" % e)
        if info is not None:
            info["url"] = page_url(courier, awb)
        return info

    # ---------- which orders ----------
    def due(self, o, now):
        awb = order_awb(o)
        if not awb:
            return False
        t = o.get("tracking") or {}
        if clean_awb(t.get("number")) != awb or not t.get("checked"):
            return True       # new or changed number: check now, even for finished orders
        courier = courier_of(o, awb)
        if t.get("courier") and t.get("courier") != COURIER_NAME[courier] and not t.get("archived"):
            return True       # eMAG named another courier than the one guessed from the number
        if courier in VIA_EMAG:   # followed through eMAG: look again whenever eMAG reported more
            n = len((o.get("emag") or {}).get("awbHistory") or [])
            return bool(t.get("error")) or (n != t.get("events") and not t.get("archived"))
        if t.get("error") and not t.get("archived") and o.get("status") in DONE_STATUSES:
            return True       # an "unknown AWB" error from before: settle it as an old AWB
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
            due = [o for o in d.get("orders") or [] if self.due(o, now)]
            fresh = lambda o: clean_awb((o.get("tracking") or {}).get("number")) != order_awb(o) or \
                not (o.get("tracking") or {}).get("checked")
            due.sort(key=lambda o: 0 if fresh(o) else 1)      # stable: new numbers first, then re-checks
            todo = [(o.get("id"), order_awb(o), o) for o in due[:MAX_PER_RUN]]
            self.backlog = sum(1 for o in due[MAX_PER_RUN:] if fresh(o))
            for n, (oid, awb, o) in enumerate(todo):
                courier = courier_of(o, awb)
                if courier in VIA_EMAG:
                    info = emag_summary(o, COURIER_NAME[courier])      # no request to the courier
                    info["url"] = page_url(courier, awb, (o.get("emag") or {}).get("country"))
                    notes = []
                    self.store.mutate(lambda dd, i=oid, a=awb, r=info: self._apply(dd, i, a, r, now, notes))
                    continue
                if n and self.gap:
                    time.sleep(self.gap)
                try:
                    info = self.fetch(awb, courier)
                except TrackError as e:
                    log("%s: %s" % (awb, e))
                    continue
                notes = []
                self.store.mutate(lambda dd, i=oid, a=awb, r=info: self._apply(dd, i, a, r, now, notes))
                for title, msg, tag in notes:
                    self.notifier.send(title, msg, tag)
            return len(todo)

    @staticmethod
    def _kind_of(t):
        return t.get("kind") or SAMEDAY_KIND.get(t.get("stateId"), "transit")

    def _apply(self, d, oid, awb, info, now, notes):
        o = next((x for x in d.get("orders") or [] if x.get("id") == oid), None)
        if o is None or order_awb(o) != awb:
            return False     # deleted or edited meanwhile
        old = o.get("tracking") or {}
        same = clean_awb(old.get("number")) == awb
        t = {"number": awb, "first": old.get("first") if same and old.get("first") else now, "checked": now}
        courier = courier_of(o, awb)
        name = COURIER_NAME.get(courier, "Sameday")
        url = page_url(courier, awb, (o.get("emag") or {}).get("country"))
        if o.get("status") in DONE_STATUSES and (info is None or not info["history"]):
            # couriers forget parcels after a few months; the order is finished anyway
            t.update({"courier": name, "archived": True, "final": True, "url": url,
                      "state": "Old AWB - %s no longer has its history" % name})
            o["tracking"] = t
            return True
        if info is None:
            misses = (old.get("misses") or 0) + 1 if same else 1
            t.update({"courier": name, "error": "The courier (%s) does not know this AWB number." % name,
                      "misses": misses, "final": misses >= MAX_MISSES, "url": url})
            o["tracking"] = t
            return True
        t.update(info)
        kind = info["kind"]
        t["final"] = kind in ("delivered", "cancelled")
        o["tracking"] = t
        first_look = not (same and old.get("checked") and not old.get("error"))
        # Atelier status follows the parcel
        if kind == "delivered" and not info["isReturn"]:
            o["status"] = advance(o.get("status"), "Delivered")
        elif info["history"] and not info["isReturn"] and kind not in ("created", "cancelled"):
            o["status"] = advance(o.get("status"), "Shipped")
        # notifications on changes only (not for the first look, and not for labels the eMAG sync follows)
        if first_look or (o.get("emag") or {}).get("awb") or (old.get("date"), old.get("state")) == (info["date"], info["state"]):
            return True
        who = o.get("pointOfContact") or ""
        em = o.get("emag") or {}
        ref = ("eMAG #%s" % em["id"]) if em.get("id") else ""
        label = " - ".join(x for x in (who, ref) if x) or "order"
        tag = "track-" + awb
        old_kind = self._kind_of(old)
        if info["isReturn"] and not old.get("isReturn"):
            notes.append(("Parcel coming back", "%s (AWB %s): %s" % (label, awb, info["state"] or info["text"]), tag))
        elif kind == "delivered" and not info["isReturn"]:
            notes.append(("Parcel delivered", "%s (AWB %s) was delivered." % (label, awb), tag))
        elif kind == "failed":
            reason = info["history"][0].get("reason") if info["history"] else ""
            notes.append(("Delivery attempt failed", "%s (AWB %s)%s" % (label, awb, ": " + reason if reason else ""), tag))
        elif kind == "pickup" and old_kind != "pickup":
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
            self._wake.wait(BURST_PAUSE_S if self.backlog else every_s)
            self._wake.clear()


def start(store, notifier):
    tracker = Tracker(store, notifier)
    threading.Thread(target=tracker.loop, name="tracking", daemon=True).start()
    log("courier tracking started (Sameday / eMAG Courier, Packeta; FAN Courier and GLS through eMAG)")
    return tracker
