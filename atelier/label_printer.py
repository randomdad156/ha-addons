"""USB label printer support (Y813BT and similar 4x6 thermal printers).

The printer shows up on Home Assistant OS as a standard USB printer device
(/dev/usb/lp0). Labels are sent as TSPL commands, the language most of these
4x6 direct-thermal printers speak. Phase 1 only prints a test label.
"""
import os
import threading
import time

DEFAULT_DEVICE = "/dev/usb/lp0"
WRITE_TIMEOUT_S = 15


class PrinterError(Exception):
    pass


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


def status(device=DEFAULT_DEVICE):
    exists = os.path.exists(device)
    return {
        "device": device,
        "connected": exists,
        "writable": exists and os.access(device, os.W_OK),
    }


def send(data, device=DEFAULT_DEVICE, timeout=WRITE_TIMEOUT_S):
    """Write raw bytes to the printer. Raises PrinterError with a readable reason."""
    if not os.path.exists(device):
        raise PrinterError("Printer not found at %s. Is it plugged into the Home Assistant box and "
                           "switched on? (The app needs a restart after plugging it in.)" % device)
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
                           "or switched off?)" % timeout)
    if "error" in result:
        e = result["error"]
        if getattr(e, "errno", None) in (1, 13):
            raise PrinterError("No permission to use %s - update the Atelier app so it gets access to "
                               "the printer." % device)
        raise PrinterError("Printer error: %s" % e)
    return len(data)
