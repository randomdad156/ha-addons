#!/usr/bin/env python3
"""Tiny web server for the Atelier Home Assistant add-on.
Serves the single-page app and stores its data in /data/atelier-data.json
(persisted by Home Assistant across restarts/updates), with 14 daily backups.
Reached only through Home Assistant ingress (authenticated).

Saves are revision-checked: the data carries a `_rev` counter, and a POST whose
`_rev` is not the current one gets 409 + the current data, so the app can merge
instead of overwriting changes made elsewhere (another tab, or the eMAG sync).

Routes (any ingress prefix):
  GET  .../data         current data (or null)
  POST .../data         save (409 + current data on a stale _rev)
  GET  .../data/rev     {"rev": n} - cheap change check for the app
  GET  .../emag/status  eMAG sync status for the Settings panel
  POST .../emag/sync    run the eMAG sync now
  GET  .../printer/status   is the USB label printer there
  POST .../printer/test     print one test label (TSPL text)
  POST .../printer/test-pdf print a sample A6 PDF (PDF -> bitmap path)
  POST .../emag/awb/preview|create|reprint   shipping labels (JSON body {order_id, country, ...})
  POST .../tracking/check                    check courier tracking now (after typing an AWB number)
  POST .../emag/products                     which Atelier product each eMAG offer matches ({country})
  POST .../emag/import                       add one existing eMAG order ({order_id, country})
  POST .../emag/stock/set|refresh            product stock on eMAG ({product, value}) / read it now
  POST .../emag/couriers|addresses           eMAG courier accounts / pickup addresses ({country})
"""
import json, os, sys, time, threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# The add-on base image starts this program through s6, which can leave it with an empty
# environment: no SUPERVISOR_TOKEN (Home Assistant API: notifications, time zone) and no TZ.
# s6 keeps the container's variables as files; take the missing ones from there.
CONTAINER_ENV_DIRS = ("/run/s6/container_environment", "/var/run/s6/container_environment")
NEEDED_ENV = ("SUPERVISOR_TOKEN", "TZ")


def load_container_env(env=os.environ, dirs=CONTAINER_ENV_DIRS, names=NEEDED_ENV):
    """Fill env with the names it lacks from s6's container environment. Returns where each came from."""
    found = {}
    for name in names:
        if env.get(name):
            found[name] = "environment"
            continue
        for d in dirs:
            try:
                with open(os.path.join(d, name), encoding="utf-8") as f:
                    value = f.read().strip()
            except OSError:
                continue
            if value:
                env[name] = value
                found[name] = d
                break
    return found


_ENV_FOUND = load_container_env()
if "TZ" in _ENV_FOUND and hasattr(time, "tzset"):
    time.tzset()

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emag_sync  # noqa: E402
import label_printer  # noqa: E402
import emag_awb  # noqa: E402
import tracking  # noqa: E402
import hours  # noqa: E402
import print_queue  # noqa: E402
import auto_labels  # noqa: E402
import payouts  # noqa: E402
import emag_stock  # noqa: E402
import epr  # noqa: E402
import anaf  # noqa: E402
import inbox  # noqa: E402
import invoices  # noqa: E402

DATA_DIR = os.environ.get("ATELIER_DATA_DIR", "/data")
DATA_FILE = os.path.join(DATA_DIR, "atelier-data.json")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
INDEX = os.environ.get("ATELIER_INDEX", "/app/www/index.html")
PORT = int(os.environ.get("ATELIER_PORT", "8099"))
MAX_BACKUPS = 14
_lock = threading.RLock()


def read_raw():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "rb") as f:
            return f.read()
    return b"null"


def read_json():
    try:
        return json.loads(read_raw())
    except Exception:
        return None


def rev_of(d):
    try:
        return int(d.get("_rev") or 0) if isinstance(d, dict) else 0
    except (TypeError, ValueError):
        return 0


def write_data(body):
    with _lock:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, DATA_FILE)
        try:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            day = time.strftime("%Y-%m-%d")
            with open(os.path.join(BACKUP_DIR, "atelier-%s.json" % day), "wb") as f:
                f.write(body)
            files = sorted(x for x in os.listdir(BACKUP_DIR)
                           if x.startswith("atelier-") and x.endswith(".json"))
            while len(files) > MAX_BACKUPS:
                os.remove(os.path.join(BACKUP_DIR, files.pop(0)))
        except Exception:
            pass


def save_from_client(body):
    """Returns (http_status, response_bytes)."""
    try:
        d = json.loads(body)
    except Exception:
        return 400, b"invalid json"
    if not isinstance(d, dict):
        return 400, b"data must be an object"
    with _lock:
        cur = read_json()
        cur_rev = rev_of(cur)
        if rev_of(d) != cur_rev:
            return 409, json.dumps(cur if isinstance(cur, dict) else {"_rev": cur_rev}).encode()
        d["_rev"] = cur_rev + 1
        write_data(json.dumps(d).encode())
        return 200, json.dumps({"ok": True, "rev": d["_rev"]}).encode()


class Store:
    """Server-side read-modify-write of the Atelier data, used by the eMAG sync."""

    def read(self):
        with _lock:
            return read_json()

    def mutate(self, fn):
        with _lock:
            d = read_json()
            if not isinstance(d, dict):
                return False  # Atelier not set up yet - nothing to write into
            if not fn(d):
                return False
            d["_rev"] = rev_of(d) + 1
            write_data(json.dumps(d).encode())
            return True


STORE = Store()
PAYOUTS = payouts.Payouts(STORE)   # eMAG account statement import (orders paid on the payout date)
SYNC = None
PRINTER_DEVICE = os.environ.get("ATELIER_PRINTER", label_printer.DEFAULT_DEVICE)
PRINTER_KEY = os.environ.get("ATELIER_PRINTER_KEY", "")
_print_lock = threading.Lock()


LABELS = None
INVOICES = None
TRACKER = None
GATE = None
NOTIFIER = None
PRESENCE = None     # is the computer with the print relay on (relay printing only)
AUTO = None         # automatic labels for new orders
QUEUE = None        # labels waiting for the printer / working hours
STOCK = None        # emag_stock.Stock (product stock kept by eMAG)


def require_open(what, body):
    if GATE is not None:
        try:
            GATE.require(what, bool((body or {}).get("force")))
        except PermissionError as e:
            raise emag_sync.EmagError(str(e))


_PC = {"at": 0, "on": None}


def computer_on_ha(entity=None, urlopen=urllib.request.urlopen):
    """What Home Assistant says about the computer with the print relay (Settings > Label printer,
    an entity of that computer, e.g. from System Bridge): True / False / None (not set, unknown).
    unavailable or not_home = off. Cached for 30 s."""
    if entity is None:
        entity = str(((STORE.read() or {}).get("settings") or {}).get("printerComputer") or "").strip()
    if not entity:
        return None
    if time.time() - _PC["at"] < 30 and _PC.get("entity") == entity:
        return _PC["on"]
    token = os.environ.get("SUPERVISOR_TOKEN")
    on = None
    if token:
        try:
            req = urllib.request.Request("http://supervisor/core/api/states/" + urllib.parse.quote(entity),
                                         headers={"Authorization": "Bearer " + token})
            with urlopen(req, timeout=5) as r:
                state = str(json.loads(r.read()).get("state") or "")
            on = None if state == "unknown" else state not in ("unavailable", "not_home")
        except Exception as e:
            print("[printer] could not read %s from Home Assistant: %r" % (entity, e), flush=True)
    _PC.update(at=time.time(), on=on, entity=entity)
    return on


_BLIPS = label_printer.Blips()


def printer_light():
    st = _BLIPS.steady(label_printer.status(PRINTER_DEVICE, PRINTER_KEY))
    out = label_printer.light(st, computer_on_ha() if st.get("relay") and not st.get("connected") else None)
    return dict(out, ok=True)


def raw_send(data):
    return label_printer.send(data, PRINTER_DEVICE, key=PRINTER_KEY)


def printer_reachable():
    if PRESENCE is not None:
        return PRESENCE.online()
    return label_printer.status(PRINTER_DEVICE, PRINTER_KEY)["connected"]


def printer_ready_now():
    """For the check after a print: True ready, False the printer (or the relay) dropped off, None unknown."""
    if not label_printer.is_relay(PRINTER_DEVICE):
        return None
    st = label_printer.status(PRINTER_DEVICE, PRINTER_KEY)
    return bool(st.get("connected") and st.get("printer_ready", True))


def printer_send(data, what="label", force=False):
    """Print now, or keep the label in the queue: {"printed": True, ...} or {"queued": True, ...}."""
    with _print_lock:
        if QUEUE is not None:
            return QUEUE.submit(data, what, force)
        return {"printed": True, "bytes": raw_send(data)}


def queue_status():
    return {"ok": True, "items": QUEUE.summary() if QUEUE else [],
            "computer": None if PRESENCE is None else PRESENCE.online(),
            "relay": label_printer.is_relay(PRINTER_DEVICE)}


def print_waiting_now():
    n = QUEUE.flush(ignore_hours=True) if QUEUE else 0
    st = queue_status()
    st["printed"] = n
    if n == 0 and st["items"]:
        st["ok"] = False
        st["error"] = "Nothing printed: the printer is still not reachable."
    return st


def make_labels(sync):
    return emag_awb.Labels(sync, STORE, printer_send, label_printer.pdf_to_label) if sync else None


def need_sync(country):
    if not SYNC:
        raise emag_sync.EmagError("eMAG is not set up yet (Settings > Apps > Atelier > Configuration).")
    return SYNC.get(country)


def need_stock():
    if STOCK is None:
        raise emag_sync.EmagError("eMAG is not set up.")
    return STOCK


def need_sync_all():
    if not SYNC:
        raise emag_sync.EmagError("eMAG is not set up yet (Settings > Apps > Atelier > Configuration).")
    return SYNC


def hours_status():
    cfg = GATE.cfg() if GATE else hours.config({})
    return {"ok": True, "open": GATE.open(cfg) if GATE else True, "describe": hours.describe(cfg),
            "now": time.strftime("%a %H:%M", hours.local()),
            "held": len(NOTIFIER.held) if NOTIFIER else 0,
            "computer": None if PRESENCE is None else PRESENCE.online(),
            "waiting": len(QUEUE.items) if QUEUE else 0}


INBOX = None    # the Notifications page (messages + to-dos)
ANAF = None


def need_inbox():
    if not INBOX:
        raise ValueError("Notifications are not ready yet; try again in a moment.")
    return INBOX


def need_anaf():
    if not ANAF:
        raise anaf.AnafError("The ANAF connection is not ready yet; try again in a moment.")
    return ANAF


def anaf_cif(body):
    if body.get("cif"):
        return body["cif"]
    d = STORE.read()
    return (((d or {}).get("tax") or {}).get("pfa") or {}).get("cif") if isinstance(d, dict) else None


def need_invoices():
    if not INVOICES:
        raise ValueError("Invoicing is not ready yet (the add-on is still starting).")
    return INVOICES


def need_labels():
    if not LABELS:
        raise emag_sync.EmagError("eMAG is not set up yet (Settings > Apps > Atelier > Configuration).")
    return LABELS


# POST actions: name -> fn(body) -> result dict. Errors become {"ok": false, "error": ...}.
ACTIONS = {
    "/printer/test": lambda b: require_open("Nothing is printed", b) or dict(
        printer_send(label_printer.test_label(), "Test label", bool(b.get("force"))), ok=True),
    "/printer/test-pdf": lambda b: require_open("Nothing is printed", b) or dict(
        printer_send(label_printer.pdf_to_label(label_printer.sample_pdf()), "Test PDF", bool(b.get("force"))),
        ok=True),
    "/printer/queue": lambda b: queue_status(),
    "/printer/light": lambda b: printer_light(),
    "/emag/auto-labels": lambda b: {"ok": True, "waiting": AUTO.summary() if AUTO else []},
    "/printer/queue/clear": lambda b: dict(queue_status(), removed=QUEUE.clear(b.get("id")) if QUEUE else 0),
    "/printer/queue/print": lambda b: print_waiting_now(),
    "/emag/awb/preview": lambda b: dict(need_labels().preview(int(b["order_id"]), b.get("country")), ok=True),
    "/emag/awb/create": lambda b: need_labels().create(int(b["order_id"]), b.get("weight"), b.get("parcels"),
                                                       b.get("cod"), bool(b.get("print", True)),
                                                       b.get("country"), bool(b.get("force")),
                                                       None if b.get("dropoff") is None else bool(b.get("dropoff"))),
    "/emag/awb/reprint": lambda b: need_labels().reprint(int(b["order_id"]), b.get("country"),
                                                         bool(b.get("force"))),
    "/emag/calls": lambda b: {"ok": True, "calls": emag_sync.recent_calls()},
    "/emag/vacation": lambda b: need_sync_all().vacation(bool(b.get("on"))),
    "/emag/stock/set": lambda b: need_stock().set(b.get("product"), b.get("value")),
    "/emag/stock/refresh": lambda b: {"ok": True, "stock": need_stock().refresh()},
    "/hours/status": lambda b: hours_status(),
    "/inbox/list": lambda b: need_inbox().listing(),
    "/inbox/counts": lambda b: need_inbox().counts(),
    "/inbox/read": lambda b: need_inbox().read(b.get("ids"), bool(b.get("all"))),
    "/inbox/delete": lambda b: need_inbox().delete(b.get("ids")),
    "/inbox/dismiss": lambda b: need_inbox().dismiss(str(b.get("id") or "")),
    "/inbox/approve": lambda b: need_inbox().approve(str(b.get("expense") or ""), b.get("approve", True) is not False),
    "/inbox/collect": lambda b: need_inbox().collect(str(b.get("payout") or "")),
    "/inbox/remind-done": lambda b: need_inbox().remind_done(str(b.get("id") or "")),
    "/invoice/preview": lambda b: need_invoices().preview(b["order"], b.get("date")),
    "/invoice/issue": lambda b: need_invoices().issue(b["order"], b.get("date")),
    "/invoice/storno": lambda b: need_invoices().storno(b["order"], b.get("date")),
    "/invoice/xml": lambda b: need_invoices().xml(b["order"], bool(b.get("storno"))),
    "/invoice/validate": lambda b: need_invoices().validate(b["order"], bool(b.get("storno"))),
    "/anaf/status": lambda b: need_anaf().status(),
    "/anaf/authorize": lambda b: need_anaf().authorize_url(b.get("redirect")),
    "/anaf/connect": lambda b: need_anaf().connect(b.get("reply")),
    "/anaf/disconnect": lambda b: need_anaf().disconnect(),
    "/anaf/test": lambda b: need_anaf().test(anaf_cif(b)),
    "/payouts/preview": lambda b: PAYOUTS.preview(b),
    "/payouts/apply": lambda b: PAYOUTS.apply(b),
    "/tracking/check": lambda b: (TRACKER.trigger() if TRACKER else None) or {"ok": bool(TRACKER)},
    "/emag/products": lambda b: need_sync(b.get("country")).check_products(STORE.read()),
    "/emag/import": lambda b: need_sync(b.get("country")).import_one(int(b["order_id"])),
    "/emag/couriers": lambda b: {"ok": True, "results": need_labels().client(b.get("country"))
                                 .call("/courier_accounts/read") or []},
    "/emag/addresses": lambda b: {"ok": True, "results": need_labels().client(b.get("country"))
                                  .call("/addresses/read") or []},
}


def run_action(name, body):
    try:
        return ACTIONS[name](body)
    except (emag_sync.EmagError, label_printer.PrinterError, payouts.PayoutError, anaf.AnafError) as e:
        return {"ok": False, "error": str(e)}
    except (KeyError, ValueError, TypeError) as e:
        return {"ok": False, "error": "Bad request: %s" % e}


class Handler(BaseHTTPRequestHandler):
    def _route(self):
        return self.path.split("?", 1)[0].rstrip("/")

    def _send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self._route()
        if p.endswith("/data/rev"):
            self._send(200, json.dumps({"rev": rev_of(STORE.read())}).encode())
            return
        if p.endswith("/data"):
            self._send(200, read_raw())
            return
        if p.endswith("/emag/status"):
            st = SYNC.status(STORE.read()) if SYNC else {"configured": False}
            self._send(200, json.dumps(st).encode())
            return
        if p.endswith("/printer/status"):
            self._send(200, json.dumps(label_printer.status(PRINTER_DEVICE, PRINTER_KEY)).encode())
            return
        with open(INDEX, "rb") as f:
            data = f.read()
        self._send(200, data, "text/html; charset=utf-8")

    def do_POST(self):
        p = self._route()
        if p.endswith("/data"):
            length = int(self.headers.get("Content-Length", "0"))
            code, body = save_from_client(self.rfile.read(length))
            self._send(code, body)
            return
        if p.endswith("/emag/sync"):
            if SYNC:
                SYNC.trigger()
            self._send(200, json.dumps({"ok": bool(SYNC)}).encode())
            return
        for name in ACTIONS:
            if p.endswith(name):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw) if raw else {}
                except Exception:
                    body = {}
                res = run_action(name, body if isinstance(body, dict) else {})
                self._send(200, json.dumps(res).encode())
                return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    print("[env] %s" % ", ".join("%s: %s" % (n, _ENV_FOUND.get(n, "missing")) for n in NEEDED_ENV), flush=True)
    _zone = hours.find_zone()
    print("[hours] time zone %s, local time %s" % (_zone or "unknown (container clock)",
                                                   time.strftime("%a %H:%M", hours.local())), flush=True)
    _opts = emag_sync.load_options(os.path.join(DATA_DIR, "options.json"))
    PRINTER_DEVICE = (str(_opts.get("printer_device") or "").strip() or PRINTER_DEVICE)
    PRINTER_KEY = str(_opts.get("printer_key") or "").strip() or PRINTER_KEY
    if label_printer.is_relay(PRINTER_DEVICE):
        # the computer with the print relay: checked every 30 s; labels waiting print as soon as it is on
        PRESENCE = hours.Presence(lambda: label_printer.status(PRINTER_DEVICE, PRINTER_KEY)["connected"],
                                  on_change=lambda on: [x.wake() for x in (QUEUE, AUTO) if on and x])
        PRESENCE.poll()
        threading.Thread(target=PRESENCE.loop, name="computer-presence", daemon=True).start()
    GATE = hours.Gate(STORE, presence=PRESENCE)
    _quiet = hours.QuietNotifier(emag_sync.Notifier(
        emag_sync.load_options(os.path.join(DATA_DIR, "options.json")).get("notify_service")),
        GATE, os.path.join(DATA_DIR, "held-notifications.json"))
    # every notification is also kept on the Notifications page (its own to-do pushes are not)
    INBOX = inbox.Inbox(os.path.join(DATA_DIR, "inbox.json"), STORE, _quiet)
    NOTIFIER = inbox.Recorder(_quiet, INBOX)
    threading.Thread(target=INBOX.loop, name="inbox", daemon=True).start()
    threading.Thread(target=NOTIFIER.loop, name="held-notifications", daemon=True).start()
    QUEUE = print_queue.PrintQueue(os.path.join(DATA_DIR, "print-queue.json"), raw_send, printer_reachable,
                                   GATE, NOTIFIER, printer_ready=printer_ready_now)
    threading.Thread(target=QUEUE.loop, name="print-queue", daemon=True).start()
    SYNC = emag_sync.start(STORE, DATA_DIR, NOTIFIER, GATE)
    if SYNC:
        # one stock for RO, BG and HU (eMAG shares it): read and written through the first country (RO)
        main = next(iter(SYNC.syncs.values()))
        STOCK = emag_stock.Stock(main, STORE, NOTIFIER, os.path.join(DATA_DIR, "stock.json"))
        SYNC.stock = STOCK
        for s in SYNC.syncs.values():
            s.on_cancel = STOCK.restock
            s.after_run = (lambda changed, first=(s is main): STOCK.refresh() if first or changed else None)
    LABELS = make_labels(SYNC)
    if LABELS:
        LABELS.gate = GATE
        AUTO = auto_labels.AutoLabels(os.path.join(DATA_DIR, "auto-labels.json"), LABELS, STORE, GATE, NOTIFIER)
        for s in SYNC.syncs.values():
            s.on_new_order = AUTO.new_order
        threading.Thread(target=AUTO.loop, name="auto-labels", daemon=True).start()
    _rates = next(iter(SYNC.syncs.values())).rates if SYNC else emag_sync.Rates(os.path.join(DATA_DIR, "fx-rates.json"))
    INVOICES = invoices.Invoices(STORE, LABELS, _rates, notifier=NOTIFIER)
    if LABELS:
        LABELS.after_create = INVOICES.after_label
    TRACKER = tracking.start(STORE, NOTIFIER)
    ANAF = anaf.Anaf(_opts.get("anaf_client_id"), _opts.get("anaf_client_secret"), _opts.get("anaf_redirect_uri"),
                     os.path.join(DATA_DIR, "anaf-token.json"), NOTIFIER)
    threading.Thread(target=ANAF.loop, name="anaf-tokens", daemon=True).start()
    print("[anaf] %s" % ("connected" if ANAF.connected() else "client ID set, not connected" if ANAF.configured()
                         else "not set up (no client ID)"), flush=True)
    EPR = epr.Reminder(STORE, NOTIFIER, os.path.join(DATA_DIR, "epr.json"), now=hours.local)
    threading.Thread(target=EPR.loop, name="epr-reminder", daemon=True).start()
    if label_printer.is_relay(PRINTER_DEVICE):
        print("Label printer: print relay at %s (%s)" % (PRINTER_DEVICE, "reachable" if PRESENCE.online()
                                                          else "not reachable now"), flush=True)
    else:
        print("Label printer: %s (%s)" % (PRINTER_DEVICE, "found" if os.path.exists(PRINTER_DEVICE)
                                           else "not found"), flush=True)
    print("Atelier add-on listening on :%d" % PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
