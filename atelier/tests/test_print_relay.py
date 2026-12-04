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


if __name__ == "__main__":
    unittest.main()
