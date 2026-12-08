"""StartCo invoices: the invoice body, one invoice per order, eMAG attachment, the connection light.
No network: StartCo and eMAG are faked."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import emag_awb  # noqa: E402
import startco  # noqa: E402
from test_emag_awb import FakeClient, FakeSync, atelier, cod_order  # noqa: E402
from test_emag_sync import FakeNotifier, MemStore  # noqa: E402

NOW = 1765190000.0
INVOICE = {"id": 501, "series": "F-AV-2026", "number": 12, "total": 126.99, "currency": "RON",
           "shareUrl": "https://example.test/invoice-payment/abc", "downloadUrl": "https://example.test/old.pdf"}


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeStartco:
    """urlopen stand-in: answers by (method, path); `fail` = exception or (HTTP code, body)."""

    def __init__(self):
        self.requests = []
        self.fail = None

    def __call__(self, req, timeout=None):
        path = req.full_url.replace(startco.BASE, "")
        body = json.loads(req.data) if req.data else None
        self.requests.append((req.get_method(), path, body, dict(req.header_items())))
        if self.fail is not None:
            f, self.fail = self.fail, None
            if isinstance(f, tuple):
                raise urllib.error.HTTPError(req.full_url, f[0], "err", {}, io.BytesIO(json.dumps(f[1]).encode()))
            raise f
        if req.get_method() == "POST" and path == "/developer/invoice":
            return FakeResp(json.dumps(INVOICE).encode())
        if path.startswith("/developer/invoice/"):
            return FakeResp(json.dumps(dict(INVOICE, downloadUrl="https://example.test/fresh.pdf")).encode())
        if path == "/developer/series":
            return FakeResp(json.dumps([{"id": 1, "series": "F-AV-2026", "type": "invoice"},
                                        {"id": 2, "series": "CH", "type": "receipt"}]).encode())
        return FakeResp(b"{}")

    def posts(self):
        return [r for r in self.requests if r[0] == "POST"]


class InvoiceBodyTests(unittest.TestCase):
    def test_individual_ro(self):
        o = cod_order(customer={"name": "Ion Popescu", "billing_name": "Ion Popescu", "billing_street": "Str. Lunga 1",
                                "billing_city": "Cluj-Napoca", "billing_suburb": "Cluj", "billing_country": "RO",
                                "legal_entity": 0, "email": "x@example.test"})
        b = startco.build_invoice(o, "ro", {"series": "F-AV-2026"}, "2026-12-08")
        self.assertEqual((b["series"], b["currency"], b["dateEmitted"], b["dateDue"]),
                         ("F-AV-2026", "RON", "2026-12-08", "2026-12-08"))
        self.assertEqual(b["client"]["type"], "personal")
        self.assertEqual(b["client"]["identifier"], startco.NO_ID)
        self.assertEqual(b["client"]["country"], "RO")
        self.assertEqual([p["name"] for p in b["products"]], ["Lampa", "Transport", "Voucher eMAG"])
        for p in b["products"]:
            self.assertEqual((p["tva"], p["um"], p["risky"]), (0, "BUC", False))
        total = round(sum(p["price"] * p["qty"] for p in b["products"]), 2)
        self.assertEqual(total, emag_awb.estimate_cod(o)[0])     # invoice = what the buyer pays
        self.assertEqual(b["orderReference"], "eMAG 777")

    def test_company_and_currencies(self):
        o = cod_order(customer={"legal_entity": 1, "code": "RO123456", "company": "Firma SRL",
                                "registration_number": "J12/1/2020", "billing_street": "Str. 1", "billing_city": "Sofia",
                                "billing_country": "BG"})
        b = startco.build_invoice(o, "bg", {"series": "F"}, "2026-12-08")
        self.assertEqual(b["client"]["type"], "business")
        self.assertEqual(b["client"]["identifier"], "RO123456")
        self.assertEqual(b["client"]["name"], "Firma SRL")
        self.assertEqual(b["currency"], "EUR")
        self.assertEqual(startco.build_invoice(o, "hu", {"series": "F"}, "x")["currency"], "HUF")

    def test_no_products_is_refused(self):
        with self.assertRaises(startco.StartcoError):
            startco.build_invoice(cod_order(products=[], shipping_tax=0, vouchers=[]), "ro", {"series": "F"}, "x")


class InvoicesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.emag = FakeClient(cod_order())
        self.store = MemStore(atelier())
        self.store.data["settings"]["invoicing"] = {"auto": True, "series": "F-AV-2026", "upload": True}
        self.labels = emag_awb.Labels({"ro": FakeSync(self.emag, self.tmp)}, self.store,
                                      lambda data, what='', force=False: None, lambda pdf: pdf)
        self.http = FakeStartco()
        self.client = startco.Client("key-1", urlopen=self.http, clock=lambda: NOW)
        self.notes = FakeNotifier()
        self.inv = startco.Invoices(self.client, self.store, self.labels, self.notes,
                                    today=lambda: "2026-12-08", clock=lambda: NOW)
        self.labels.invoices = self.inv

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def invoice(self):
        return self.store.data["orders"][0]["emag"].get("invoice")

    def test_label_issues_and_attaches_the_invoice(self):
        res = self.labels.create(777, 0.6, 1, 126.99)
        self.assertTrue(res["invoice"]["ok"], res["invoice"])
        self.assertIn("F-AV-2026 12", res["invoice"]["text"])
        self.assertIn("attached to eMAG", res["invoice"]["text"])
        method, path, body, headers = self.http.posts()[0]
        self.assertEqual(path, "/developer/invoice")
        self.assertEqual(headers.get("Authorization"), "key-1")
        self.assertEqual(body["series"], "F-AV-2026")
        att = [c for c in self.emag.calls if c[0] == "/order/attachments/save"][0][1]
        self.assertEqual(att["data"][0]["url"], "https://example.test/fresh.pdf")   # fresh link, not the old one
        self.assertEqual((att["data"][0]["order_id"], att["data"][0]["type"]), (777, 1))
        inv = self.invoice()
        self.assertEqual((inv["id"], inv["number"], inv["uploaded"]), (501, 12, int(NOW)))

    def test_never_two_invoices(self):
        self.inv.issue(777, "ro")
        with self.assertRaises(startco.StartcoError):
            self.inv.issue(777, "ro", force=True)
        self.assertEqual(len([p for p in self.http.posts() if p[1] == "/developer/invoice"]), 1)

    def test_refused_invoice_can_be_issued_again(self):
        self.http.fail = (400, {"error": "Bad Request", "message": "series not found", "code": "INVALID_REQUEST_DATA"})
        with self.assertRaises(startco.StartcoError) as cm:
            self.inv.issue(777, "ro")
        self.assertIn("series not found", str(cm.exception))
        self.assertIsNone(self.invoice())               # nothing created: no marker left
        self.assertEqual(self.inv.issue(777, "ro")["invoice"]["id"], 501)

    def test_no_answer_is_not_repeated_without_force(self):
        self.http.fail = TimeoutError("timed out")
        with self.assertRaises(startco.StartcoError):
            self.inv.issue(777, "ro")
        self.assertIn("started", self.invoice())
        with self.assertRaises(startco.StartcoError) as cm:
            self.inv.issue(777, "ro")
        self.assertIn("got no answer", str(cm.exception))
        self.assertEqual(self.inv.issue(777, "ro", force=True)["invoice"]["number"], 12)

    def test_label_is_made_even_when_the_invoice_fails(self):
        self.http.fail = (400, {"error": "Seria nu exista", "code": "SERIES_NOT_FOUND"})
        res = self.labels.create(777, 0.6, 1, 126.99)
        self.assertTrue(res["ok"])
        self.assertFalse(res["invoice"]["ok"])
        self.assertIn("Invoice not issued", self.notes.titles())

    def test_off_or_without_series(self):
        self.store.data["settings"]["invoicing"]["auto"] = False
        self.assertNotIn("invoice", self.labels.create(777, 0.6, 1, 126.99))
        self.store.data["settings"]["invoicing"] = {"auto": True}
        self.store.data["orders"][0]["emag"].pop("awb", None)
        with self.assertRaises(startco.StartcoError):
            self.inv.issue(777, "ro")

    def test_attach_failure_keeps_the_invoice(self):
        orig = self.emag.call

        def call(path, payload=None, method="POST"):
            if path == "/order/attachments/save":
                raise emag_awb.EmagError("eMAG error on /order/attachments/save: bad url")
            return orig(path, payload, method)
        self.emag.call = call
        res = self.inv.for_label(777, "ro", cod_order())
        self.assertTrue(res["ok"])
        self.assertIn("not attached to eMAG", res["text"])
        self.assertEqual(self.invoice()["id"], 501)
        self.assertNotIn("uploaded", self.invoice())
        self.assertIn("Invoice not attached to eMAG", self.notes.titles())


class ConnectionTests(unittest.TestCase):
    def test_light(self):
        http = FakeStartco()
        c = startco.Client("k", urlopen=http, clock=lambda: NOW)
        self.assertEqual(c.connection()["state"], "starting")
        self.assertEqual([s["series"] for s in c.series()], ["F-AV-2026"])
        self.assertEqual(c.connection()["state"], "ok")
        http.fail = (401, {"error": "Unauthorized"})
        with self.assertRaises(startco.StartcoError):
            c.series()
        self.assertEqual(c.connection()["state"], "error")
        http.fail = (400, {"error": "bad"})          # answered: StartCo is reachable
        with self.assertRaises(startco.StartcoError):
            c.call("POST", "/developer/invoice", {})
        self.assertEqual(c.connection()["state"], "ok")

    def test_not_set_up(self):
        c = startco.Client("")
        self.assertEqual(c.connection()["state"], "off")
        with self.assertRaises(startco.StartcoError):
            c.series()


if __name__ == "__main__":
    unittest.main()
