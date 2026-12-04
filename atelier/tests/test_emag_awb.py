"""Tests for eMAG shipping labels (AWB) and the PDF -> label bitmap path. No network."""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import emag_awb  # noqa: E402
import emag_sync  # noqa: E402
import label_printer  # noqa: E402
from test_emag_sync import MemStore, FakeNotifier  # noqa: E402


def cod_order(**extra):
    o = {
        "id": 777, "status": 2, "payment_mode_id": 1, "shipping_tax": 15.99,
        "details": {"locker_id": "", "locker_name": ""},
        "customer": {"name": "Ion Popescu", "shipping_contact": "Ion Popescu", "shipping_phone": "0722000000",
                     "shipping_locality_id": "8801", "shipping_street": "Str. Lunga 1",
                     "shipping_city": "Cluj-Napoca", "shipping_postal_code": "400000", "legal_entity": 0},
        "products": [
            {"status": 1, "quantity": 2, "sale_price": 50, "vat": "0.21", "name": "Lampa"},
            {"status": 0, "quantity": 1, "sale_price": 99, "vat": "0.21", "name": "Removed"},
        ],
        "vouchers": [{"sale_price": -8.26, "sale_price_vat": -1.74}],
    }
    o.update(extra)
    return o


SHIPPING = {"addressId": "A1", "senderName": "Atelier", "senderPhone": "0700000000", "courierAccountId": 55}


class FakeClient:
    def __init__(self, order):
        self.order = order
        self.calls = []
        self.save_result = [{"reservation_id": 31, "awb": [{"emag_id": 9001, "awb_number": "4EMG1234"}]}]
        self.pdf = b"%PDF-1.4 fake"

    def call(self, path, payload=None, method="POST"):
        self.calls.append((path, payload))
        if path == "/order/read":
            return [json.loads(json.dumps(self.order))]
        if path == "/awb/save":
            return self.save_result
        if path == "/addresses/read":
            return getattr(self, "addresses", [])
        if path == "/awb/read":
            return [{"awb": [{"emag_id": 9002, "awb_number": "4EMG9"}]}]
        return []

    def get_raw(self, path, params):
        self.calls.append((path, params))
        return self.pdf


class FakeSync:
    def __init__(self, client, tmp):
        self.client = client
        self.state = {"orders": {}, "rmas": {}, "unlinked": {}}
        self.saved = 0

    def _save_state(self):
        self.saved += 1


def atelier(shipping=SHIPPING):
    return {"settings": {"shipping": dict(shipping)}, "orders": [
        {"id": "x1", "status": "In Progress", "items": [], "emag": {"id": 777, "status": 2}}]}


class AwbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.client = FakeClient(cod_order())
        self.store = MemStore(atelier())
        self.sync = FakeSync(self.client, self.tmp)
        self.printed = []
        self.labels = emag_awb.Labels({"ro": self.sync}, self.store, lambda data, what='', force=False: self.printed.append(data),
                                      lambda pdf: b"TSPL:" + pdf)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_estimate_cod_includes_shipping_and_vouchers_not_removed_lines(self):
        cod, parts = emag_awb.estimate_cod(cod_order())
        self.assertEqual(cod, 126.99)  # 2 x 60.50 + 15.99 - 10.00
        self.assertEqual([p[0] for p in parts], ["Products", "Shipping", "Vouchers"])
        self.assertEqual(emag_awb.estimate_cod(cod_order(payment_mode_id=3))[0], 0.0)

    def test_preview_lists_problems(self):
        p = self.labels.preview(777)
        self.assertEqual(p["problems"], [])
        self.assertEqual(p["city"], "Cluj-Napoca")
        self.assertEqual(p["items"], [{"name": "Lampa", "quantity": 2}])
        self.assertIsNone(p["existing"])
        self.store.data["settings"]["shipping"] = {}
        p = self.labels.preview(777)
        self.assertEqual(len(p["problems"]), 2)

    def test_payload(self):
        order = cod_order(details={"locker_id": "L-9", "locker_name": "easybox Mall"})
        pl = emag_awb.build_payload(order, SHIPPING, 0.62, 1, 127)
        self.assertEqual(pl["order_id"], "777")
        self.assertEqual(pl["sender"]["address_id"], "A1")
        self.assertEqual(pl["receiver"]["locality_id"], 8801)
        self.assertEqual(pl["receiver"]["phone1"], "0722000000")
        self.assertEqual((pl["parcel_number"], pl["envelope_number"], pl["is_oversize"]), (1, 0, 0))
        self.assertEqual((pl["weight"], pl["cod"], pl["currency"]), (0.62, 127.0, "RON"))
        self.assertEqual(pl["locker_id"], "L-9")
        self.assertEqual(pl["receiver"]["zipcode"], "400000")
        no_zip = cod_order()
        no_zip["customer"]["shipping_postal_code"] = ""
        self.assertNotIn("zipcode", emag_awb.receiver(no_zip))   # empty: not sent (eMAG wants 1+ characters)
        self.assertEqual(pl["courier_account_id"], 55)
        self.assertNotIn("dropoff_locker", pl)

    def test_enforced_courier_wins(self):
        order = cod_order(enforced_vendor_courier_accounts=[{"account_id": 66}])
        self.assertEqual(emag_awb.build_payload(order, SHIPPING, 1, 1, 0)["courier_account_id"], 66)

    def test_find_awb_ids(self):
        self.assertEqual(emag_awb.find_awb_ids(self.client.save_result),
                         {"reservation_id": 31, "emag_id": 9001, "awb_number": "4EMG1234"})
        self.assertEqual(emag_awb.find_awb_ids({"reservation_id": 5}), {"reservation_id": 5})

    def test_create_prints_and_remembers(self):
        self.store.data["orders"][0]["status"] = "Pending"
        res = self.labels.create(777, 0.62, 1, 127)
        self.assertTrue(res["ok"])
        self.assertTrue(res["printed"])
        self.assertEqual(self.printed, [b"TSPL:%PDF-1.4 fake"])
        save = [c for c in self.client.calls if c[0] == "/awb/save"][0][1]
        self.assertEqual(list(save), ["data"])  # one AWB under data
        self.assertEqual(save["data"]["cod"], 127.0)
        pdf_call = [c for c in self.client.calls if c[0] == "/awb/read_pdf"][0]
        self.assertEqual(pdf_call[1], {"emag_id": 9001, "awb_format": "A6"})
        self.assertEqual(self.store.data["orders"][0]["emag"]["awb"]["number"], "4EMG1234")
        self.assertEqual(self.store.data["orders"][0]["status"], "In Progress")   # label made = being prepared
        self.assertEqual(self.sync.state["orders"]["777"]["awb"], [{"emag_id": 9001}])
        # never a second AWB for the same order
        with self.assertRaises(emag_sync.EmagError):
            self.labels.create(777, 0.62, 1, 127)
        self.assertEqual(len([c for c in self.client.calls if c[0] == "/awb/save"]), 1)
        # reprint downloads and prints again without creating
        self.assertTrue(self.labels.reprint(777)["printed"])
        self.assertEqual(len(self.printed), 2)

    def test_new_order_is_acknowledged_before_the_awb(self):
        self.client.order["status"] = 1
        self.store.data["orders"][0].update({"status": "Pending", "emag": {"id": 777, "status": 1}})
        self.assertTrue(self.labels.preview(777)["acknowledge"])
        self.assertTrue(self.labels.create(777, 0.62, 1, 127)["ok"])
        paths = [c[0] for c in self.client.calls]
        self.assertLess(paths.index("/order/acknowledge/777"), paths.index("/awb/save"))
        self.assertEqual(self.store.data["orders"][0]["status"], "In Progress")
        self.assertEqual(self.store.data["orders"][0]["emag"]["status"], 2)
        self.assertTrue(self.sync.state["orders"]["777"]["ack_tried"])   # the sync does not ask again

    def test_acknowledged_order_is_not_acknowledged_again(self):
        self.assertFalse(self.labels.preview(777)["acknowledge"])
        self.labels.create(777, 0.62, 1, 127)
        self.assertFalse([c for c in self.client.calls if c[0].startswith("/order/acknowledge")])

    def test_sender_gets_locality_and_street_from_the_pickup_address(self):
        self.store.data["settings"]["shipping"] = dict(SHIPPING, senderLocalityId="", senderStreet="")
        self.client.addresses = [{"address_id": "B2", "address_type_id": 1, "locality_id": 1, "address": "x"},
                                 {"address_id": "A1", "address_type_id": 2, "locality_id": 4242,
                                  "address": "Strada Test 1", "zipcode": "700000"}]
        self.labels.create(777, 0.62, 1, 127)
        sender = [c for c in self.client.calls if c[0] == "/awb/save"][0][1]["data"]["sender"]
        self.assertEqual((sender["locality_id"], sender["street"], sender["zipcode"], sender["address_id"]),
                         (4242, "Strada Test 1", "700000", "A1"))

    def test_redacted_hides_the_customer(self):
        pl = emag_awb.build_payload(cod_order(), SHIPPING, 0.62, 1, 127)
        r = emag_awb.redacted(pl)["receiver"]
        self.assertNotIn(pl["receiver"]["phone1"], json.dumps(r))
        self.assertEqual(r["locality_id"], pl["receiver"]["locality_id"])

    def test_reservation_only_answer_reads_the_awb(self):
        self.client.save_result = [{"reservation_id": 31}]
        res = self.labels.create(777, 1, 1, 127)
        self.assertEqual(res["awb"]["emag_id"], 9002)

    def test_print_failure_keeps_the_awb(self):
        def broken(*_):
            raise label_printer.PrinterError("Printer not found")
        self.labels.printer_send = broken
        res = self.labels.create(777, 1, 1, 127)
        self.assertTrue(res["ok"])
        self.assertFalse(res["printed"])
        self.assertIn("Printer not found", res["print_error"])
        self.assertIn("awb", self.store.data["orders"][0]["emag"])

    def test_finalized_order_cannot_get_a_second_label(self):
        self.client.order["status"] = 4
        p = self.labels.preview(777)
        self.assertTrue(any("already finalized" in x for x in p["problems"]))
        with self.assertRaises(emag_sync.EmagError):
            self.labels.create(777, 1, 1, 127)
        self.assertFalse([c for c in self.client.calls if c[0] == "/awb/save"])

    def test_problems_block_creation(self):
        self.store.data["settings"]["shipping"] = {}
        with self.assertRaises(emag_sync.EmagError):
            self.labels.create(777, 1, 1, 127)
        self.assertFalse([c for c in self.client.calls if c[0] == "/awb/save"])

    def test_other_country_uses_its_own_api_currency_and_settings(self):
        hu_client = FakeClient(cod_order(id=777))
        hu_sync = FakeSync(hu_client, self.tmp)
        labels = emag_awb.Labels({"ro": self.sync, "hu": hu_sync}, self.store, lambda data, what='', force=False: self.printed.append(data),
                                 lambda pdf: b"TSPL:" + pdf)
        # RO order 777 already has a label; HU order 777 is a different order
        self.labels.create(777, 1, 1, 127)
        self.store.data["orders"].append({"id": "h1", "status": "In Progress", "items": [],
                                          "emag": {"id": 777, "status": 2, "country": "hu"}})
        p = labels.preview(777, "hu")
        self.assertEqual((p["country"], p["currency"]), ("hu", "HUF"))
        self.assertIn("Pick your pickup address for eMAG HU in Settings > Shipping labels.", p["problems"])
        self.assertIsNone(p["existing"])
        with self.assertRaises(emag_sync.EmagError):
            labels.create(777, 1, 1, 15000, country="hu")
        self.store.data["settings"]["shipping"]["countries"] = {"hu": {"addressId": "H9", "courierAccountId": 77}}
        res = labels.create(777, 1, 1, 15000, country="hu")
        self.assertTrue(res["ok"])
        save = [c for c in hu_client.calls if c[0] == "/awb/save"][0][1]["data"]
        self.assertEqual((save["currency"], save["cod"], save["courier_account_id"], save["sender"]["address_id"]),
                         ("HUF", 15000.0, 77, "H9"))
        self.assertEqual(save["sender"]["name"], "Atelier")  # shared sender details
        self.assertEqual(self.store.data["orders"][1]["emag"]["awb"]["emag_id"], 9001)
        self.assertEqual(hu_sync.state["orders"]["777"]["awb"], [{"emag_id": 9001}])
        self.assertEqual(len([c for c in self.client.calls if c[0] == "/awb/save"]), 1)  # RO untouched
        with self.assertRaises(emag_sync.EmagError):
            labels.preview(777, "bg")  # BG not enabled

    def test_shipping_for(self):
        sh = {"senderName": "A", "addressId": "R1", "courierAccountId": 5,
              "countries": {"bg": {"addressId": "B1", "courierAccountId": None}}}
        self.assertEqual(emag_awb.shipping_for(sh, "ro"), {"senderName": "A", "addressId": "R1", "courierAccountId": 5})
        self.assertEqual(emag_awb.shipping_for(sh, "bg"), {"senderName": "A", "addressId": "B1"})
        self.assertEqual(emag_awb.shipping_for(sh, "hu"), {"senderName": "A"})


class BitmapTests(unittest.TestCase):
    def test_parse_pbm_and_bitmap_label(self):
        # 16x2 image: first row all black, second row all white
        pbm = b"P4\n# comment\n16 2\n" + bytes([0xFF, 0xFF, 0x00, 0x00])
        w, h, px = label_printer.parse_pbm(pbm)
        self.assertEqual((w, h, px), (16, 2, bytes([0xFF, 0xFF, 0x00, 0x00])))
        out = label_printer.bitmap_label(w, h, px)
        self.assertIn(b"BITMAP 392,599,2,2,0,", out)
        start = out.index(b"BITMAP 392,599,2,2,0,") + len(b"BITMAP 392,599,2,2,0,")
        self.assertEqual(out[start:start + 4], bytes([0x00, 0x00, 0xFF, 0xFF]))  # TSPL: 0 = black
        self.assertTrue(out.endswith(b"\r\nPRINT 1,1\r\n"))

    def test_too_large_is_refused(self):
        with self.assertRaises(label_printer.PrinterError):
            label_printer.bitmap_label(808, 10, bytes(101 * 10))

    def test_sample_pdf_is_a_pdf(self):
        pdf = label_printer.sample_pdf()
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        self.assertIn(b"/MediaBox [0 0 298 420]", pdf)

    @unittest.skipUnless(shutil.which("pdftoppm"), "pdftoppm not installed here (it is in the add-on image)")
    def test_pdf_to_label(self):
        out = label_printer.pdf_to_label(label_printer.sample_pdf())
        self.assertIn(b"BITMAP 0,36,100,1128,0,", out)
        # the text block (between the square and the stripes, inside the border) must have ink:
        # without fonts installed only the border bytes are dark (~460), with fonts ~1600
        start = out.index(b"BITMAP 0,36,100,1128,0,") + len(b"BITMAP 0,36,100,1128,0,")
        px = out[start:start + 100 * 1128]
        dark = sum(1 for r in range(330, 560) for c in range(30, 99) if px[r * 100 + c] != 0xFF)
        self.assertGreater(dark, 1000, "label text did not render - are fonts installed?")



class WeightTests(unittest.TestCase):
    DATA = {
        "settings": {"shipping": {}},
        "inventory": [{"id": "tl", "name": "Tea light", "qty": 40, "weight": 12},
                      {"id": "led", "name": "LED", "qty": 5}],
        "products": [
            {"name": "Lamp", "materialWeight": 180, "packagingWeight": 60, "materials": [{"invId": "tl", "qty": 1}]},
            {"name": "Ore", "materialWeight": 95.5, "packagingWeight": 90, "materials": [{"invId": "tl", "qty": 1}]},
            {"name": "LED lamp", "materialWeight": 150, "materials": [{"invId": "led", "qty": 1}]},
        ],
    }

    def test_material_plus_inventory_plus_one_box(self):
        o = {"items": [{"product": "Lamp", "quantity": 2}, {"product": "Ore", "quantity": 1}]}
        w = emag_awb.parcel_weight(self.DATA, o)
        # 2 x (180 + 12) + (95.5 + 12) + the heavier box (90)
        self.assertEqual(w["grams"], 582)
        self.assertEqual(w["kg"], 0.59)                     # rounded up to 10 g
        self.assertEqual(w["parts"], ["456 g material", "3× Tea light 36 g", "box 90 g"])
        self.assertEqual(w["missing"], [])

    def test_defaults_and_missing_weights_are_reported(self):
        w = emag_awb.parcel_weight(self.DATA, {"items": [{"product": "LED lamp", "quantity": 1},
                                                        {"product": "Unknown thing", "quantity": 1}]})
        self.assertEqual(w["grams"], 150 + 200)            # no packaging weight: default box
        self.assertIn("box (default) 200 g", w["parts"])
        self.assertEqual(w["missing"], ["LED: weight per unit", "Unknown thing (not an Atelier product)"])
        data = dict(self.DATA, settings={"shipping": {"boxWeight": 120}})
        self.assertEqual(emag_awb.parcel_weight(data, {"items": [{"product": "LED lamp"}]})["grams"], 270)
        self.assertIsNone(emag_awb.parcel_weight(self.DATA, {"items": [{"product": "Unknown thing"}]}))
        self.assertIsNone(emag_awb.parcel_weight(self.DATA, None))

    def test_tiny_parcel_is_at_least_100_g(self):
        data = {"products": [{"name": "Pin", "materialWeight": 3, "packagingWeight": 5}]}
        self.assertEqual(emag_awb.parcel_weight(data, {"items": [{"product": "Pin"}]})["kg"], 0.1)


class RefusingClient(FakeClient):
    """/awb/save refuses the order id when it is sent in the wrong format."""
    def __init__(self, order, wants=str, message="ERROR: Order id doesn't exist."):
        super().__init__(order)
        self.wants, self.message = wants, message

    def call(self, path, payload=None, method="POST"):
        if path == "/awb/save" and not isinstance(emag_awb.awb_in(payload)["order_id"], self.wants):
            self.calls.append((path, payload))
            raise emag_sync.EmagError("eMAG error on /awb/save: " + self.message)
        return super().call(path, payload, method)


class RequestGuardTests(unittest.TestCase):
    """Safeguards added after the 'Order id doesn't exist' AWB failures (eMAG wants ids as text)."""

    def labels(self, client):
        self.store = MemStore(atelier())
        return emag_awb.Labels({"ro": FakeSync(client, None)}, self.store, lambda *a, **k: None, lambda pdf: pdf)

    def saves(self, client):
        return [emag_awb.awb_in(c[1])["order_id"] for c in client.calls if c[0] == "/awb/save"]

    def test_ids_are_sent_as_text(self):
        self.assertEqual(emag_awb.emag_id(148717039), "148717039")
        self.assertEqual(emag_awb.emag_id("148717039"), "148717039")
        self.assertEqual(emag_awb.emag_id(777.0), "777")
        self.assertEqual(emag_awb.emag_id("L-9"), "L-9")
        order = cod_order(details={"locker_id": 12345})
        pl = emag_awb.build_payload(order, dict(SHIPPING, addressId=678), 1, 1, 0)
        for value in (pl["order_id"], pl["locker_id"], pl["sender"]["address_id"]):
            self.assertIsInstance(value, str)

    def test_request_shape_matches_the_contract(self):
        """Field names and types of /awb/save. Change awb_request_shape.json only on purpose, after
        eMAG accepted the new shape."""
        order = cod_order(details={"locker_id": "L-9", "locker_name": "x"})
        shipping = dict(SHIPPING, senderLocalityId=4242, senderStreet="x", senderZip="700000")
        got = emag_awb.shape(emag_awb.save_attempts(emag_awb.build_payload(order, shipping, 0.62, 1, 127))[0][1])
        with open(os.path.join(HERE, "awb_request_shape.json"), encoding="utf-8") as f:
            self.assertEqual(got, json.load(f))

    def test_accepted_first_time_no_retry(self):
        client = RefusingClient(cod_order(), wants=str)
        self.assertTrue(self.labels(client).create(777, 1, 1, 0, do_print=False)["ok"])
        self.assertEqual(self.saves(client), ["777"])

    def test_id_variants(self):
        self.assertEqual(emag_awb.id_variants(584844540), ["584844540", 584844540, "'584844540'"])
        self.assertEqual(emag_awb.id_variants("'584844540'"), ["584844540", 584844540, "'584844540'"])
        self.assertEqual(emag_awb.quoted_id("'1'"), "'1'")
        # the request body carries the apostrophes inside the JSON string
        body = json.dumps({"data": [{"order_id": emag_awb.quoted_id(584844540)}]})
        self.assertIn('"order_id": "\'584844540\'"', body)

    def test_refused_id_is_retried_in_the_other_formats(self):
        client = RefusingClient(cod_order(), wants=int)
        res = self.labels(client).create(777, 1, 1, 0, do_print=False)
        self.assertTrue(res["ok"])
        self.assertEqual(self.saves(client), ["777", 777])

    def test_envelopes_are_tried_in_order(self):
        client = FakeClient(cod_order())
        seen = []

        def call(path, payload=None, method="POST"):
            if path == "/awb/save":
                seen.append(payload)
                if not isinstance(payload.get("data"), list):
                    raise emag_sync.EmagError("eMAG error on /awb/save: ERROR: Order id doesn't exist.")
            return FakeClient.call(client, path, payload, method)
        client.call = call
        self.assertTrue(self.labels(client).create(777, 1, 1, 0, do_print=False)["ok"])
        self.assertEqual(len(seen), 7)                                  # 3 + 3 refused, then the list
        self.assertIsInstance(seen[0]["data"], dict)                     # one AWB under data first
        self.assertEqual(seen[0]["data"]["order_id"], "777")
        self.assertNotIn("data", seen[3])                                # then without a wrapper
        self.assertEqual(seen[3]["order_id"], "777")
        self.assertEqual(seen[6]["data"][0]["order_id"], "777")          # then the list

    def test_apostrophes_are_the_third_try(self):
        client = FakeClient(cod_order())
        seen = []

        def call(path, payload=None, method="POST"):
            if path == "/awb/save":
                oid = emag_awb.awb_in(payload)["order_id"]
                seen.append(oid)
                if oid != "'777'":
                    raise emag_sync.EmagError("eMAG error on /awb/save: ERROR: Order id doesn't exist.")
            return FakeClient.call(client, path, payload, method)
        client.call = call
        self.assertTrue(self.labels(client).create(777, 1, 1, 0, do_print=False)["ok"])
        self.assertEqual(seen, ["777", 777, "'777'"])

    def test_retry_gives_up_after_every_format_and_lists_them(self):
        client = RefusingClient(cod_order(), wants=bytes)     # refuses every format
        with self.assertRaises(emag_sync.EmagError) as cm:
            self.labels(client).create(777, 1, 1, 0, do_print=False)
        self.assertEqual(len(self.saves(client)), 9)
        msg = str(cm.exception)
        for what in ("text between apostrophes", "id as text", "as a number", "one AWB under data",
                     "no data wrapper", "a list under data", "Last eMAG calls"):
            self.assertIn(what, msg)

    def test_other_refusals_are_not_retried(self):
        client = RefusingClient(cod_order(), wants=bytes, message="ERROR: weight is required")
        with self.assertRaises(emag_sync.EmagError):
            self.labels(client).create(777, 1, 1, 0, do_print=False)
        self.assertEqual(len(self.saves(client)), 1)

    def test_recent_calls_are_kept_without_personal_data(self):
        emag_sync.CALLS.clear()
        emag_sync.record_call("ro", "/order/read", {"id": 1}, True, [{"customer": {"name": "X"}}])
        self.assertEqual(emag_sync.recent_calls(), [])      # routine reads only when they fail
        payload = emag_awb.build_payload(cod_order(), SHIPPING, 1, 1, 0)
        emag_sync.record_call("ro", "/awb/save", {"data": [payload]}, False, "Order id doesn't exist")
        last = emag_sync.recent_calls()[0]
        text = json.dumps(last)
        for secret in ("Ion Popescu", "0722000000", "Str. Lunga 1", "0700000000"):
            self.assertNotIn(secret, text)
        req = last["request"]["data"][0]
        self.assertEqual(req["order_id"], "777")              # ids and types stay visible
        self.assertEqual(req["receiver"]["name"], "<str, 11 chars>")
        self.assertEqual((last["path"], last["ok"], last["country"]), ("/awb/save", False, "ro"))
        for i in range(30):
            emag_sync.record_call("ro", "/order/acknowledge/%d" % i, None, True, None)
        self.assertEqual(len(emag_sync.recent_calls()), emag_sync.CALLS_MAX)
        emag_sync.CALLS.clear()

    def test_client_records_its_calls(self):
        emag_sync.CALLS.clear()

        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        answers = [b'{"isError": true, "messages": ["ERROR: Order id does not exist."]}']
        client = emag_sync.EmagClient("u", "p", "bg", urlopen=lambda req, timeout: Resp(answers.pop(0)),
                                      min_interval=0)
        with self.assertRaises(emag_sync.EmagError):
            client.call("/awb/save", {"data": [{"order_id": "1"}]})
        last = emag_sync.recent_calls()[0]
        self.assertEqual((last["country"], last["ok"]), ("bg", False))
        self.assertIn("does not exist", last["answer"])
        emag_sync.CALLS.clear()


if __name__ == "__main__":
    unittest.main()
