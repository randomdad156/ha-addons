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
  POST .../printer/test     print one test label
"""
import json, os, sys, time, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import emag_sync  # noqa: E402
import label_printer  # noqa: E402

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
SYNC = None
PRINTER_DEVICE = os.environ.get("ATELIER_PRINTER", label_printer.DEFAULT_DEVICE)
_print_lock = threading.Lock()


def print_test():
    with _print_lock:
        try:
            n = label_printer.send(label_printer.test_label(), PRINTER_DEVICE)
            return 200, {"ok": True, "bytes": n}
        except label_printer.PrinterError as e:
            return 200, {"ok": False, "error": str(e)}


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
            self._send(200, json.dumps(label_printer.status(PRINTER_DEVICE)).encode())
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
        if p.endswith("/printer/test"):
            code, res = print_test()
            self._send(code, json.dumps(res).encode())
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    SYNC = emag_sync.start(STORE, DATA_DIR)
    PRINTER_DEVICE = (emag_sync.load_options(os.path.join(DATA_DIR, "options.json")).get("printer_device")
                      or PRINTER_DEVICE)
    print("Label printer: %s (%s)" % (PRINTER_DEVICE, "found" if os.path.exists(PRINTER_DEVICE)
                                       else "not found"), flush=True)
    print("Atelier add-on listening on :%d" % PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
