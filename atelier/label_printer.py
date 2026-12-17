"""USB label printer support (Y813BT and similar 4x6 thermal printers).

The printer shows up on Home Assistant OS as a standard USB printer device
(/dev/usb/lp0). Labels are sent as TSPL commands, the language most of these
4x6 direct-thermal printers speak. Phase 1 only prints a test label.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.request

DEFAULT_DEVICE = "/dev/usb/lp0"
WRITE_TIMEOUT_S = 15


class PrinterError(Exception):
    """retry=True: waiting can fix it (computer or printer off); the print queue keeps the label."""

    def __init__(self, msg, retry=False):
        super().__init__(msg)
        self.retry = retry


def _clean(text):
    """TSPL strings are double-quoted; keep labels ASCII-safe."""
    table = str.maketrans({"ă": "a", "â": "a", "î": "i", "ș": "s", "ş": "s", "ț": "t", "ţ": "t",
                           "Ă": "A", "Â": "A", "Î": "I", "Ș": "S", "Ş": "S", "Ț": "T", "Ţ": "T",
                           '"': "'"})
    return str(text).translate(table).encode("ascii", "replace").decode("ascii")


def test_label(width_mm=100, height_mm=150, gap_mm=2, when=None):
    """TSPL program for one 100x150 mm (4x6") test label at 203 dpi."""
    when = when or time.strftime("%Y-%m-%d %H:%M")
    lines = [
        "SIZE %d mm,%d mm" % (width_mm, height_mm),
        "GAP %d mm,0 mm" % gap_mm,
        "DIRECTION 1",
        "REFERENCE 0,0",
        "DENSITY 8",
        "SPEED 4",
        "CLS",
        "BOX 20,20,780,1180,4",
        'TEXT 60,70,"5",0,1,1,"ATELIER"',
        'TEXT 60,170,"4",0,1,1,"%s"' % _clean("Test label"),
        'TEXT 60,240,"3",0,1,1,"%s"' % _clean("Printed from Home Assistant"),
        'TEXT 60,290,"3",0,1,1,"%s"' % _clean(when),
        "BAR 60,360,680,4",
        'TEXT 60,400,"3",0,1,1,"%s"' % _clean("If this label is centred and sharp,"),
        'TEXT 60,440,"3",0,1,1,"%s"' % _clean("eMAG AWB labels (A6) will print fine."),
        'BARCODE 60,540,"128",140,1,0,3,3,"ATELIER-TEST"',
        'QRCODE 560,900,L,6,A,0,"atelier test"',
        "PRINT 1,1",
    ]
    return ("\r\n".join(lines) + "\r\n").encode("ascii")


LABEL_W_DOTS = 800   # 100 mm at 203 dpi
LABEL_H_DOTS = 1200  # 150 mm at 203 dpi


def parse_pbm(data):
    """Binary PBM (P4) -> (width, height, packed rows; 1 bit = black)."""
    if not data.startswith(b"P4"):
        raise PrinterError("Unexpected image format from the PDF converter.")
    tokens, i = [], 2
    while len(tokens) < 2:
        while data[i:i + 1].isspace():
            i += 1
        if data[i:i + 1] == b"#":
            while data[i:i + 1] not in (b"\n", b""):
                i += 1
            continue
        j = i
        while not data[j:j + 1].isspace():
            j += 1
        tokens.append(int(data[i:j]))
        i = j
    i += 1  # single whitespace after the height
    w, h = tokens
    row = (w + 7) // 8
    pixels = data[i:i + row * h]
    if len(pixels) < row * h:
        raise PrinterError("Truncated image from the PDF converter.")
    return w, h, pixels


def bitmap_label(w, h, pixels, width_mm=100, height_mm=150, gap_mm=2):
    """TSPL label with one full bitmap. TSPL BITMAP draws 0 bits as black, so PBM bits are inverted."""
    row = (w + 7) // 8
    if w > LABEL_W_DOTS or h > LABEL_H_DOTS:
        raise PrinterError("Label image is %dx%d dots, larger than the 4x6 label." % (w, h))
    x = ((LABEL_W_DOTS - w) // 2) // 8 * 8
    y = (LABEL_H_DOTS - h) // 2
    inverted = bytes(b ^ 0xFF for b in pixels)
    head = "\r\n".join([
        "SIZE %d mm,%d mm" % (width_mm, height_mm),
        "GAP %d mm,0 mm" % gap_mm,
        "DIRECTION 1",
        "REFERENCE 0,0",
        "DENSITY 8",
        "SPEED 4",
        "CLS",
        "BITMAP %d,%d,%d,%d,0," % (x, y, row, h),
    ]).encode("ascii")
    return head + inverted + b"\r\nPRINT 1,1\r\n"


def pdf_to_label(pdf, pdftoppm="pdftoppm"):
    """Render page 1 of a PDF (e.g. an eMAG A6 AWB) to fit the 4x6 label, as TSPL."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "in.pdf")
        with open(src, "wb") as f:
            f.write(pdf)
        out = os.path.join(tmp, "page")
        # fit inside 800x1200 dots keeping the aspect ratio (A6 ends up ~800x1131)
        cmd = [pdftoppm, "-f", "1", "-l", "1", "-mono", "-singlefile",
               "-scale-to-x", str(LABEL_W_DOTS), "-scale-to-y", "-1", src, out]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        except FileNotFoundError:
            raise PrinterError("PDF converter (pdftoppm) is missing - update the Atelier app.")
        except subprocess.CalledProcessError as e:
            raise PrinterError("Could not read the label PDF: %s" % e.stderr.decode("utf-8", "replace")[:200])
        with open(out + ".pbm", "rb") as f:
            w, h, px = parse_pbm(f.read())
        if h > LABEL_H_DOTS:  # unusually tall page: fit to height instead
            cmd[cmd.index("-scale-to-x") + 1] = "-1"
            cmd[cmd.index("-scale-to-y") + 1] = str(LABEL_H_DOTS)
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
            with open(out + ".pbm", "rb") as f:
                w, h, px = parse_pbm(f.read())
    return bitmap_label(w, h, px)


def sample_pdf():
    """A small A6 PDF (like an AWB) to test the PDF -> label path end to end."""
    w, h = 298, 420  # A6 in points
    content = "\n".join([
        "4 w 14 14 270 392 re S",
        "0 g 24 330 60 60 re f",
        "BT /F1 26 Tf 100 360 Td (ATELIER) Tj ET",
        "BT /F1 14 Tf 100 338 Td (PDF label test) Tj ET",
        "BT /F1 11 Tf 30 290 Td (The black square must be black,) Tj ET",
        "BT /F1 11 Tf 30 274 Td (text on white. Then eMAG AWBs) Tj ET",
        "BT /F1 11 Tf 30 258 Td (will print correctly.) Tj ET",
    ] + ["%d 40 %d 160 re f" % (30 + i * 9, 3 if i % 3 else 5) for i in range(26)])
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>" % (w, h),
        "<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += ("%d 0 obj\n%s\nendobj\n" % (n, body)).encode("latin-1")
    xref = len(out)
    out += ("xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)).encode()
    for off in offsets:
        out += ("%010d 00000 n \n" % off).encode()
    out += ("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)).encode()
    return out


def is_relay(device):
    """A printer on another computer, reached through the Atelier print relay (pc-print-relay/)."""
    return str(device or "").lower().startswith(("http://", "https://"))


def _relay_call(device, path, data=None, key="", timeout=WRITE_TIMEOUT_S, urlopen=urllib.request.urlopen):
    req = urllib.request.Request(device.rstrip("/") + path, data=data, method="POST" if data is not None else "GET",
                                 headers={"X-Atelier-Key": key or "", "Content-Type": "application/octet-stream"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read() or b"{}").get("error")
        except Exception:
            msg = None
        if e.code == 401:
            raise PrinterError("The print relay refused the key: check printer_key in the Atelier configuration.")
        raise PrinterError(msg or "The print relay answered HTTP %d." % e.code, retry=e.code >= 500)
    except (urllib.error.URLError, OSError) as e:
        raise PrinterError("The computer with the printer is not reachable at %s (is it on and awake, with the "
                           "Atelier print relay running?): %s" % (device, getattr(e, "reason", e)), retry=True)


def status(device=DEFAULT_DEVICE, key=""):
    if is_relay(device):
        try:
            r = _relay_call(device, "/status", key=key, timeout=4) or {}
            printer = str(r.get("printer") or "ready")   # an older relay does not check the printer
            return {"device": device, "relay": True, "connected": True, "writable": True,
                    "printer": printer, "printer_ready": printer == "ready", "checked": r.get("checked")}
        except PrinterError as e:
            return {"device": device, "relay": True, "connected": False, "writable": False, "error": str(e)}
    exists = os.path.exists(device)
    return {
        "device": device,
        "connected": exists,
        "writable": exists and os.access(device, os.W_OK),
    }


class Blips:
    """The Bluetooth printer often misses a single check (a one-minute drop) and answers again at the
    next one. For the light, a printer counts as not connected only after MISSES checks in a row fail;
    the first failed check keeps it green with a note. Checks are told apart by their "checked" time."""
    MISSES = 2

    def __init__(self):
        self.failed = []          # "checked" times of the failed checks in a row

    def steady(self, st):
        st = dict(st or {})
        if not (st.get("relay") and st.get("connected")) or st.get("printer_ready", True):
            self.failed = []
            return st
        key = st.get("checked")
        if key not in self.failed:
            self.failed.append(key)
        if len(self.failed) < self.MISSES:
            st["printer_ready"] = True
            st["blip"] = st.get("printer")
        return st


def light(st, computer_on=None):
    """The Printer light in the Atelier sidebar.
    st: status() of the printer; computer_on: what Home Assistant says about the computer with the
    print relay (True / False / None = not set up or unknown).
    green ok: the relay answers and the printer is ready (USB: the printer is there);
    red error: the computer is on but the printer is not connected, or the relay does not answer;
    grey idle: the computer is off or asleep."""
    st = st or {}
    if not st.get("relay"):
        if st.get("connected"):
            return {"state": "ok", "detail": "USB printer connected"}
        return {"state": "error", "label": "not found", "detail": "No USB printer on the Home Assistant box"}
    if st.get("connected"):
        if st.get("printer_ready", True):
            if st.get("blip"):
                return {"state": "ok", "detail": "Computer on, print relay running; the printer missed its last "
                                                 "check (a short Bluetooth drop) - it turns red only if it misses "
                                                 "the next one too"}
            return {"state": "ok", "detail": "Computer on, print relay running, printer ready"}
        return {"state": "error", "label": "not connected",
                "detail": "The computer is on but the printer does not answer: %s" % st.get("printer")}
    if computer_on:
        return {"state": "error", "label": "relay stopped",
                "detail": "The computer is on but the print relay does not answer (its watchdog starts it again "
                          "within 5 minutes): %s" % (st.get("error") or "")}
    return {"state": "idle", "label": "PC off",
            "detail": "The computer with the printer is off or asleep. Labels wait and print when it is back."}


def send(data, device=DEFAULT_DEVICE, timeout=WRITE_TIMEOUT_S, key=""):
    """Write raw bytes to the printer. Raises PrinterError with a readable reason."""
    if is_relay(device):
        res = _relay_call(device, "/print", data=bytes(data), key=key, timeout=timeout + 15)
        if not res.get("ok"):
            raise PrinterError(res.get("error") or "The print relay did not print the label.")
        return len(data)
    if not os.path.exists(device):
        raise PrinterError("Printer not found at %s. Is it plugged into the Home Assistant box and "
                           "switched on? (The app needs a restart after plugging it in.)" % device, retry=True)
    result = {}

    def worker():
        try:
            fd = os.open(device, os.O_WRONLY | getattr(os, "O_BINARY", 0))
            try:
                view = memoryview(data)
                while view:
                    n = os.write(fd, view)
                    view = view[n:]
            finally:
                os.close(fd)
            result["ok"] = True
        except OSError as e:
            result["error"] = e

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise PrinterError("The printer did not accept the data within %d s (out of labels, lid open, "
                           "or switched off?)" % timeout, retry=True)
    if "error" in result:
        e = result["error"]
        if getattr(e, "errno", None) in (1, 13):
            raise PrinterError("No permission to use %s - update the Atelier app so it gets access to "
                               "the printer." % device)
        raise PrinterError("Printer error: %s" % e)
    return len(data)
