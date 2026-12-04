"""Print PDF files on the Atelier label printer from this computer.

Right-click a PDF > Send to > Atelier label printer (install.ps1 adds that entry), or:

    pythonw atelier_print_file.py label.pdf [more.pdf ...]

Each page becomes one 4x6 label: turned to fit if it is landscape, scaled to the label and
made black and white (no greys, so barcodes stay sharp). The label goes through the running
print relay (so it never collides with a label from Atelier); if the relay is not running it
is written to the printer's COM port directly. Problems are shown in a message box.
Needs pypdfium2 (install.ps1 installs it).
"""
import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import atelier_print_relay as relay  # noqa: E402

LABEL_W, LABEL_H = 800, 1200     # 100 x 150 mm at 203 dpi
THRESHOLD = 160                  # grey level below which a dot prints black
TITLE = "Atelier label printer"


def fit(page_w, page_h, label_w=LABEL_W, label_h=LABEL_H):
    """(scale, rotate) that fits a page of page_w x page_h points on the label, as large as possible.
    A landscape page is turned 90 degrees when that makes it bigger."""
    upright = min(label_w / page_w, label_h / page_h)
    turned = min(label_w / page_h, label_h / page_w)
    if page_w > page_h and turned > upright:
        return turned, 90
    return upright, 0


def to_bits(gray, width, height, stride, threshold=THRESHOLD):
    """8-bit grey rows -> packed rows for TSPL BITMAP (bit 1 = white, 0 = black)."""
    row = (width + 7) // 8
    out = bytearray(b"\xff" * (row * height))
    for y in range(height):
        line = gray[y * stride:y * stride + width]
        base = y * row
        for x, v in enumerate(line):
            if v < threshold:
                out[base + (x >> 3)] &= ~(0x80 >> (x & 7)) & 0xFF
    return bytes(out)


def tspl(width, height, bits, label_w=LABEL_W, label_h=LABEL_H):
    """One TSPL label with the bitmap centred (same commands Atelier uses)."""
    row = (width + 7) // 8
    x = ((label_w - width) // 2) // 8 * 8
    y = (label_h - height) // 2
    head = "\r\n".join(["SIZE 100 mm,150 mm", "GAP 2 mm,0 mm", "DIRECTION 1", "REFERENCE 0,0",
                        "DENSITY 8", "SPEED 4", "CLS", "BITMAP %d,%d,%d,%d,0," % (x, y, row, height)])
    return head.encode("ascii") + bits + b"\r\nPRINT 1,1\r\n"


def pdf_labels(path):
    """TSPL labels, one per page of the PDF."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        raise RuntimeError("The PDF reader is missing. Run install.ps1 of the print relay again.")
    pdf = pdfium.PdfDocument(path)
    try:
        for i in range(len(pdf)):
            page = pdf[i]
            w, h = page.get_size()
            scale, rotate = fit(w, h)
            bmp = page.render(scale=scale, rotation=rotate, grayscale=True)
            width, height = min(bmp.width, LABEL_W), min(bmp.height, LABEL_H)
            yield tspl(width, height, to_bits(bytes(bmp.buffer), width, height, bmp.stride))
    finally:
        pdf.close()


def send(label, cfg):
    """Through the running relay; straight to the COM port when the relay is not running."""
    req = urllib.request.Request("http://127.0.0.1:%d/print" % int(cfg.get("listen", 8732)), data=label,
                                 headers={"X-Atelier-Key": str(cfg["key"]),
                                          "Content-Type": "application/octet-stream"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            r.read()
        return
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except Exception:
            msg = None
        raise RuntimeError(msg or "The print relay refused the label (HTTP %d)." % e.code)
    except urllib.error.URLError:
        pass                                            # relay not running
    try:
        relay.write_port(cfg["port"], label)
    except OSError as e:
        raise RuntimeError("The printer on %s is not reachable (off, out of Bluetooth range or not "
                           "paired): %s" % (cfg["port"], e.strerror or e))


def message(text, error=True):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)
    except Exception:
        print(text)


def main(paths):
    if not paths:
        message("Pick one or more PDF files, then Send to > Atelier label printer.", error=False)
        return 1
    try:
        cfg = relay.load_config()
    except (OSError, ValueError, SystemExit):
        message("The print relay is not set up on this computer. Run install.ps1 first.")
        return 1
    printed, problems = 0, []
    for path in paths:
        name = os.path.basename(path)
        if not path.lower().endswith(".pdf"):
            problems.append("%s: only PDF files can be printed." % name)
            continue
        try:
            for label in pdf_labels(path):
                send(label, cfg)
                printed += 1
            relay.log("printed %s from this computer" % name)
        except Exception as e:                          # any problem: say which file and why
            problems.append("%s: %s" % (name, e))
            relay.log("could not print %s: %s" % (name, e))
    if problems:
        message(("Printed %d label(s).\n\n" % printed if printed else "") + "\n".join(problems))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
