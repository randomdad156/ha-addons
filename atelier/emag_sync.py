"""eMAG Marketplace -> Atelier + Home Assistant notifications (phase 1).

Runs as a background thread inside the Atelier add-on. Every few minutes it reads
the seller's eMAG orders, shipping labels (AWBs) and return requests, and:

- imports new eMAG orders into Atelier (with inventory decrement, like the app),
- keeps the Atelier order status in step with eMAG,
- sends Home Assistant notifications for new orders, cancellations, shipping
  status changes, return requests and refunds, and low inventory.

Python stdlib only. Credentials come from the add-on options (/data/options.json),
never from the repo. What it remembers between runs lives in /data/emag-state.json.
"""
import base64
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASES = {
    "ro": "https://marketplace-api.emag.ro/api-3",
    "bg": "https://marketplace-api.emag.bg/api-3",
    "hu": "https://marketplace-api.emag.hu/api-3",
}
COUNTRIES = ("ro", "bg", "hu")
# platform currency (eMAG BG switched from BGN to EUR on 1 Jan 2026)
CURRENCY = {"ro": "RON", "bg": "EUR", "hu": "HUF"}
LABEL = {"ro": "eMAG", "bg": "eMAG BG", "hu": "eMAG HU"}
# BNR moved the daily XML to curs.bnr.ro (by Dec 2026 the www address redirects to the home page)
BNR_URLS = ("https://curs.bnr.ro/nbrfxrates.xml", "https://www.bnr.ro/nbrfxrates.xml")
NO_RATE_NOTE = " (no exchange rate: set the RON price by hand)"
FX_FIX_MAX = 20         # orders saved without a rate, fixed per check
FX_MAX_AGE_S = 12 * 3600

ORDER_STATUS = {0: "Canceled", 1: "New", 2: "In progress", 3: "Prepared", 4: "Finalized", 5: "Returned"}
# eMAG order status -> Atelier order status
# New (1) is Pending; acknowledging the order (2, by hand on eMAG or by Atelier with auto_acknowledge)
# means you took it on: In Progress. "Finalized" (4) comes with the invoice / AWB, before the parcel
# is handed over, so it stays In Progress; the courier tracking moves it to Shipped.
TO_ATELIER = {0: "Cancelled", 1: "Pending", 2: "In Progress", 3: "In Progress", 4: "In Progress", 5: "Returned"}
ATELIER_RANK = {"Pending": 0, "In Progress": 1, "Shipped": 2, "Delivered": 3}
PAYMENT = {1: "cash on delivery", 2: "bank transfer", 3: "card"}
CANCEL_REASON = {1: "out of stock", 2: "cancelled by the customer", 3: "customer could not be contacted",
                 15: "courier delivery term too long"}
RMA_STATUS = {1: "Incomplete", 2: "New", 3: "Acknowledged", 4: "Refused", 5: "Canceled", 6: "Received",
              7: "Finalized"}
RMA_TYPE = {1: "replacement (same product)", 2: "replacement (different product)", 3: "refund",
            4: "payment contract cancelled", 5: "voucher"}
REFUND_TYPES = (3, 4, 5)

DELIVERED_RE = re.compile(r"(?<!ne)(?<!un)\b(livrat|delivered|доставен|kézbesítve)", re.I)
REFUSED_RE = re.compile(r"refuz|refused|returnat|returned|retur", re.I)

# eMAG's own trouble (its gateway answers 5xx, it times out, or it cannot be reached): it fixes itself,
# so one notification only once it has lasted this long, and one per outage whatever the error text.
OUTAGE_NOTIFY_MIN = 20
OUTAGE_RE = re.compile(r"HTTP 5\d\d|timed out|TimeoutError|Could not reach eMAG|Temporary failure|Try again|"
                       r"Connection (reset|refused|aborted)|RemoteDisconnected|Bad Gateway|Service Unavailable", re.I)
ORDER_OVERLAP_S = 3 * 3600      # re-read a 3 h window so time-zone drift never loses changes
FIRST_RUN_LOOKBACK_S = 3 * 86400
RMA_LOOKBACK_S = 60 * 86400
RETURN_AWB_BUDGET = 5        # AWB reads per sync for return parcels
AWB_TRACK_DAYS = 30
PHONE_BACKFILL_MAX = 30         # open orders imported before phones were kept: read at most this many per pass
KEEP_ORDERS_DAYS = 120
CHARGES_BUDGET = 5              # eMAG order reads per cycle to fill older orders' delivery fee and vouchers
LINK_BUDGET = 15                # eMAG order reads per cycle for orders linked by hand / COD checks
COD_RECHECK_S = 3600            # how often to re-read a shipped cash-on-delivery order


def log(msg):
    print("[emag] " + msg, flush=True)


def fmt_ts(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def parse_ts(s):
    try:
        return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return None


def norm_key(v):
    return re.sub(r"[\s,;]+", "", str(v or "")).lower()


class EmagError(Exception):
    pass


# ---- recent eMAG calls, for Settings > eMAG sync > "Last eMAG calls" (memory only, redacted)
# Routine reads (polling) are kept only when they fail; everything else (AWB, acknowledge,
# stock, ...) is kept either way, so the request that went wrong can be shown or sent to support.
QUIET_READS = ("/order/read", "/order/count", "/rma/read", "/awb/read", "/product_offer/read",
               "/addresses/read", "/courier_accounts/read")
PRIVATE_KEYS = {"name", "contact", "phone", "phone1", "phone2", "phone_1", "phone_2", "street", "email",
                "address", "billing_name", "billing_phone", "billing_street", "shipping_contact",
                "shipping_phone", "shipping_street", "company", "code", "bank", "iban", "legal_entity_name",
                "authorization", "password", "username"}
CALLS = []
CALLS_MAX = 20
_calls_lock = threading.Lock()


def private(v):
    """A copy of v with personal fields replaced by their length (types stay visible)."""
    if isinstance(v, dict):
        return {k: ("<%s, %d chars>" % (type(x).__name__, len(str(x))) if str(k).lower() in PRIVATE_KEYS
                    and x not in (None, "") else private(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [private(x) for x in v[:5]] + (["... %d more" % (len(v) - 5)] if len(v) > 5 else [])
    return v


def record_call(country, path, payload, ok, answer):
    if ok and path.split("?")[0] in QUIET_READS:
        return
    entry = {"at": int(time.time()), "country": country, "path": path, "ok": ok,
             "request": private(payload), "answer": private(answer)}
    with _calls_lock:
        CALLS.append(entry)
        del CALLS[:-CALLS_MAX]


def connection(parts, now, poll_minutes):
    """The eMAG light in the Atelier sidebar. parts: one status per country (label, last_run,
    last_ok, last_error). ok = every country's last check worked; error = a check failed, or no
    check for a long while (the sync thread is stuck); starting = first check not done yet."""
    if not parts:
        return {"state": "off", "detail": "eMAG sync is not set up"}
    problems = ["%s: %s" % (p.get("label"), p["last_error"]) for p in parts if p.get("last_error")]
    if problems:
        return {"state": "error", "detail": " / ".join(problems)}
    stale_after = (poll_minutes * 3 + 5) * 60
    stale = [p for p in parts if p.get("last_run") and now - p["last_run"] > stale_after]
    if stale:
        return {"state": "error", "detail": " / ".join(
            "%s: no check for %d min" % (p.get("label"), (now - p["last_run"]) // 60) for p in stale)}
    if not all(p.get("last_ok") for p in parts):
        return {"state": "starting", "detail": "first check with eMAG in progress"}
    return {"state": "ok", "detail": "connected, last check %s" % fmt_ts(min(p["last_ok"] for p in parts))}


def recent_calls():
    with _calls_lock:
        return list(reversed(CALLS))


class EmagClient:
    """Minimal eMAG Marketplace API client (Basic auth, JSON over POST)."""

    def __init__(self, username, password, country="ro", urlopen=None, min_interval=0.4):
        self.base = BASES.get(country, BASES["ro"])
        self.country = country
        token = base64.b64encode(("%s:%s" % (username, password)).encode()).decode()
        self.headers = {"Authorization": "Basic " + token, "Content-Type": "application/json",
                        "Accept": "application/json"}
        self._urlopen = urlopen or urllib.request.urlopen
        self._min_interval = min_interval
        self._last = 0.0

    def _fetch(self, path, data, method):
        wait = self._last + self._min_interval - time.time()
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()
        req = urllib.request.Request(self.base + path, data=data, headers=self.headers, method=method)
        try:
            with self._urlopen(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            text = e.read()[:300].decode("utf-8", "replace")
            if e.code == 401:
                raise EmagError("eMAG refused the login (HTTP 401). Check the API username/password, "
                                "that the user has API rights, and that your IP is whitelisted.")
            if e.code == 403:
                raise EmagError("eMAG refused the call (HTTP 403): your IP is probably not whitelisted yet "
                                "(eMAG seller portal > My account > Technical details). %s" % text[:120])
            if e.code == 429:
                raise EmagError("eMAG rate limit hit (HTTP 429); will retry next cycle.")
            raise EmagError("eMAG HTTP %d on %s: %s" % (e.code, path, text))
        except urllib.error.URLError as e:
            raise EmagError("Could not reach eMAG (%s)" % e.reason)

    def get_raw(self, path, params):
        """GET returning raw bytes (e.g. the AWB PDF)."""
        query = urllib.parse.urlencode(params)
        return self._fetch(path + "?" + query, None, "GET")

    def call(self, path, payload=None, method="POST"):
        try:
            res = self._call(path, payload, method)
        except EmagError as e:
            record_call(self.country, path, payload, False, str(e))
            raise
        record_call(self.country, path, payload, True, res)
        return res

    def _call(self, path, payload, method):
        data = json.dumps(payload or {}).encode() if method == "POST" else None
        body = self._fetch(path, data, method)
        try:
            j = json.loads(body)
        except Exception:
            raise EmagError("eMAG returned a non-JSON answer on %s (IP not whitelisted?)" % path)
        if not isinstance(j, dict):
            raise EmagError("Unexpected eMAG answer on %s" % path)
        if j.get("isError"):
            msgs = j.get("messages") or []
            raise EmagError("eMAG error on %s: %s" % (path, "; ".join(str(m) for m in msgs) or "isError"))
        return j.get("results")

    def read_all(self, path, filters=None, per_page=100, max_pages=20):
        out = []
        for page in range(1, max_pages + 1):
            payload = dict(filters or {}, currentPage=page, itemsPerPage=per_page)
            res = self.call(path, payload) or []
            if isinstance(res, dict):
                res = [res]
            out.extend(res)
            if len(res) < per_page:
                break
        return out


def customer_phone(o):
    """The phone the courier uses for this order (shipping first)."""
    c = (o or {}).get("customer") or {}
    for k in ("shipping_phone", "phone_1", "billing_phone", "phone_2"):
        v = str(c.get(k) or "").strip()
        if v:
            return v
    return ""


class Notifier:
    """Sends notifications through the Home Assistant Supervisor proxy."""

    def __init__(self, service="", token=None, urlopen=None):
        service = (service or "").strip()
        if service.startswith("notify."):
            service = service[len("notify."):]
        self.service = service
        self.token = token if token is not None else os.environ.get("SUPERVISOR_TOKEN")
        self._urlopen = urlopen or urllib.request.urlopen

    def send(self, title, message, tag=None):
        log("notify: %s | %s" % (title, message.replace("\n", " / ")))
        if not self.token:
            return False
        if self.service:
            url = "http://supervisor/core/api/services/notify/" + self.service
            # high priority + ttl 0: Android delivers it at once instead of waiting for the phone
            # to wake up (normal-priority pushes can be held back for a long time while it is idle)
            body = {"title": title, "message": message,
                    "data": {"group": "emag", "priority": "high", "ttl": 0,
                             "push": {"interruption-level": "time-sensitive"}}}
            if tag:
                body["data"]["tag"] = tag
        else:
            url = "http://supervisor/core/api/services/persistent_notification/create"
            body = {"title": title, "message": message}
            if tag:
                body["notification_id"] = tag
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": "Bearer " + self.token,
                                              "Content-Type": "application/json"})
        try:
            with self._urlopen(req, timeout=10) as resp:
                resp.read()
            return True
        except Exception as e:  # never let a notification failure stop the sync
            log("notification failed: %s" % e)
            return False


class Rates:
    """RON exchange rates from the National Bank of Romania (BNR) daily XML, cached in a file.
    Used to record eMAG BG/HU order prices in RON like the rest of Atelier."""

    def __init__(self, path, urlopen=None, clock=time.time):
        self.path = path
        self._urlopen = urlopen or urllib.request.urlopen
        self.clock = clock
        self._lock = threading.Lock()
        try:
            with open(path, encoding="utf-8") as f:
                self.cache = json.load(f) or {}
        except Exception:
            self.cache = {}

    @staticmethod
    def parse(xml):
        rates = {}
        for m in re.finditer(r'<Rate currency="([A-Z]{3})"(?:\s+multiplier="(\d+)")?\s*>([0-9.]+)</Rate>', xml):
            rates[m.group(1)] = float(m.group(3)) / float(m.group(2) or 1)
        return rates

    def _refresh(self):
        rates, problems = {}, []
        for url in BNR_URLS:
            try:
                with self._urlopen(urllib.request.Request(url), timeout=15) as resp:
                    rates = self.parse(resp.read().decode("utf-8", "replace"))
            except Exception as e:
                problems.append("%s: %s" % (url, e))
                continue
            if rates:
                break
            problems.append("%s: no rates in the answer" % url)
        if not rates:
            log("exchange rates not refreshed: %s" % "; ".join(problems))
            return
        self.cache = {"fetched": self.clock(), "rates": rates}
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.cache, f)
            os.replace(tmp, self.path)
        except Exception:
            pass

    def rate(self, currency):
        """RON per 1 unit of currency, or None when no rate is known."""
        currency = (currency or "RON").upper()
        if currency == "RON":
            return 1.0
        with self._lock:
            if self.clock() - float(self.cache.get("fetched") or 0) > FX_MAX_AGE_S:
                self._refresh()
            return (self.cache.get("rates") or {}).get(currency)


def gross_price(line):
    """Unit price the customer paid (eMAG sends sale_price without VAT plus a VAT rate)."""
    try:
        sp = float(line.get("sale_price") or 0)
    except (TypeError, ValueError):
        sp = 0.0
    try:
        vat = float(line.get("vat") or 0)
    except (TypeError, ValueError):
        vat = 0.0
    if vat > 1:
        vat = vat / 100.0
    return round(sp * (1 + vat), 2)


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def order_charges(order):
    """What the customer pays on top of the products, in the order's currency: the delivery fee
    (shipping_tax) and the vouchers (negative). Products + these = the invoice total."""
    shipping = _num(order.get("shipping_tax"))
    vouchers = sum(_num(v.get("sale_price")) + _num(v.get("sale_price_vat")) for v in order.get("vouchers") or [])
    return round(shipping, 2), round(vouchers, 2)


def products_total(order):
    """The products' total in the order's currency (lines still in the order)."""
    total = 0.0
    for line in order.get("products") or []:
        try:
            if int(line.get("status", 1)) == 0:
                continue
        except (TypeError, ValueError):
            pass
        total += gross_price(line) * max(0, int(line.get("quantity") or 0))
    return round(total, 2)


def charges_in_ron(order, rate):
    """The order's delivery fee and vouchers in RON as Atelier stores them (order.charges)."""
    shipping, vouchers = order_charges(order)
    return {"shipping": round(shipping * rate, 2), "voucher": round(vouchers * rate, 2)}


def line_keys(line):
    keys = [norm_key(line.get(k)) for k in ("ext_part_number", "part_number", "product_id", "part_number_key")]
    return [k for k in keys if k]


def line_key(line):
    keys = line_keys(line)
    return keys[0] if keys else norm_key(line.get("name"))


OFFER_BATCH = 50   # eMAG bulk save limit


def short_error(msg):
    """The error without eMAG's HTML page: 'eMAG HTTP 502 on /order/read: <html>...' -> 'eMAG HTTP 502 on /order/read'."""
    m = str(msg or "")
    head = m.split(":")[0].strip() if re.match(r"eMAG HTTP \d{3}", m) else m.strip()
    return head[:120]


def offer_stock(of):
    """A listing's stock as eMAG's [{warehouse_id, value}] list (general_stock when there is no list)."""
    out = []
    for s in of.get("stock") or []:
        if isinstance(s, dict):
            try:
                out.append({"warehouse_id": int(s.get("warehouse_id") or 1), "value": int(s.get("value") or 0)})
            except (TypeError, ValueError):
                pass
    if not out and of.get("general_stock") is not None:
        try:
            out = [{"warehouse_id": 1, "value": int(of.get("general_stock") or 0)}]
        except (TypeError, ValueError):
            pass
    return out


def stock_total(stock):
    return sum(max(0, int(s.get("value") or 0)) for s in stock or [])


def pn_keys(product):
    """A product's eMAG part numbers: one, or several separated by commas (e.g. per country)."""
    return [k for k in (norm_key(x) for x in re.split(r"[,;]", str(product.get("emagPartNumber") or ""))) if k]


def match_product(products, line):
    keys = set(line_keys(line))
    if not keys:
        return None
    for p in products:
        if keys & set(pn_keys(p)):
            return p
    for p in products:
        if norm_key(p.get("code")) in keys:
            return p
    return None


def family_of(name):
    n = re.sub(r"\s*\d+\s*$", "", name or "").strip()
    return n or (name or "")


def advance_status(current, new):
    """Never move an order backwards along Pending > In Progress > Shipped > Delivered."""
    if not new:
        return current
    if current in ATELIER_RANK and new in ATELIER_RANK and ATELIER_RANK[new] < ATELIER_RANK[current]:
        return current
    return new


def new_uid(ms):
    def b36(n):
        s = ""
        while True:
            n, r = divmod(n, 36)
            s = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + s
            if not n:
                return s
    return "x" + b36(int(ms)) + "".join(random.choice("0123456789abcdefghijklmnopqrstuvwxyz") for _ in range(4))


def awb_refs(order):
    """AWB references found on an order read. The spec does not document them on
    /order/read, so look in the usual places and keep whatever ids we find."""
    refs = []
    for key in ("awb", "awbs", "shipping", "shipments"):
        val = order.get(key)
        if isinstance(val, dict):
            val = [val]
        if not isinstance(val, list):
            continue
        for a in val:
            if not isinstance(a, dict):
                continue
            if a.get("emag_id"):
                refs.append({"emag_id": int(a["emag_id"])})
            elif a.get("reservation_id"):
                refs.append({"reservation_id": int(a["reservation_id"])})
    out = []
    for r in refs:
        if r not in out:
            out.append(r)
    return out


# eMAG sends the return reason as a code; the text comes from the seller portal (Retururi > a return).
# Each code is the last step of the customer's choice: (primary, secondary[, tertiary]).
RMA_REASONS = {
    43: ("Vreau sa returnez un produs sigilat", "Am primit alt produs decat cel comandat"),
    45: ("Vreau sa returnez un produs sigilat", "Alt motiv"),
    51: ("Vreau sa returnez un produs functional", "Am comandat produsul gresit"),
    111: ("Vreau sa returnez un produs functional", "Nu sunt multumit de produs",
          "Produsul nu corespunde asteptarilor mele"),
    121: ("Vreau sa returnez un produs functional", "Am gasit produsul la un pret mai bun", "La un alt magazin"),
}
RMA_OPEN = (2, 3, 6)     # new, acknowledged, received: the return is still going on
REASON_KEYS = ("return_reason", "reason", "return_reason_text", "reason_text", "reason_name")
TEXT_KEYS = ("name", "label", "text", "description", "value", "title")


def _reason_text(v):
    """eMAG may send a return reason as text, a numeric code or an {id, name} object."""
    if isinstance(v, dict):
        for k in TEXT_KEYS:
            if v.get(k) not in (None, ""):
                return str(v[k]).strip()
        for k in ("id", "code"):
            if v.get(k) not in (None, ""):
                return "reason code %s" % v[k]
        return ""
    if v in (None, "", 0, "0"):
        return ""
    if isinstance(v, (int, float)) or str(v).strip().isdigit():
        steps = RMA_REASONS.get(int(v))
        if steps:
            return ", ".join([steps[1]] + [x[0].lower() + x[1:] for x in steps[2:]]) if len(steps) > 1 else steps[0]
        return "reason code %s" % str(v).strip()
    return str(v).strip()


def rma_reasons(r):
    """The return reason(s): the request's own, then each product's, without repeats."""
    out = []
    for src in [r] + [p for p in (r.get("products") or []) if isinstance(p, dict)]:
        for k in REASON_KEYS:
            t = _reason_text(src.get(k))
            if t and t not in out:
                out.append(t)
    return out


def rma_reason_path(r):
    """The full reason as the customer chose it (primary > secondary > tertiary), for the details window."""
    for src in [r] + [p for p in (r.get("products") or []) if isinstance(p, dict)]:
        v = src.get("return_reason")
        try:
            steps = RMA_REASONS.get(int(v))
        except (TypeError, ValueError):
            steps = None
        if steps:
            return " › ".join(steps)
    return ""


def rma_notes(r):
    out = []
    for src in [r] + [p for p in (r.get("products") or []) if isinstance(p, dict)]:
        for k in ("observations", "customer_observations", "comments"):
            t = str(src.get(k) or "").strip()
            if t and t not in out:
                out.append(t)
    return out


AWB_KEYS = ("awb_number", "awb_barcode", "barcode", "number", "awb")


def _find_awb(v, depth=0):
    if depth > 4:
        return ""
    if isinstance(v, list):
        for x in v:
            got = _find_awb(x, depth + 1)
            if got:
                return got
    if isinstance(v, dict):
        for k in AWB_KEYS:
            x = v.get(k)
            if isinstance(x, (str, int)) and not isinstance(x, bool) and len(str(x).strip()) >= 8:
                return str(x).strip()
        for x in v.values():
            if isinstance(x, (dict, list)):
                got = _find_awb(x, depth + 1)
                if got:
                    return got
    return ""


def rma_awb(r):
    """The return parcel's AWB number, if eMAG sends one."""
    if r.get("_awb"):
        return r["_awb"]
    got = _find_awb(r.get("awbs"))
    if got:
        return got
    for key in ("awbs", "awb", "return_awbs"):
        val = r.get(key)
        if isinstance(val, dict):
            val = [val]
        if isinstance(val, str) and val.strip():
            return val.strip()
        if not isinstance(val, list):
            continue
        for a in val:
            if isinstance(a, str) and a.strip():
                return a.strip()
            if isinstance(a, dict):
                for k in ("awb_number", "awb", "number", "awb_barcode"):
                    if a.get(k):
                        return str(a[k]).strip()
    return ""


def rma_refund(r):
    total = 0.0
    for p in r.get("products") or []:
        try:
            total += float(p.get("refund_value") or 0)
        except (TypeError, ValueError, AttributeError):
            pass
    if not total:
        try:
            total = float(r.get("refund_value") or 0)
        except (TypeError, ValueError):
            total = 0.0
    return round(total, 2)


def rma_kept(r):
    """What eMAG keeps from the refund for the seller (Valoare retinuta), plus the return fee."""
    total = 0.0
    for p in r.get("products") or []:
        try:
            total += float(p.get("retained_amount") or 0)
        except (TypeError, ValueError, AttributeError):
            pass
    return round(total, 2)


def rma_record(r):
    """What Atelier keeps on the order about an eMAG return request (no customer details)."""
    try:
        status = int(r.get("request_status"))
    except (TypeError, ValueError):
        status = 0
    try:
        rtype = int(r.get("return_type"))
    except (TypeError, ValueError):
        rtype = 0
    rec = {"id": r.get("emag_id") or r.get("id"), "status": status,
           "statusText": RMA_STATUS.get(status, "status %s" % status),
           "type": rtype, "typeText": RMA_TYPE.get(rtype, "return"),
           "reason": "; ".join(rma_reasons(r)), "reasonPath": rma_reason_path(r), "note": " | ".join(rma_notes(r)),
           "kept": rma_kept(r),
           "refund": rma_refund(r), "date": str(r.get("date") or "")[:10], "awb": rma_awb(r),
           "products": ", ".join("%sx %s" % (p.get("quantity") or 1, p.get("product_name") or "?")
                                 for p in (r.get("products") or []) if isinstance(p, dict))}
    return {k: v for k, v in rec.items() if v not in ("", None) and not (k == "kept" and not v)}


def is_cashed(v):
    """eMAG's cashed_cod: has the courier collected the cash-on-delivery amount?
    Accepts numbers, numeric strings, booleans and dates; zero/empty/0000-00-00 mean no."""
    if v in (None, "", False):
        return False
    if isinstance(v, bool):
        return v
    try:
        return float(v) > 0
    except (TypeError, ValueError):
        t = str(v).strip()
        return bool(t) and not t.startswith("0000-00-00") and t.lower() not in ("no", "false", "null")


def awb_status_text(result):
    st = result.get("status")
    if isinstance(st, list) and st:
        st = st[-1]
    if isinstance(st, dict):
        name = str(st.get("name") or "").strip()
        desc = str(st.get("description") or "").strip()
        return name if not desc or desc == name else "%s - %s" % (name, desc)
    return str(st or "").strip()


class Sync:
    def __init__(self, client, store, notifier, options, state_path, clock=time.time, country="ro",
                 rates=None):
        self.client = client
        self.country = country if country in BASES else "ro"
        self.label = LABEL[self.country]
        self.currency = CURRENCY[self.country]
        self.rates = rates
        self.store = store
        self.notifier = notifier
        self.opts = options
        self.state_path = state_path
        self.clock = clock
        self.state = self._load_state()
        self._wake = threading.Event()
        self._run_lock = threading.Lock()
        self.running = False
        self.gate = None        # hours.Gate: outside working hours new orders are not acknowledged yet
        self.on_new_order = None    # fn(order_id, country): automatic labels (auto_labels.AutoLabels)
        self.on_cancel = None       # fn(order, order_id, country): stock put back (emag_stock.Stock)
        self.after_run = None       # fn(changed): after each sync run (emag_stock.Stock re-reads the stock)
        self._changed = False       # new orders or status changes in this run

    # ---------- state ----------
    def _load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            st = {}
        for k in ("orders", "rmas", "unlinked"):
            st.setdefault(k, {})
        return st

    def _save_state(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def _notify(self, title, message, tag=None):
        if tag and self.country != "ro":
            tag = "%s-%s" % (self.country, tag)
        self.notifier.send(title.replace("eMAG", self.label, 1), message, tag)

    def _mine(self, em):
        """Is this Atelier order's eMAG link from this sync's country? (older links have no country = RO)"""
        return (em.get("country") or "ro") == self.country

    # ---------- main cycle ----------
    def run_once(self):
        with self._run_lock:
            now = self.clock()
            st = self.state
            first = not st.get("initialized")
            st["last_run"] = now
            try:
                self._sync_orders(now, first)
                self._sync_linked(now)
                self._sync_awbs(now)
                self._sync_rmas(now, first)
                if not first:
                    self._backfill_phones()
                    self._fill_missing_rates()
            except EmagError as e:
                self._fail(str(e))
                return False
            except Exception as e:  # unexpected: keep the thread alive, report it
                self._fail("Unexpected error: %r" % e)
                return False
            if first:
                n_open = sum(1 for o in st["orders"].values() if o.get("status") in (1, 2, 3))
                self._notify("eMAG sync connected",
                             "Atelier is now watching your eMAG orders. %d open order(s) found; existing "
                             "orders were not imported (add them by hand if missing) - every new order "
                             "from now on is imported automatically." % n_open, "emag-connected")
            if st.get("last_error") and st.get("error_notified"):
                self._notify("eMAG sync working again", "The connection to eMAG is back.", "emag-error")
            st["error_notified"] = None
            st["error_since"] = None
            st["initialized"] = True
            st["last_ok"] = now
            st["last_error"] = None
            self._prune(now)
            self._save_state()
            return True

    def _fail(self, msg):
        """Report a failed sync. A problem to act on (key, IP whitelist, ...) notifies at once and again when
        it changes. eMAG's own outage (5xx, timeouts) notifies once it has lasted OUTAGE_NOTIFY_MIN minutes,
        once per outage; "working again" follows only when a problem was notified."""
        log("%s sync failed: %s" % (self.label, msg))
        st, now = self.state, self.clock()
        outage = bool(OUTAGE_RE.search(msg or ""))
        if not st.get("last_error") or not st.get("error_since"):
            st["error_since"] = now
        if outage:
            mins = (now - st["error_since"]) / 60
            if st.get("error_notified") != "outage" and mins >= OUTAGE_NOTIFY_MIN:
                since = time.strftime("%H:%M", time.localtime(st["error_since"]))
                self._notify("eMAG sync problem",
                             "eMAG is not answering properly since %s (%s). This is on eMAG's side: Atelier keeps "
                             "trying every few minutes and picks up any orders made meanwhile once it is back."
                             % (since, short_error(msg)), "emag-error")
                st["error_notified"] = "outage"
        elif msg != st.get("last_error") or st.get("error_notified") != msg:
            self._notify("eMAG sync problem", msg, "emag-error")
            st["error_notified"] = msg
        st["last_error"] = msg
        st["last_error_at"] = now
        self._save_state()

    def _prune(self, now):
        cutoff = now - KEEP_ORDERS_DAYS * 86400
        orders = self.state["orders"]
        for oid in [k for k, v in orders.items() if v.get("seen", now) < cutoff]:
            del orders[oid]
        rmas = self.state["rmas"]
        for rid in [k for k, v in rmas.items() if v.get("seen", now) < cutoff]:
            del rmas[rid]

    # ---------- orders ----------
    def _sync_orders(self, now, first):
        st = self.state
        since = st.get("last_order_check")
        since_ts = (since - ORDER_OVERLAP_S) if since else (now - FIRST_RUN_LOOKBACK_S)
        orders = self.client.read_all("/order/read", {"modifiedAfter": fmt_ts(since_ts)})
        if orders and not st.get("logged_fields"):
            prods = orders[0].get("products") or [{}]
            log("order fields seen: %s; product fields: %s" % (
                sorted(orders[0].keys()), sorted((prods[0] if prods else {}).keys())))
            st["logged_fields"] = True
        for o in sorted(orders, key=lambda x: str(x.get("date") or "")):
            if o.get("id") is not None:
                self._handle_order(o, now, first)
        st["last_order_check"] = now

    def _handle_order(self, o, now, first):
        oid = str(o["id"])
        try:
            status = int(o.get("status"))
        except (TypeError, ValueError):
            status = -1
        recs = self.state["orders"]
        rec = recs.get(oid)
        refs = awb_refs(o)
        if rec is None:
            rec = {"status": status, "seen": now, "linked": False}
            recs[oid] = rec
            if o.get("payment_mode_id") == 1:
                rec["cod"] = True
            if refs:
                rec["awb"] = refs
            if first or status == 0:
                return
            self._changed = True
            result = {}
            self.store.mutate(lambda d: self._import_order(d, o, result))
            rec["linked"] = bool(result.get("imported"))
            if rec["linked"]:
                self.state.setdefault("charges", {})[oid] = True
            self._notify_new_order(o, result)
            if self.on_new_order and status in (1, 2):
                try:
                    self.on_new_order(oid, self.country)
                except Exception as e:      # never let it stop the sync
                    log("automatic label hand-off failed for %s: %r" % (oid, e))
            for low in result.get("low_stock", []):
                self._notify("Low stock: %s" % low["name"],
                             "%s left after eMAG order #%s." % (low["qty"], oid), "low-" + low["name"])
        else:
            for r in refs:
                rec.setdefault("awb", [])
                if r not in rec["awb"]:
                    rec["awb"].append(r)
            if o.get("payment_mode_id") == 1:
                rec["cod"] = True
            if rec.get("linked") and not rec.get("phone"):
                phone = customer_phone(o)
                if phone:
                    self.store.mutate(lambda d: self._fill_phone(d, oid, phone))
                rec["phone"] = True
            if rec.get("linked"):
                self._charges_once(o)
            old = rec.get("status")
            if old != status:
                rec["status"] = status
                self._changed = True
                self._on_status_change(o, oid, old, status)
            self._check_cod(o, oid, rec)
        if (status == 1 and self.opts.get("auto_acknowledge") and not rec.get("ack_tried")
                and (self.gate is None or self.gate.open())):
            rec["ack_tried"] = True
            try:
                self.client.call("/order/acknowledge/%s" % oid)
                log("acknowledged order %s" % oid)
                self.store.mutate(lambda d: self._set_order_status(d, oid, "In Progress"))
            except EmagError as e:
                self._notify("eMAG order #%s not acknowledged" % oid, str(e), "emag-ack-" + oid)

    def _sent(self, oid):
        """Has the parcel left (Atelier status Shipped or later)? None when the order is not in Atelier."""
        for x in (self.store.read() or {}).get("orders") or []:
            em = x.get("emag") or {}
            if str(em.get("id")) == str(oid) and self._mine(em):
                return x.get("status") in ("Shipped", "Delivered", "Returned")
        return None

    def _on_status_change(self, o, oid, old, status):
        new_atelier = TO_ATELIER.get(status)
        sent = self._sent(oid) if status == 0 and self.on_cancel else None
        self.store.mutate(lambda d: self._set_order_status(d, oid, new_atelier, status))
        if status == 0:
            reason = CANCEL_REASON.get(o.get("reason_cancellation"))
            msg = "Order #%s was cancelled%s." % (oid, " (%s)" % reason if reason else "")
            if o.get("payment_mode_id") == 3:
                msg += " It was paid by card, so eMAG refunds the customer."
            self._notify("eMAG order cancelled", msg, "emag-order-" + oid)
            # cancelled before it was shipped: its pieces go back into the eMAG stock. After shipping
            # the parcel is still on its way back, so the stock is left alone.
            if self.on_cancel and old in (1, 2, 3) and sent is False:
                try:
                    self.on_cancel(o, oid, self.country)
                except Exception as e:      # never let it stop the sync
                    log("stock put back for cancelled order %s failed: %r" % (oid, e))
        elif status == 5:
            self._notify("eMAG order returned", "Order #%s is marked as returned on eMAG." % oid,
                         "emag-order-" + oid)
        elif status == 4:
            self._notify("eMAG order finalized", "Order #%s is finalized on eMAG." % oid, "emag-order-" + oid)

    def _fill_phone(self, d, oid, phone):
        """Keep the customer's phone on an order imported before phones were stored."""
        if not phone:
            return False
        for x in d.get("orders") or []:
            em = x.get("emag") or {}
            if em.get("id") == int(oid) and self._mine(em) and not x.get("phone"):
                x["phone"] = phone
                return True
        return False

    def _backfill_phones(self):
        """Once per order: read the open eMAG orders that have no phone yet and keep it."""
        d = self.store.read() or {}
        done = self.state.setdefault("phone_read", [])
        todo = [(x.get("emag") or {}).get("id") for x in d.get("orders") or []
                if (x.get("emag") or {}).get("id") and self._mine(x.get("emag") or {}) and not x.get("phone")
                and x.get("status") not in ("Delivered", "Returned", "Cancelled")
                and str((x.get("emag") or {}).get("id")) not in done][:PHONE_BACKFILL_MAX]
        for oid in todo:
            done.append(str(oid))
            o = self._read_order(oid)
            phone = customer_phone(o) if o else ""
            if phone:
                self.store.mutate(lambda d, oid=oid, phone=phone: self._fill_phone(d, oid, phone))
        del done[:-500]

    def _fill_missing_rates(self):
        """Orders imported while no exchange rate was known (price left at 0 RON): once a rate is
        known, price them from the eMAG order at today's BNR rate. An order whose price you already
        set by hand is left alone."""
        if self.currency == "RON" or not self.rates:
            return
        d = self.store.read() or {}
        todo = [(x.get("emag") or {}).get("id") for x in d.get("orders") or []
                if (x.get("emag") or {}).get("id") and self._mine(x.get("emag") or {})
                and NO_RATE_NOTE in (x.get("notes") or "")
                and not any(float(it.get("itemSellPrice") or 0) for it in x.get("items") or [])][:FX_FIX_MAX]
        if not todo:
            return
        for oid in todo:
            o = self._read_order(oid)
            if not o:
                continue
            currency = self.currency
            for line in o.get("products") or []:
                if line.get("currency"):
                    currency = str(line["currency"]).upper()
                    break
            rate = self.rates.rate(currency)
            if not rate:
                return                      # still no rate: try again next check
            prices = {line_key(line): gross_price(line) for line in o.get("products") or []}
            self.store.mutate(lambda d, oid=oid, rate=rate, prices=prices: self._apply_rate(d, oid, rate, prices))

    def _apply_rate(self, d, oid, rate, prices):
        for x in d.get("orders") or []:
            em = x.get("emag") or {}
            if str(em.get("id")) != str(oid) or not self._mine(em) or NO_RATE_NOTE not in (x.get("notes") or ""):
                continue
            for it in x.get("items") or []:
                if it.get("emagKey") in prices:
                    it["itemSellPrice"] = round(prices[it["emagKey"]] * rate, 2)
            x["notes"] = x["notes"].replace(NO_RATE_NOTE, " (RON at BNR %.4f)" % rate)
            log("%s order %s priced in RON at BNR %.4f" % (self.label, oid, rate))
            return True
        return False

    def _platform_for(self, d, product):
        if product:
            tier = (product.get("tiers") or {}).get("Emag")
            if tier:
                return tier
        for p in d.get("platforms") or []:
            if family_of(p.get("name")).lower() == "emag":
                return p.get("name")
        return "Emag"

    def _import_order(self, d, o, result):
        orders = d.setdefault("orders", [])
        oid = int(o["id"])
        if any((x.get("emag") or {}).get("id") == oid and self._mine(x.get("emag") or {}) for x in orders):
            return False
        products = d.get("products") or []
        inventory = d.get("inventory") or []
        threshold = float((d.get("settings") or {}).get("lowStockThreshold", 5) or 0)
        items, unlinked, first_product = [], [], None
        currency = self.currency
        for line in o.get("products") or []:
            if line.get("currency"):
                currency = str(line["currency"]).upper()
                break
        rate = self.rates.rate(currency) if (self.rates and currency != "RON") else (1.0 if currency == "RON" else None)
        original_total = 0.0
        before = {it.get("id"): float(it.get("qty") or 0) for it in inventory}
        for line in o.get("products") or []:
            try:
                if int(line.get("status", 1)) == 0:
                    continue
            except (TypeError, ValueError):
                pass
            qty = int(line.get("quantity") or 1)
            if qty <= 0:
                continue
            prod = match_product(products, line)
            key = line_key(line)
            price = gross_price(line)
            original_total += price * qty
            items.append({"product": prod.get("name") if prod else (line.get("name") or key),
                          "quantity": qty, "itemSellPrice": round(price * rate, 2) if rate else 0,
                          "emagKey": key})
            if prod:
                first_product = first_product or prod
                for m in prod.get("materials") or []:
                    it = next((i for i in inventory if i.get("id") == m.get("invId")), None)
                    if it is not None:
                        it["qty"] = max(0, float(it.get("qty") or 0) - float(m.get("qty") or 0) * qty)
                        if float(it["qty"]).is_integer():
                            it["qty"] = int(it["qty"])
            else:
                unlinked.append(line.get("name") or key)
                self.state["unlinked"][key] = {"name": line.get("name") or key,
                                               "part_number": line.get("ext_part_number") or line.get("part_number") or "",
                                               "seen": self.clock()}
        if not items:
            return False
        created = parse_ts(o.get("date")) or self.clock()
        c = o.get("customer") or {}
        city = c.get("shipping_city") or c.get("billing_city") or ""
        status = TO_ATELIER.get(int(o.get("status", 1)), "Pending")
        note = "%s #%s" % (self.label, oid)
        if currency != "RON":
            note += " - %.2f %s" % (original_total, currency)
            note += (" (RON at BNR %.4f)" % rate) if rate else NO_RATE_NOTE
        pay = PAYMENT.get(o.get("payment_mode_id"))
        if pay:
            note += " - " + pay
        if city:
            note += " - " + city
        if unlinked:
            note += " - not linked to an Atelier product: " + ", ".join(unlinked)
        new = {
            "id": new_uid(created * 1000),
            "createdAt": int(created * 1000),
            "orderDate": str(o.get("date") or fmt_ts(created))[:10],
            "platform": self._platform_for(d, first_product),
            "status": status,
            "pointOfContact": c.get("shipping_contact") or c.get("name") or "",
            "phone": customer_phone(o),
            "notes": note,
            "items": items,
            "emag": {"id": oid, "status": int(o.get("status", 1)), "country": self.country},
        }
        if rate:
            new["charges"] = charges_in_ron(o, rate)
        orders.append(new)
        result["imported"] = True
        result["currency"] = currency
        result["original_total"] = original_total
        result["rate"] = rate
        result["items"] = items
        result["unlinked"] = unlinked
        result["city"] = city
        result["low_stock"] = [
            {"name": it.get("name"), "qty": it.get("qty")} for it in inventory
            if float(it.get("qty") or 0) <= threshold < before.get(it.get("id"), 0)
        ]
        return True

    def _fill_charges(self, d, o):
        """Give an Atelier order linked to eMAG order o its delivery fee and vouchers (order.charges)
        when it has none yet. Foreign currency uses the rate the order's prices were saved at."""
        oid = str(o.get("id"))
        for x in d.get("orders") or []:
            em = x.get("emag") or {}
            if str(em.get("id")) != oid or not self._mine(em):
                continue
            if "charges" in x:
                return False
            shipping, vouchers = order_charges(o)
            if not shipping and not vouchers:
                x["charges"] = {"shipping": 0, "voucher": 0}
                return True
            mine = sum(_num(i.get("itemSellPrice")) * _num(i.get("quantity")) for i in x.get("items") or [])
            theirs = products_total(o)
            currency = next((str(l["currency"]).upper() for l in o.get("products") or [] if l.get("currency")),
                            self.currency)
            if currency == "RON":
                rate = 1.0
            elif mine > 0 and theirs > 0:
                rate = mine / theirs
            else:
                rate = self.rates.rate(currency) if self.rates else None
            if not rate:
                return False
            x["charges"] = charges_in_ron(o, rate)
            return True
        return False

    def _charges_once(self, o):
        """Fill order.charges the first time a linked order is read again (at most once per order)."""
        done = self.state.setdefault("charges", {})
        oid = str(o.get("id"))
        if done.get(oid):
            return
        done[oid] = True
        self.store.mutate(lambda d: self._fill_charges(d, o))

    def _set_order_status(self, d, oid, new_status, emag_status=None):
        for x in d.get("orders") or []:
            em = x.get("emag") or {}
            if str(em.get("id")) == str(oid) and self._mine(em):
                changed = False
                if emag_status is not None and em.get("status") != emag_status:
                    em["status"] = emag_status
                    changed = True
                ns = advance_status(x.get("status"), new_status) if new_status else x.get("status")
                if ns != x.get("status"):
                    x["status"] = ns
                    changed = True
                return changed
        return False

    def _notify_new_order(self, o, result):
        oid = o["id"]
        items = result.get("items")
        if items:
            total = result.get("original_total") or 0.0
            currency = result.get("currency") or self.currency
        else:
            items = [{"product": l.get("name") or "?", "quantity": l.get("quantity") or 1,
                      "itemSellPrice": gross_price(l)} for l in (o.get("products") or [])]
            total = sum(float(i["itemSellPrice"]) * int(i["quantity"]) for i in items)
            currency = self.currency
        lines = ["%dx %s" % (int(i["quantity"]), i["product"]) for i in items]
        extra = []
        pay = PAYMENT.get(o.get("payment_mode_id"))
        if pay:
            extra.append(pay)
        c = o.get("customer") or {}
        city = result.get("city") or c.get("shipping_city") or c.get("billing_city")
        if city:
            extra.append(city)
        if o.get("delivery_mode") == "pickup":
            extra.append("locker")
        msg = "\n".join(lines) + "\nTotal %.2f %s%s" % (total, currency, (" - " + ", ".join(extra)) if extra else "")
        if result.get("unlinked"):
            msg += "\nNot linked to an Atelier product: %s (link it in Atelier > Settings > eMAG sync)" % \
                   ", ".join(result["unlinked"])
        if not result.get("imported"):
            msg += "\n(Not added to Atelier.)"
        self._notify("New eMAG order #%s" % oid, msg, "emag-order-%s" % oid)

    # ---------- orders linked by hand / imported one at a time ----------
    def _read_order(self, oid):
        res = self.client.call("/order/read", {"id": int(oid)}) or []
        if isinstance(res, dict):
            res = [res]
        return res[0] if res else None

    def _check_cod(self, o, oid, rec):
        """A finalized cash-on-delivery order whose cash eMAG reports as collected was delivered."""
        if rec.get("delivered") or o.get("payment_mode_id") != 1:
            return
        try:
            status = int(o.get("status"))
        except (TypeError, ValueError):
            return
        if status != 4 or not is_cashed(o.get("cashed_cod")):
            return
        rec["delivered"] = True
        if self.store.mutate(lambda d: self._set_order_status(d, oid, "Delivered")):
            self._notify("eMAG order delivered",
                         "Order #%s: the courier collected the cash on delivery, so it was delivered." % oid,
                         "emag-awb-" + str(oid))

    def _sync_linked(self, now):
        """Atelier orders linked to an eMAG order by hand get their status right away (they carry no
        eMAG status yet); shipped cash-on-delivery orders without an Atelier AWB are re-read hourly
        to catch the delivery (eMAG only tracks AWBs created through the API)."""
        d = self.store.read() or {}
        new_links, cod_watch, no_charges = [], [], []
        for x in d.get("orders") or []:
            em = x.get("emag") or {}
            if not em.get("id") or not self._mine(em):
                continue
            oid = str(em["id"])
            if em.get("status") is None:
                new_links.append(oid)
                continue
            rec = self.state["orders"].get(oid)
            if "charges" not in x and not self.state.setdefault("charges", {}).get(oid):
                no_charges.append(oid)
            if (rec and rec.get("cod") and rec.get("status") == 4 and not rec.get("delivered")
                    and not rec.get("awb") and not em.get("awb") and x.get("status") != "Delivered"
                    and now - rec.get("seen", now) <= AWB_TRACK_DAYS * 86400
                    and now - rec.get("cod_checked", 0) >= COD_RECHECK_S):
                cod_watch.append(oid)
        budget = LINK_BUDGET
        for oid in new_links + cod_watch:
            if budget <= 0:
                break
            budget -= 1
            o = self._read_order(oid)
            if not o:
                if oid in new_links:
                    self.store.mutate(lambda dd, i=oid: self._set_order_status(dd, i, None, -1))
                    self._notify("eMAG order #%s not found" % oid,
                                 "An Atelier order is linked to eMAG order #%s, but this eMAG account has no "
                                 "such order. Check the number (and country) in the order editor." % oid,
                                 "emag-link-" + oid)
                continue
            self._apply_link(o, now)
        # orders saved before Atelier kept the delivery fee and vouchers: a few per run
        for oid in no_charges[:CHARGES_BUDGET]:
            try:
                o = self._read_order(oid)
            except EmagError as e:
                log("could not read order %s for its delivery fee: %s" % (oid, e))
                break
            if o:
                self._charges_once(o)
            else:
                self.state.setdefault("charges", {})[oid] = True

    def _apply_link(self, o, now):
        oid = str(o["id"])
        try:
            status = int(o.get("status"))
        except (TypeError, ValueError):
            status = -1
        rec = self.state["orders"].setdefault(oid, {"status": status, "seen": now})
        rec["linked"] = True
        rec["status"] = status
        rec["cod_checked"] = now
        if o.get("payment_mode_id") == 1:
            rec["cod"] = True
        for r in awb_refs(o):
            rec.setdefault("awb", [])
            if r not in rec["awb"]:
                rec["awb"].append(r)
        self.store.mutate(lambda d: self._set_order_status(d, oid, TO_ATELIER.get(status), status))
        self._charges_once(o)
        self._check_cod(o, oid, rec)

    def import_one(self, order_id):
        """Add one existing eMAG order to Atelier (with inventory decrement), e.g. orders that were
        already on eMAG before the sync started."""
        with self._run_lock:
            o = self._read_order(order_id)
            if not o:
                raise EmagError("%s has no order #%s on this account." % (self.label, order_id))
            result = {}
            self.store.mutate(lambda d: self._import_order(d, o, result))
            if not result.get("imported"):
                raise EmagError("%s order #%s is already in Atelier (or has no products left)." %
                                (self.label, order_id))
            self._apply_link(o, self.clock())
            self._save_state()
            return {"ok": True, "order_id": int(o["id"]), "items": result.get("items"),
                    "unlinked": result.get("unlinked"), "status": TO_ATELIER.get(int(o.get("status", 1)))}

    # ---------- shipping (AWB) ----------
    def _sync_awbs(self, now):
        budget = 30
        for oid, rec in self.state["orders"].items():
            if budget <= 0:
                break
            if not rec.get("awb") or rec.get("delivered") or rec.get("status") not in (3, 4):
                continue
            if now - rec.get("seen", now) > AWB_TRACK_DAYS * 86400:
                continue
            for ref in rec["awb"]:
                budget -= 1
                results = self.client.call("/awb/read", ref) or []
                if isinstance(results, dict):
                    results = [results]
                for res in results:
                    text = awb_status_text(res)
                    if not text:
                        continue
                    courier = res.get("courier")
                    if isinstance(courier, list) and courier:
                        courier = courier[0]
                    cname = courier.get("courier_name") if isinstance(courier, dict) else ""
                    # kept on the order: parcels without open courier tracking (FAN Courier) follow it
                    self.store.mutate(lambda d, o=oid, t=text, c=cname: self._awb_history(d, o, t, c, now))
                    if text == rec.get("awb_status"):
                        continue
                    rec["awb_status"] = text
                    if DELIVERED_RE.search(text):
                        rec["delivered"] = True
                        self.store.mutate(lambda d, o=oid: self._set_order_status(d, o, "Delivered"))
                        self._notify("eMAG order delivered", "Order #%s: %s%s" % (
                            oid, text, " (%s)" % cname if cname else ""), "emag-awb-" + oid)
                    else:
                        title = "eMAG parcel refused or returning" if REFUSED_RE.search(text) else "eMAG shipping update"
                        self._notify(title, "Order #%s: %s%s" % (oid, text, " (%s)" % cname if cname else ""),
                                     "emag-awb-" + oid)

    def _awb_history(self, d, oid, text, courier, now):
        """Add eMAG's AWB status to the order's emag.awbHistory when it is new."""
        for x in d.get("orders") or []:
            em = x.get("emag") or {}
            if str(em.get("id")) == str(oid) and self._mine(em):
                hist = em.setdefault("awbHistory", [])
                if hist and hist[-1].get("text") == text:
                    return False
                hist.append({"date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "text": text,
                             "courier": courier or ""})
                del hist[:-20]
                return True
        return False

    # ---------- returns (RMA) ----------
    def _sync_rmas(self, now, first):
        rmas = self.client.read_all("/rma/read", {"date_start": fmt_ts(now - RMA_LOOKBACK_S)})
        recs = self.state["rmas"]
        if rmas and self.state.get("logged_rma_fields") != 2:
            prods = rmas[0].get("products") or [{}]
            log("return fields seen: %s; product fields: %s; reasons: %s" % (
                sorted(rmas[0].keys()), sorted((prods[0] if prods and isinstance(prods[0], dict) else {}).keys()),
                [(k, x.get(k)) for r in rmas[:3] for x in [r] + [p for p in (r.get("products") or [])
                                                                 if isinstance(p, dict)]
                 for k in REASON_KEYS if x.get(k) not in (None, "")]))
            aw = next((r.get("awbs") for r in rmas if r.get("awbs")), None)
            log("return awbs look like: %s" % json.dumps(aw)[:300] if aw else "returns carry no awbs yet")
            self.state["logged_rma_fields"] = 2
        unknown = sorted({str(x.get("return_reason")) for r in rmas for x in [r] + list(r.get("products") or [])
                          if isinstance(x, dict) and str(x.get("return_reason") or "").isdigit()
                          and int(x["return_reason"]) not in RMA_REASONS})
        if unknown and unknown != self.state.get("unknown_reasons"):
            log("return reason codes without text (add them to RMA_REASONS): %s" % ", ".join(unknown))
            self.state["unknown_reasons"] = unknown
        shown = [r for r in rmas if str(r.get("request_status")) != "1" and r.get("order_id")]
        self._return_awbs(shown)
        if shown:
            self.store.mutate(lambda d: self._attach_rmas(d, shown))
        for r in rmas:
            key = str(r.get("emag_id") or r.get("id") or "")
            if not key:
                continue
            try:
                status = int(r.get("request_status"))
            except (TypeError, ValueError):
                status = 0
            rec = recs.get(key)
            if rec is None:
                recs[key] = {"status": status, "seen": now, "order_id": r.get("order_id")}
                if not first and status != 1:
                    self._notify_new_rma(r, status)
                continue
            rec["seen"] = now
            if rec.get("status") == status:
                continue
            old = rec.get("status")
            rec["status"] = status
            if old == 1 and status == 2:
                self._notify_new_rma(r, status)
                continue
            self._notify_rma_change(r, status)

    def _return_awbs(self, rmas, budget=RETURN_AWB_BUDGET):
        """/rma/read gives the return parcel only as {"reservation_id": …}: read its AWB number once
        (kept in the sync state) so the order can show it."""
        cache = self.state.setdefault("return_awbs", {})
        for r in rmas:
            if _find_awb(r.get("awbs")):
                continue
            for a in r.get("awbs") or []:
                rid = str(a.get("reservation_id") or "") if isinstance(a, dict) else ""
                if not rid:
                    continue
                if rid not in cache and budget > 0:
                    budget -= 1
                    try:
                        cache[rid] = _find_awb(self.client.call("/awb/read", {"reservation_id": int(rid)}) or [])
                    except (EmagError, ValueError):
                        continue
                if cache.get(rid):
                    r["_awb"] = cache[rid]
                    break

    def _attach_rmas(self, d, rmas):
        """Keep each return request on its Atelier order (order.rma), the newest when there are several."""
        by_order = {}
        for r in rmas:
            oid = str(r.get("order_id"))
            cur = by_order.get(oid)
            if cur is None or int(r.get("emag_id") or r.get("id") or 0) >= int(cur.get("emag_id") or cur.get("id") or 0):
                by_order[oid] = r
        changed = False
        for x in d.get("orders") or []:
            em = x.get("emag") or {}
            r = by_order.get(str(em.get("id")))
            if r is None or not self._mine(em):
                continue
            rec = rma_record(r)
            old = x.get("rma") or {}
            if old.get("id") and rec.get("id") and int(old["id"]) > int(rec["id"]):
                continue
            if old != rec:
                x["rma"] = rec
                changed = True
        return changed

    def _rma_summary(self, r):
        prods = r.get("products") or []
        names = ", ".join("%sx %s" % (p.get("quantity") or 1, p.get("product_name") or "?") for p in prods)
        rtype = RMA_TYPE.get(r.get("return_type"), "return")
        return names, rtype

    def _refund_value(self, r):
        total = 0.0
        for p in r.get("products") or []:
            try:
                total += float(p.get("refund_value") or 0)
            except (TypeError, ValueError):
                pass
        if not total:
            try:
                total = float(r.get("refund_value") or 0)
            except (TypeError, ValueError):
                total = 0.0
        return total

    def _notify_new_rma(self, r, status):
        names, rtype = self._rma_summary(r)
        msg = "Order #%s: %s\nType: %s" % (r.get("order_id"), names or "products", rtype)
        reasons = rma_reasons(r)
        if reasons:
            msg += "\nReason: %s" % "; ".join(reasons)
        notes = rma_notes(r)
        if notes:
            msg += "\nCustomer note: %s" % " | ".join(notes)
        self._notify("New eMAG return request", msg, "emag-rma-%s" % (r.get("emag_id") or r.get("id")))

    def _notify_rma_change(self, r, status):
        names, rtype = self._rma_summary(r)
        oid = r.get("order_id")
        tag = "emag-rma-%s" % (r.get("emag_id") or r.get("id"))
        if status == 7 and r.get("return_type") in REFUND_TYPES:
            value = self._refund_value(r)
            self.store.mutate(lambda d: self._set_order_status(d, oid, "Returned"))
            self._notify("eMAG refund finalized", "Order #%s: %s (%s)%s" % (
                oid, names or "products", rtype, ", %.2f refunded" % value if value else ""), tag)
            return
        self._notify("eMAG return: %s" % RMA_STATUS.get(status, status),
                     "Order #%s: %s (%s)" % (oid, names or "products", rtype), tag)

    # ---------- vacation mode ----------
    def vacation_on(self):
        """Save every listing's stock, then set it to 0 on eMAG. Safe to repeat: listings saved
        before are not saved again (so their real stock is never overwritten with the 0)."""
        with self._run_lock:
            vac = self.state.setdefault("vacation", {"on": self.clock(), "saved": {}})
            vac.setdefault("on", self.clock())
            saved = vac.setdefault("saved", {})
            offers = self.client.read_all("/product_offer/read", per_page=100, max_pages=20)
            todo = []
            for of in offers:
                oid = str(of.get("id") or "")
                stock = offer_stock(of)
                if not oid or not stock_total(stock):
                    continue
                if oid not in saved:
                    saved[oid] = {"stock": stock, "name": of.get("name") or ""}
                todo.append(oid)
            self._save_state()
            for i in range(0, len(todo), OFFER_BATCH):
                part = todo[i:i + OFFER_BATCH]
                self.client.call("/offer/save", {"data": [
                    {"id": int(oid), "stock": [dict(s, value=0) for s in saved[oid]["stock"]]} for oid in part]})
            log("%s vacation on: %d listings set to stock 0" % (self.label, len(todo)))
            return {"country": self.country, "zeroed": len(todo), "saved": len(saved)}

    def vacation_off(self):
        """Put back the stock saved by vacation_on. A listing whose stock you changed on eMAG
        meanwhile (no longer 0) is left as it is."""
        with self._run_lock:
            vac = self.state.get("vacation")
            if not vac:
                return {"country": self.country, "restored": 0, "skipped": [], "saved": 0}
            saved = vac.get("saved") or {}
            current = {str(of.get("id")): of for of in
                       self.client.read_all("/product_offer/read", per_page=100, max_pages=20)}
            todo, skipped = [], []
            for oid, rec in saved.items():
                of = current.get(oid)
                if of is None:
                    skipped.append(rec.get("name") or oid)      # listing gone
                elif stock_total(offer_stock(of)):
                    skipped.append(rec.get("name") or oid)      # stock changed by hand: keep it
                else:
                    todo.append(oid)
            for i in range(0, len(todo), OFFER_BATCH):
                part = todo[i:i + OFFER_BATCH]
                self.client.call("/offer/save", {"data": [
                    {"id": int(oid), "stock": saved[oid]["stock"]} for oid in part]})
                for oid in part:            # restored: a retry after an error does not count them again
                    saved.pop(oid, None)
                self._save_state()
            restored = len(todo)
            self.state.pop("vacation", None)
            self._save_state()
            log("%s vacation off: %d listings restored, %d left as they were" % (
                self.label, restored, len(skipped)))
            return {"country": self.country, "restored": restored, "skipped": skipped}

    # ---------- product check ----------
    def check_products(self, data):
        """Read the offers listed on eMAG and say which Atelier product each one's orders would go to.
        Matching uses the codes only (part number, eMAG product id, PNK), never the names."""
        offers = self.client.read_all("/product_offer/read", per_page=100, max_pages=10)
        products = (data or {}).get("products") or []
        out = []
        for of in offers:
            line = {"product_id": of.get("id"), "part_number": of.get("part_number"),
                    "part_number_key": of.get("part_number_key")}
            p = match_product(products, line)
            via = ""
            if p:
                via = "eMAG part number" if set(pn_keys(p)) & set(line_keys(line)) else "product code"
            out.append({
                "id": of.get("id"),
                "name": of.get("name") or "",
                "part_number": of.get("part_number") or "",
                "pnk": of.get("part_number_key") or "",
                "active": of.get("status") == 1,
                "key": str(of.get("part_number") or of.get("id") or ""),
                "product": p.get("code") if p else None,
                "product_name": p.get("name") if p else None,
                "via": via,
            })
        out.sort(key=lambda x: (x["product"] is not None, not x["active"], x["name"].lower()))
        return {"ok": True, "country": self.country, "offers": out}

    # ---------- status for the Atelier UI ----------
    def status(self, data=None):
        st = self.state
        linked_keys = set()
        for p in (data or {}).get("products") or []:
            linked_keys.update(pn_keys(p))
            if p.get("code"):
                linked_keys.add(norm_key(p["code"]))
        unlinked = [{"key": k, "name": v.get("name"), "part_number": v.get("part_number")}
                    for k, v in st["unlinked"].items() if k not in linked_keys]
        return {
            "configured": True,
            "country": self.country,
            "label": self.label,
            "running": self.running,
            "last_run": st.get("last_run"),
            "last_ok": st.get("last_ok"),
            "last_error": st.get("last_error"),
            "initialized": bool(st.get("initialized")),
            "tracked_orders": len(st["orders"]),
            "imported_orders": sum(1 for o in st["orders"].values() if o.get("linked")),
            "open_returns": sum(1 for r in st["rmas"].values() if r.get("status") in (2, 3, 6)),
            "unlinked": unlinked,
            "poll_minutes": self.poll_minutes(),
            "vacation": bool(st.get("vacation")),
            "vacation_since": (st.get("vacation") or {}).get("on"),
            "vacation_listings": len((st.get("vacation") or {}).get("saved") or {}),
            "connection": connection([{"label": self.label, "last_run": st.get("last_run"),
                                       "last_ok": st.get("last_ok"), "last_error": st.get("last_error")}],
                                     self.clock(), self.poll_minutes()),
        }

    def poll_minutes(self):
        try:
            return max(2, min(60, int(self.opts.get("poll_minutes") or 5)))
        except (TypeError, ValueError):
            return 5

    # ---------- thread ----------
    def trigger(self):
        self._wake.set()

    def loop(self):
        self.running = True
        time.sleep(random.uniform(5, 20))
        while True:
            self._changed = False
            ok = self.run_once()
            if ok and self.after_run:
                try:
                    self.after_run(self._changed)
                except Exception as e:      # never let it stop the sync
                    log("%s after-sync step failed: %r" % (self.label, e))
            self._wake.clear()
            self._wake.wait(self.poll_minutes() * 60 + random.uniform(0, 30))


class MultiSync:
    """One Sync per eMAG country (each country is a separate eMAG platform and API)."""

    def __init__(self, syncs):
        self.syncs = syncs  # country -> Sync, in display order
        self.stock = None   # emag_stock.Stock (product stock, read from the RO listings)

    def get(self, country):
        country = (country or "ro").lower()
        if country not in self.syncs:
            raise EmagError("eMAG %s is not enabled in the Atelier app Configuration (emag_countries)." %
                            country.upper())
        return self.syncs[country]

    def trigger(self):
        for s in self.syncs.values():
            s.trigger()

    def status(self, data=None):
        parts = [s.status(data) for s in self.syncs.values()]
        unlinked, seen = [], set()
        for p in parts:
            for u in p["unlinked"]:
                if u["key"] not in seen:
                    seen.add(u["key"])
                    unlinked.append(u)
        errors = ["%s: %s" % (p["label"], p["last_error"]) for p in parts if p.get("last_error")]
        runs = [p["last_run"] for p in parts if p.get("last_run")]
        oks = [p.get("last_ok") for p in parts]
        return {
            "configured": True,
            "countries": [{"country": p["country"], "label": p["label"], "last_run": p["last_run"],
                           "last_ok": p["last_ok"], "last_error": p["last_error"],
                           "imported_orders": p["imported_orders"]} for p in parts],
            "running": any(p["running"] for p in parts),
            "last_run": min(runs) if len(runs) == len(parts) and runs else None,
            "last_ok": min(oks) if all(oks) else None,
            "last_error": " / ".join(errors) or None,
            "initialized": all(p["initialized"] for p in parts),
            "tracked_orders": sum(p["tracked_orders"] for p in parts),
            "imported_orders": sum(p["imported_orders"] for p in parts),
            "open_returns": sum(p["open_returns"] for p in parts),
            "unlinked": unlinked,
            "poll_minutes": parts[0]["poll_minutes"] if parts else 5,
            "vacation": any(p["vacation"] for p in parts),
            "vacation_since": min([p["vacation_since"] for p in parts if p.get("vacation_since")] or [None]),
            "vacation_listings": sum(p["vacation_listings"] for p in parts),
            "connection": connection(parts, min((s.clock() for s in self.syncs.values()), default=time.time()),
                                     parts[0]["poll_minutes"] if parts else 5),
        }

    def vacation(self, on):
        """Vacation mode for every enabled country. A country that fails is reported; switching again
        retries it (each step is safe to repeat)."""
        results, errors = [], []
        for s in self.syncs.values():
            try:
                results.append(s.vacation_on() if on else s.vacation_off())
            except EmagError as e:
                errors.append("%s: %s" % (s.label, e))
        if self.stock is not None:
            try:
                self.stock.refresh()
            except EmagError as e:
                log("stock not read after vacation mode: %s" % e)
        return {"ok": not errors, "on": on, "results": results,
                "error": " / ".join(errors) or None}


def countries_from(opts):
    raw = opts.get("emag_countries")
    if isinstance(raw, str):
        raw = re.split(r"[\s,;]+", raw)
    out = []
    for c in raw or [opts.get("emag_country") or "ro"]:
        c = str(c or "").strip().lower()
        if c in BASES and c not in out:
            out.append(c)
    return out or ["ro"]


def state_file(data_dir, country):
    return os.path.join(data_dir, "emag-state.json" if country == "ro" else "emag-state-%s.json" % country)


def load_options(path="/data/options.json"):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def start(store, data_dir="/data", notifier=None, gate=None):
    """Start the background sync (one per enabled eMAG country) if credentials are configured.
    Returns a MultiSync or None."""
    opts = load_options(os.path.join(data_dir, "options.json"))
    user = (opts.get("emag_username") or "").strip()
    pw = opts.get("emag_password") or ""
    if not user or not pw:
        log("eMAG sync off: set emag_username and emag_password in the add-on Configuration tab.")
        return None
    notifier = notifier or Notifier(opts.get("notify_service"))
    rates = Rates(os.path.join(data_dir, "fx-rates.json"))
    syncs = {}
    for c in countries_from(opts):
        syncs[c] = Sync(EmagClient(user, pw, c), store, notifier, opts, state_file(data_dir, c),
                        country=c, rates=rates)
        syncs[c].gate = gate
        threading.Thread(target=syncs[c].loop, name="emag-sync-" + c, daemon=True).start()
    multi = MultiSync(syncs)
    log("eMAG sync started for %s (every %d min)" % (", ".join(LABEL[c] for c in syncs),
                                                     next(iter(syncs.values())).poll_minutes()))
    return multi
