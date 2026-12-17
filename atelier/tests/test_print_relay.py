"""Atelier printing through the Windows print relay (pc-print-relay/), end to end over HTTP.
A list stands in for the printer's COM port."""
import os
import socket
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "pc-print-relay"))
import label_printer  # noqa: E402
import atelier_print_relay as relay  # noqa: E402


class RelayTests(unittest.TestCase):
    def setUp(self):
        relay.log = lambda msg: None
        self.printed = []
        self.fail = None

        def writer(port, data):
            if self.fail:
                raise OSError(2, self.fail)
            self.printed.append((port, data))

        cfg = {"key": "k3y", "port": "COM9", "listen": 0}
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), relay.make_handler(cfg, writer))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_label_reaches_the_com_port(self):
        self.assertTrue(label_printer.is_relay(self.url))
        self.assertFalse(label_printer.is_relay("/dev/usb/lp0"))
        n = label_printer.send(b"SIZE 100 mm\r\nPRINT 1\r\n", self.url, key="k3y")
        self.assertEqual(n, 22)
        self.assertEqual(self.printed, [("COM9", b"SIZE 100 mm\r\nPRINT 1\r\n")])

    def test_status(self):
        st = label_printer.status(self.url, "k3y")
        self.assertEqual((st["connected"], st["relay"]), (True, True))
        st = label_printer.status(self.url, "wrong")
        self.assertFalse(st["connected"])
        self.assertIn("key", st["error"])

    def test_printer_check_in_status(self):
        check = relay.PrinterCheck("COM9", opener=lambda port: None, clock=lambda: 50.0)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), relay.make_handler({"key": "k3y", "port": "COM9"},
                                                                       lambda port, data: None, check))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = "http://127.0.0.1:%d" % srv.server_address[1]
        check.run_once()
        st = label_printer.status(url, "k3y")
        self.assertEqual((st["connected"], st["printer_ready"], st["checked"]), (True, True, 50.0))

        def off(port):
            raise OSError(5, "The semaphore timeout period has expired.")
        check.opener = off
        check.run_once()
        st = label_printer.status(url, "k3y")
        self.assertTrue(st["connected"])
        self.assertFalse(st["printer_ready"])
        self.assertIn("semaphore", st["printer"])

    def test_printer_check_skips_while_printing(self):
        calls = []
        check = relay.PrinterCheck("COM9", opener=calls.append)
        with relay._lock:
            check.run_once()
        self.assertEqual(calls, [])
        self.assertEqual(check.printer, "not checked yet")

    def test_a_print_updates_the_check(self):
        check = relay.PrinterCheck("COM9", opener=lambda port: None)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), relay.make_handler({"key": "k3y", "port": "COM9"},
                                                                       lambda port, data: None, check))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        label_printer.send(b"X", "http://127.0.0.1:%d" % srv.server_address[1], key="k3y")
        self.assertEqual(check.printer, "ready")

    def test_old_relay_status_counts_as_ready(self):
        st = label_printer.status(self.url, "k3y")
        self.assertTrue(st["printer_ready"])

    def test_wrong_key_prints_nothing(self):
        with self.assertRaises(label_printer.PrinterError) as e:
            label_printer.send(b"X", self.url, key="nope")
        self.assertIn("printer_key", str(e.exception))
        self.assertEqual(self.printed, [])

    def test_printer_off_is_explained(self):
        self.fail = "The semaphore timeout period has expired"
        with self.assertRaises(label_printer.PrinterError) as e:
            label_printer.send(b"X", self.url, key="k3y")
        self.assertIn("COM9", str(e.exception))
        self.assertIn("not reachable", str(e.exception))

    def test_computer_off_is_explained(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()                                       # nothing listens there
        with self.assertRaises(label_printer.PrinterError) as e:
            label_printer.send(b"X", "http://127.0.0.1:%d" % port, key="k3y", timeout=2)
        self.assertIn("not reachable", str(e.exception))

    def test_write_port_feeds_powershell(self):
        calls = []

        class R:
            returncode, stderr = 0, b""

        def run(cmd, **kw):
            calls.append((cmd, kw))
            return R()

        relay.write_port("COM3", b"PRINT 1", run=run)
        cmd, kw = calls[0]
        self.assertEqual(cmd[0], "powershell.exe")
        self.assertEqual(kw["input"], b"UFJJTlQgMQ==")          # the label, base64
        self.assertEqual(kw["env"]["ATELIER_PORT"], "COM3")
        R.returncode, R.stderr = 1, b"Exception calling Open: The port 'COM3' does not exist.\r\nAt line:1 char:2\r\n"
        with self.assertRaises(OSError) as e:
            relay.write_port("COM3", b"X", run=run)
        self.assertIn("does not exist", str(e.exception))


import atelier_print_file as pfile  # noqa: E402


class PrintFileTests(unittest.TestCase):
    """Send to > Atelier label printer: PDF pages to 4x6 labels."""

    def test_fit_keeps_portrait_pages_upright(self):
        scale, rot = pfile.fit(297.6, 419.5)            # A6 portrait, in points
        self.assertEqual(rot, 0)
        self.assertAlmostEqual(scale, min(800 / 297.6, 1200 / 419.5))

    def test_fit_turns_landscape_pages(self):
        scale, rot = pfile.fit(419.5, 297.6)            # A6 landscape
        self.assertEqual(rot, 90)
        self.assertLessEqual(297.6 * scale, 800.01)
        self.assertLessEqual(419.5 * scale, 1200.01)
        self.assertEqual(pfile.fit(1000, 990)[1], 90 if 800 / 990 > 800 / 1000 else 0)

    def test_to_bits_black_is_zero(self):
        gray = bytes([0, 255, 100, 200, 0, 0, 0, 0, 255, 0, 0, 0])   # 9 px, stride 12
        bits = pfile.to_bits(gray, 9, 1, 12)
        # pixel by pixel: 0 black, 255 white, 100 black, 200 white, 0 black x4, then 255 white
        expected_first = 0b01010000          # bits for px0..7 = b w b w b b b b -> 0 1 0 1 0 0 0 0
        self.assertEqual(bits[0], expected_first)
        self.assertEqual(bits[1], 0xFF)      # px8 white, padding white
        self.assertEqual(len(pfile.to_bits(bytes(16 * 3), 10, 3, 16)), 2 * 3)

    def test_tspl_is_centred_like_atelier(self):
        bits = bytes(100 * 10)
        out = pfile.tspl(800, 10, bits)
        self.assertEqual(out, label_printer.bitmap_label(800, 10, bytes(b ^ 0xFF for b in bits)))

    def test_send_falls_back_to_the_com_port_when_the_relay_is_off(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        wrote = []
        old = relay.write_port
        relay.write_port = lambda port, data: wrote.append((port, data))
        try:
            pfile.send(b"LABEL", {"key": "k", "port": "COM7", "listen": free})
        finally:
            relay.write_port = old
        self.assertEqual(wrote, [("COM7", b"LABEL")])

    def test_only_pdfs(self):
        shown = []
        old = (pfile.message, relay.load_config)
        pfile.message = lambda text, error=True: shown.append(text)
        relay.load_config = lambda: {"key": "k", "port": "COM7", "listen": 1}
        try:
            self.assertEqual(pfile.main(["photo.jpg"]), 1)
        finally:
            pfile.message, relay.load_config = old
        self.assertIn("only PDF files", shown[0])



class LightTests(unittest.TestCase):
    def test_states(self):
        light = label_printer.light
        relay_ok = {"relay": True, "connected": True, "printer_ready": True}
        self.assertEqual(light(relay_ok)["state"], "ok")
        bad = light({"relay": True, "connected": True, "printer_ready": False, "printer": "not reachable"})
        self.assertEqual((bad["state"], bad["label"]), ("error", "not connected"))
        down = {"relay": True, "connected": False, "error": "timed out"}
        self.assertEqual(light(down, True)["label"], "relay stopped")
        self.assertEqual(light(down, True)["state"], "error")
        self.assertEqual(light(down, False)["state"], "idle")
        self.assertEqual(light(down, None)["state"], "idle")       # no computer entity set
        self.assertEqual(light({"connected": True})["state"], "ok")  # USB
        self.assertEqual(light({"connected": False})["state"], "error")

    def test_one_missed_check_stays_green(self):
        b = label_printer.Blips()
        light = label_printer.light
        ok = {"relay": True, "connected": True, "printer_ready": True, "checked": 1}
        miss = lambda t: {"relay": True, "connected": True, "printer_ready": False, "printer": "not reachable",
                          "checked": t}
        self.assertEqual(light(b.steady(ok))["state"], "ok")
        first = light(b.steady(miss(2)))
        self.assertEqual(first["state"], "ok")
        self.assertIn("missed its last check", first["detail"])
        self.assertEqual(light(b.steady(miss(2)))["state"], "ok")        # same check asked again
        self.assertEqual(light(b.steady(miss(3)))["label"], "not connected")
        self.assertEqual(light(b.steady(miss(3)))["label"], "not connected")
        self.assertEqual(light(b.steady(dict(ok, checked=4)))["state"], "ok")
        self.assertEqual(light(b.steady(miss(5)))["state"], "ok")        # a new single drop starts over

    def test_relay_down_is_not_delayed(self):
        b = label_printer.Blips()
        down = {"relay": True, "connected": False, "error": "timed out"}
        self.assertEqual(label_printer.light(b.steady(down), True)["label"], "relay stopped")


if __name__ == "__main__":
    unittest.main()
