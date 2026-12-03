"""Tests for the USB label printer support. A temp file stands in for /dev/usb/lp0."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import label_printer  # noqa: E402


class LabelPrinterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dev = os.path.join(self.tmp, "lp0")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_test_label_is_tspl_for_4x6(self):
        data = label_printer.test_label(when="2026-12-03 12:00").decode("ascii")
        self.assertTrue(data.startswith("SIZE 100 mm,150 mm\r\n"))
        self.assertIn("GAP 2 mm,0 mm", data)
        self.assertIn('BARCODE 60,540,"128"', data)
        self.assertIn("2026-12-03 12:00", data)
        self.assertTrue(data.endswith("PRINT 1,1\r\n"))
        self.assertEqual(data.count("\r\n"), len(data.splitlines()))

    def test_clean_strips_romanian_diacritics_and_quotes(self):
        self.assertEqual(label_printer._clean('Lampă "lună" ţ'), "Lampa 'luna' t")

    def test_send_writes_bytes(self):
        open(self.dev, "wb").close()
        n = label_printer.send(b"PRINT 1,1\r\n", self.dev)
        self.assertEqual(n, 11)
        with open(self.dev, "rb") as f:
            self.assertEqual(f.read(), b"PRINT 1,1\r\n")
        self.assertEqual(label_printer.status(self.dev),
                         {"device": self.dev, "connected": True, "writable": True})

    def test_missing_printer_is_explained(self):
        with self.assertRaises(label_printer.PrinterError) as cm:
            label_printer.send(b"x", self.dev)
        self.assertIn("not found", str(cm.exception))
        self.assertFalse(label_printer.status(self.dev)["connected"])


if __name__ == "__main__":
    unittest.main()
