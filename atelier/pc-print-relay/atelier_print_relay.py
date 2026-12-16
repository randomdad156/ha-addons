"""Atelier print relay: lets the Atelier add-on print on a label printer paired with this
Windows computer over Bluetooth (or any printer that shows up as a COM port).

Atelier POSTs the label (TSPL bytes) to http://<this computer>:8732/print with the shared key
in the X-Atelier-Key header; the relay writes it to the printer's COM port.

    GET  /status   {"ok": true, "port": "COM3", "printer": "ready" | "<problem>", "checked": <unix time>}
                   (key needed). The printer is checked in the background every CHECK_EVERY seconds by
                   opening its COM port (that is what connects to it over Bluetooth), and after each print.
    POST /print    body = the label; 200 {"ok": true, "bytes": n} or 503 {"ok": false, "error": "..."}

Settings live in config.json next to this script (install.ps1 puts both in %USERPROFILE%\\AtelierPrintRelay):
    {"key": "<shared secret>", "port": "COM3", "listen": 8732}
install.ps1 writes them, finds the printer's COM port and starts the relay at logon.
Standard library only.
"""
import base64
import hmac
import json
import os
import sys
import threading
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))   # settings and log live next to the script
CONFIG = os.path.join(APP_DIR, "config.json")
LOG = os.path.join(APP_DIR, "relay.log")
MAX_LABEL = 8 * 1024 * 1024
CHECK_EVERY = 60                  # seconds between printer checks
_lock = threading.Lock()


def log(msg):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if os.path.getsize(LOG) > 512 * 1024:          # keep the log small
            with open(LOG, encoding="utf-8") as f:
                tail = f.readlines()[-500:]
            with open(LOG, "w", encoding="utf-8") as f:
                f.writelines(tail)
    except OSError:
        pass
    if sys.stdout:
        print(line, flush=True)


def load_config(path=CONFIG):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    if not cfg.get("key") or not cfg.get("port"):
        raise SystemExit("config.json needs a key and a port")
    cfg.setdefault("listen", 8732)
    return cfg


# Python from the Microsoft Store cannot open COM ports (its sandbox hides them), so the label
# is written by Windows PowerShell's SerialPort, fed through standard input. Works with any Python.
_PS_WRITE = (
    "$ErrorActionPreference='Stop';"
    "$b=[Convert]::FromBase64String([Console]::In.ReadToEnd());"
    "$p=New-Object System.IO.Ports.SerialPort $env:ATELIER_PORT;"
    "$p.WriteTimeout=20000;$p.Open();"
    "try{$p.Write($b,0,$b.Length);$p.BaseStream.Flush();Start-Sleep -Milliseconds 300}finally{$p.Close()}"
)


def write_port(port, data, run=subprocess.run):
    """Send the label to the printer's COM port. Raises OSError with Windows' reason."""
    with _lock:                                        # one label at a time
        try:
            r = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_WRITE],
                    input=base64.b64encode(bytes(data)), capture_output=True, timeout=60,
                    env=dict(os.environ, ATELIER_PORT=str(port).strip()),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise OSError(110, "the printer did not take the label within 60 s")
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            reason = next((l for l in err if l.strip() and not l.startswith(("At line", "+ "))), "write failed")
            raise OSError(5, reason.strip())


_PS_OPEN = (
    "$ErrorActionPreference='Stop';"
    "$p=New-Object System.IO.Ports.SerialPort $env:ATELIER_PORT;$p.Open();$p.Close()"
)


def open_port(port, run=subprocess.run):
    """Connect to the printer and let go (no data sent). Raises OSError with Windows' reason."""
    try:
        r = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_OPEN],
                capture_output=True, timeout=30, env=dict(os.environ, ATELIER_PORT=str(port).strip()),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise OSError(110, "the printer did not answer within 30 s")
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        reason = next((l for l in err if l.strip() and not l.startswith(("At line", "+ "))), "could not open the port")
        raise OSError(5, reason.strip())


class PrinterCheck:
    """Whether the printer answers: checked every CHECK_EVERY seconds and after each print.
    A check never waits for a label being printed (it is skipped and tried next time)."""

    def __init__(self, port, opener=open_port, clock=time.time):
        self.port = port
        self.opener = opener
        self.clock = clock
        self.printer = "not checked yet"
        self.checked = None

    def set(self, ok, reason=""):
        was = self.printer
        self.printer = "ready" if ok else ("not reachable (off, out of Bluetooth range or not paired): %s" % reason)
        self.checked = self.clock()
        if (was == "ready") != ok and was != "not checked yet":
            log("printer %s" % ("ready again" if ok else self.printer))

    def run_once(self):
        if not _lock.acquire(blocking=False):          # a label is printing: it says how the printer is
            return
        try:
            try:
                self.opener(self.port)
                self.set(True)
            except OSError as e:
                self.set(False, e.strerror or str(e))
        finally:
            _lock.release()

    def loop(self, every=CHECK_EVERY):
        while True:
            try:
                self.run_once()
            except Exception as e:                      # never let the thread die
                log("printer check failed: %r" % e)
            time.sleep(every)


def make_handler(cfg, writer=write_port, check=None):
    key = str(cfg["key"])

    class Handler(BaseHTTPRequestHandler):
        server_version = "AtelierPrintRelay/1"

        def log_message(self, fmt, *args):             # quiet: our own log only
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            given = self.headers.get("X-Atelier-Key") or ""
            if hmac.compare_digest(given.encode(), key.encode()):
                return True
            log("refused a request from %s (wrong key)" % self.client_address[0])
            self._send(401, {"ok": False, "error": "Wrong print relay key."})
            return False

        def do_GET(self):
            if self.path.rstrip("/") != "/status":
                return self._send(404, {"ok": False, "error": "Not found"})
            if not self._authorized():
                return
            if check is None:
                return self._send(200, {"ok": True, "port": cfg["port"], "printer": "ready"})
            self._send(200, {"ok": True, "port": cfg["port"], "printer": check.printer, "checked": check.checked})

        def do_POST(self):
            if self.path.rstrip("/") != "/print":
                return self._send(404, {"ok": False, "error": "Not found"})
            if not self._authorized():
                return
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_LABEL:
                return self._send(400, {"ok": False, "error": "Empty or too large label."})
            data = self.rfile.read(n)
            try:
                writer(cfg["port"], data)
            except OSError as e:
                log("print failed on %s: %s" % (cfg["port"], e))
                if check is not None:
                    check.set(False, e.strerror or str(e))
                return self._send(503, {"ok": False, "error": "The printer on %s is not reachable (off, out of "
                                        "Bluetooth range or not paired): %s" % (cfg["port"], e.strerror or e)})
            if check is not None:
                check.set(True)
            log("printed %d bytes from %s" % (len(data), self.client_address[0]))
            self._send(200, {"ok": True, "bytes": len(data)})

    return Handler


def main():
    os.makedirs(APP_DIR, exist_ok=True)
    cfg = load_config()
    ThreadingHTTPServer.allow_reuse_address = False    # on Windows it would let a second copy share the port
    try:
        check = PrinterCheck(cfg["port"])
        srv = ThreadingHTTPServer(("0.0.0.0", int(cfg["listen"])), make_handler(cfg, check=check))
    except OSError as e:
        log("not started: port %s is in use (already running?): %s" % (cfg["listen"], e))
        raise SystemExit(1)
    log("listening on port %s, printer on %s" % (cfg["listen"], cfg["port"]))
    threading.Thread(target=check.loop, name="printer-check", daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
