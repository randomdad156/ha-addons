"""Tests for the eMAG sync and the revision-checked server. Run from the repo root:

    python -m unittest discover -s atelier/tests -v

No network: eMAG and Home Assistant are faked.
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import emag_sync  # noqa: E402

NOW = 1764770000.0  # fixed clock


class FakeClient:
    def __init__(self):
        self.orders = []
        self.rmas = []
        self.awbs = {}
        self.calls = []
        self.fail = None

    def read_all(self, path, filters=None, **kw):
        self.calls.append((path, filters))
        if self.fail:
            raise emag_sync.EmagError(self.fail)
        if path == "/order/read":
            return json.loads(json.dumps(self.orders))
        if path == "/rma/read":
            return json.loads(json.dumps(self.rmas))
        if path == "/product_offer/read":
            return json.loads(json.dumps(getattr(self, "offers", [])))
        return []

    def call(self, path, payload=None, method="POST"):
        self.calls.append((path, payload))
        if path == "/order/read":
            pool = self.lookup if getattr(self, "lookup", None) is not None else self.orders
            return [json.loads(json.dumps(o)) for o in pool if str(o["id"]) == str((payload or {}).get("id"))]
        if path == "/awb/read":
            return self.awbs.get(json.dumps(payload, sort_keys=True), [])
        return []


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, title, message, tag=None):
        self.sent.append((title, message, tag))

    def titles(self):
        return [t for t, _, _ in self.sent]


class MemStore:
    def __init__(self, data):
        self.data = data
        self.writes = 0

    def read(self):
        return self.data

    def mutate(self, fn):
        if not isinstance(self.data, dict):
            return False
        if fn(self.data):
            self.data["_rev"] = int(self.data.get("_rev") or 0) + 1
            self.writes += 1
            return True
        return False


def atelier_data():
    return {
        "settings": {"lowStockThreshold": 5},
        "platforms": [{"name": "Emag 21", "cut": 21}, {"name": "OLX", "cut": 0}],
        "products": [
            {"code": "LAMP1", "name": "Moon lamp", "tiers": {"Emag": "Emag 21"},
             "materials": [{"invId": "tl", "qty": 2}]},
            {"code": "VASE", "name": "Spiral vase", "emagPartNumber": "SV-01", "materials": []},
        ],
        "inventory": [{"id": "tl", "name": "Tea light", "qty": 7, "price": 1}],
        "orders": [],
    }


def emag_order(oid, status=1, products=None, **extra):
    o = {
        "id": oid, "status": status, "type": 3, "payment_mode_id": 1, "date": "2026-12-03 10:15:00",
        "customer": {"name": "Ion Popescu", "shipping_city": "Cluj-Napoca", "shipping_contact": "Ion Popescu"},
        "products": products if products is not None else [
            {"id": 1, "product_id": 11, "ext_part_number": "LAMP1", "part_number": "LAMP1", "status": 1,
             "quantity": 2, "sale_price": 50.0, "vat": "0.21", "name": "Lampa luna"},
        ],
    }
    o.update(extra)
    return o


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.client = FakeClient()
        self.store = MemStore(atelier_data())
        self.notes = FakeNotifier()
        self.clock = [NOW]
        self.opts = {"poll_minutes": 5}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self):
        return emag_sync.Sync(self.client, self.store, self.notes, self.opts,
                              os.path.join(self.tmp, "state.json"), clock=lambda: self.clock[0])

    def run_cycle(self, sync):
        self.assertTrue(sync.run_once(), sync.state.get("last_error"))
        self.clock[0] += 300

    def test_status_connection_light(self):
        sync = self.make()
        self.assertEqual(sync.status()["connection"]["state"], "starting")
        self.run_cycle(sync)
        self.assertEqual(sync.status()["connection"]["state"], "ok")
        self.client.fail = "eMAG is down"
        self.assertFalse(sync.run_once())
        self.assertEqual(sync.status()["connection"], {"state": "error", "detail": "eMAG: eMAG is down"})

    def test_first_run_records_baseline_without_importing(self):
        self.client.orders = [emag_order(100), emag_order(101, status=4)]
        s = self.make()
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"], [])
        self.assertEqual(set(s.state["orders"]), {"100", "101"})
        self.assertEqual(self.notes.titles(), ["eMAG sync connected"])
        # the filter is sent as a top-level key, not wrapped in data
        path, filters = self.client.calls[0]
        self.assertEqual(path, "/order/read")
        self.assertIn("modifiedAfter", filters)

    def test_new_order_is_imported_with_inventory_and_notification(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(200)]
        self.run_cycle(s)
        orders = self.store.data["orders"]
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertEqual(o["platform"], "Emag 21")
        self.assertEqual(o["status"], "Pending")
        self.assertEqual(o["orderDate"], "2026-12-03")
        self.assertEqual(o["emag"], {"id": 200, "status": 1, "country": "ro"})
        self.assertEqual(o["items"], [{"product": "Moon lamp", "quantity": 2, "itemSellPrice": 60.5,
                                       "emagKey": "lamp1"}])
        self.assertIn("eMAG #200", o["notes"])
        self.assertIn("Cluj-Napoca", o["notes"])
        # 2 lamps x 2 tea lights: 7 -> 3, crossing the threshold of 5
        self.assertEqual(self.store.data["inventory"][0]["qty"], 3)
        titles = self.notes.titles()
        self.assertIn("New eMAG order #200", titles)
        self.assertIn("Low stock: Tea light", titles)
        new = [m for t, m, _ in self.notes.sent if t == "New eMAG order #200"][0]
        self.assertIn("2x Moon lamp", new)
        self.assertIn("Total 121.00", new)

    def test_new_order_keeps_the_phone(self):
        s = self.make()
        self.run_cycle(s)
        o = emag_order(210)
        o["customer"].update({"shipping_phone": "0700000001", "billing_phone": "0700000002"})
        self.client.orders = [o]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["phone"], "0700000001")

    def test_phone_filled_on_orders_imported_before(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(211), emag_order(212)]
        self.run_cycle(s)
        self.assertEqual([x.get("phone") for x in self.store.data["orders"]], ["", ""])
        self.store.data["orders"][1]["status"] = "Delivered"     # finished: left alone
        for x in self.client.orders:
            x["customer"]["phone_1"] = "0700000003"
        # 211 comes back in the poll window; 212 is only reachable by a direct read
        self.client.lookup = [dict(self.client.orders[1])]
        self.client.orders = [self.client.orders[0]]
        self.run_cycle(s)
        self.assertEqual([x.get("phone") for x in self.store.data["orders"]], ["0700000003", ""])
        reads = [c for c in self.client.calls if c[0] == "/order/read" and isinstance(c[1], dict) and "id" in c[1]]
        self.run_cycle(s)                                         # not asked again
        self.assertEqual(len([c for c in self.client.calls if c[0] == "/order/read"
                              and isinstance(c[1], dict) and "id" in c[1]]), len(reads))

    def test_order_seen_twice_is_imported_once(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(201)]
        self.run_cycle(s)
        self.run_cycle(s)
        self.assertEqual(len(self.store.data["orders"]), 1)
        self.assertEqual(self.notes.titles().count("New eMAG order #201"), 1)

    def test_match_by_emag_part_number_and_unlinked_products(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(202, products=[
            {"product_id": 12, "ext_part_number": "SV-01", "status": 1, "quantity": 1, "sale_price": 40,
             "vat": 0, "name": "Vaza"},
            {"product_id": 13, "ext_part_number": "XYZ 9", "status": 1, "quantity": 1, "sale_price": 10,
             "name": "Mystery item"},
            {"product_id": 14, "ext_part_number": "GONE", "status": 0, "quantity": 1, "sale_price": 10,
             "name": "Removed line"},
        ])]
        self.run_cycle(s)
        items = self.store.data["orders"][0]["items"]
        self.assertEqual([i["product"] for i in items], ["Spiral vase", "Mystery item"])
        self.assertEqual(items[1]["emagKey"], "xyz9")
        st = s.status(self.store.data)
        self.assertEqual([u["key"] for u in st["unlinked"]], ["xyz9"])
        # once a product carries that eMAG part number it disappears from the list
        self.store.data["products"][0]["emagPartNumber"] = "XYZ 9"
        self.assertEqual(s.status(self.store.data)["unlinked"], [])

    def test_status_changes_follow_emag_and_never_go_backwards(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(300)]
        self.run_cycle(s)
        self.client.orders = [emag_order(300, status=2)]
        self.run_cycle(s)
        # acknowledged on eMAG (by hand here, auto_acknowledge is off): In Progress
        self.assertEqual(self.store.data["orders"][0]["status"], "In Progress")
        # finalized (invoice / AWB) is still before the hand-over: In Progress, not Shipped
        self.client.orders = [emag_order(300, status=4)]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["status"], "In Progress")
        # Shipped by hand stays Shipped when eMAG says Prepared (3 -> In Progress)
        self.store.data["orders"][0]["status"] = "Shipped"
        self.client.orders = [emag_order(300, status=3)]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["status"], "Shipped")
        # user marks it Delivered by hand; eMAG then says Finalized again: keep Delivered
        self.store.data["orders"][0]["status"] = "Delivered"
        self.client.orders = [emag_order(300, status=4)]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["status"], "Delivered")
        self.assertIn("eMAG order finalized", self.notes.titles())

    def test_cancellation_notifies_and_marks_cancelled(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(301, payment_mode_id=3)]
        self.run_cycle(s)
        self.client.orders = [emag_order(301, status=0, payment_mode_id=3, reason_cancellation=2)]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["status"], "Cancelled")
        msg = [m for t, m, _ in self.notes.sent if t == "eMAG order cancelled"][0]
        self.assertIn("cancelled by the customer", msg)
        self.assertIn("refunds the customer", msg)

    def test_order_already_cancelled_when_first_seen_is_not_imported(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(302, status=0)]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"], [])

    def test_auto_acknowledge(self):
        self.opts["auto_acknowledge"] = True
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(303)]
        self.run_cycle(s)
        # acknowledged right away, so the order skips Pending
        self.assertEqual(self.store.data["orders"][0]["status"], "In Progress")
        self.run_cycle(s)
        acks = [c for c in self.client.calls if c[0].startswith("/order/acknowledge/")]
        self.assertEqual(acks, [("/order/acknowledge/303", None)])

    def test_awb_delivery_updates_status(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(400)]
        self.run_cycle(s)
        self.client.orders = [emag_order(400, status=4, awb=[{"emag_id": 9001, "awb_number": "X1"}])]
        ref = json.dumps({"emag_id": 9001}, sort_keys=True)
        self.client.awbs[ref] = [{"status": [{"code": 2, "name": "In tranzit"}],
                                  "courier": [{"courier_name": "Sameday"}]}]
        self.run_cycle(s)
        self.assertIn("eMAG shipping update", self.notes.titles())
        self.client.awbs[ref] = [{"status": [{"code": 5, "name": "Livrat"}]}]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["status"], "Delivered")
        self.assertIn("eMAG order delivered", self.notes.titles())
        n_calls = len(self.client.calls)
        self.run_cycle(s)  # delivered orders are no longer polled
        self.assertFalse([c for c in self.client.calls[n_calls:] if c[0] == "/awb/read"])

    def test_not_delivered_text_is_not_delivered(self):
        self.assertFalse(emag_sync.DELIVERED_RE.search("Nelivrat - destinatar absent"))
        self.assertTrue(emag_sync.DELIVERED_RE.search("Livrat"))
        self.assertTrue(emag_sync.DELIVERED_RE.search("Colet livrat la destinatar"))

    def test_returns_and_refunds(self):
        s = self.make()
        self.client.rmas = [{"emag_id": 1, "order_id": 999, "request_status": 7, "return_type": 3}]
        self.run_cycle(s)  # baseline: old return, no notification
        self.client.orders = [emag_order(500)]
        self.run_cycle(s)
        rma = {"emag_id": 2, "order_id": 500, "request_status": 2, "return_type": 3,
               "observations": "Nu se potriveste",
               "products": [{"quantity": 1, "product_name": "Lampa luna", "refund_value": "60.50"}]}
        self.client.rmas = [rma]
        self.run_cycle(s)
        self.assertIn("New eMAG return request", self.notes.titles())
        rma["request_status"] = 6
        self.run_cycle(s)
        self.assertIn("eMAG return: Received", self.notes.titles())
        rma["request_status"] = 7
        self.run_cycle(s)
        msg = [m for t, m, _ in self.notes.sent if t == "eMAG refund finalized"][0]
        self.assertIn("60.50 refunded", msg)
        self.assertEqual(self.store.data["orders"][0]["status"], "Returned")
        self.assertEqual(self.notes.titles().count("New eMAG return request"), 1)

    def test_return_is_kept_on_the_order(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(510)]
        self.run_cycle(s)
        rma = {"emag_id": 9000001, "order_id": 510, "request_status": 1, "return_type": 3, "date": "2026-12-11 10:00:00",
               "customer_name": "Someone", "customer_phone": "0700000000",
               "products": [{"quantity": 1, "product_name": "Lampa luna", "refund_value": "32.94",
                             "return_reason": {"id": 4, "name": "Produsul nu corespunde descrierii"},
                             "observations": "Nu se aprinde"}],
               "awbs": [{"awb_number": "4EMGRT123"}]}
        self.client.rmas = [rma]
        self.run_cycle(s)
        self.assertNotIn("rma", self.store.data["orders"][0])       # still incomplete on the customer's side
        rma["request_status"] = 2
        self.run_cycle(s)
        rec = self.store.data["orders"][0]["rma"]
        self.assertEqual(rec["id"], 9000001)
        self.assertEqual(rec["statusText"], "New")
        self.assertEqual(rec["typeText"], "refund")
        self.assertEqual(rec["reason"], "Produsul nu corespunde descrierii")
        self.assertEqual(rec["note"], "Nu se aprinde")
        self.assertEqual(rec["refund"], 32.94)
        self.assertEqual(rec["awb"], "4EMGRT123")
        self.assertEqual(rec["date"], "2026-12-11")
        self.assertNotIn("Someone", json.dumps(rec))                 # no customer details copied
        msg = [m for t, m, _ in self.notes.sent if t == "New eMAG return request"][0]
        self.assertIn("Reason: Produsul nu corespunde descrierii", msg)
        writes = self.store.writes
        self.run_cycle(s)
        self.assertEqual(self.store.writes, writes)                  # nothing changed: nothing written
        rma["request_status"] = 6
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["rma"]["statusText"], "Received")

    def test_return_awb_read_from_its_reservation(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(520)]
        self.run_cycle(s)
        self.client.awbs[json.dumps({"reservation_id": 501}, sort_keys=True)] = [{"reservation_id": 501, "awb": [{"awb_number": "1ONBLR000000002"}]}]
        self.client.rmas = [{"emag_id": 9000002, "order_id": 520, "request_status": 3, "return_type": 3,
                             "awbs": [{"reservation_id": 501}], "products": [{"return_reason": 121}]}]
        self.run_cycle(s)
        self.assertEqual(self.store.data["orders"][0]["rma"]["awb"], "1ONBLR000000002")
        n = len([c for c in self.client.calls if c[0] == "/awb/read"])
        self.run_cycle(s)
        self.assertEqual(len([c for c in self.client.calls if c[0] == "/awb/read" and c[1] == {"reservation_id": 501}]), 1)
        self.assertEqual(self.store.data["orders"][0]["rma"]["awb"], "1ONBLR000000002")

    def test_reason_shapes(self):
        self.assertEqual(emag_sync.rma_reasons({"return_reason": 3}), ["reason code 3"])
        self.assertEqual(emag_sync.rma_reasons({"products": [{"return_reason": 121}]}),
                         ["Am gasit produsul la un pret mai bun, la un alt magazin"])
        self.assertEqual(emag_sync.rma_reasons({"products": [{"return_reason": "43"}]}),
                         ["Am primit alt produs decat cel comandat"])
        self.assertEqual(emag_sync.rma_reason_path({"products": [{"return_reason": 121}]}),
                         "Vreau sa returnez un produs functional › Am gasit produsul la un pret mai bun › La un alt magazin")
        self.assertEqual(emag_sync.rma_awb({"awbs": [{"reservation_id": 7, "awb": [{"awb_number": "1ONBLR000000001"}]}]}),
                         "1ONBLR000000001")
        self.assertEqual(emag_sync.rma_kept({"products": [{"retained_amount": "5.5"}, {"retained_amount": None}]}), 5.5)
        self.assertEqual(emag_sync.rma_reasons({"return_reason": "Defect"}), ["Defect"])
        self.assertEqual(emag_sync.rma_reasons({"products": [{"return_reason": "Defect"}, {"return_reason": "Defect"}]}),
                         ["Defect"])
        self.assertEqual(emag_sync.rma_reasons({"return_reason": 0}), [])
        self.assertEqual(emag_sync.rma_awb({"awbs": [{"reservation_id": 5}]}), "")

    def test_errors_notify_once_and_recover(self):
        s = self.make()
        self.client.fail = "eMAG refused the login (HTTP 401)."
        self.assertFalse(s.run_once())
        self.assertFalse(s.run_once())
        self.assertEqual(self.notes.titles(), ["eMAG sync problem"])
        self.assertFalse(s.state.get("initialized"))
        self.client.fail = None
        self.assertTrue(s.run_once())
        self.assertIn("eMAG sync working again", self.notes.titles())
        self.assertIsNone(s.state["last_error"])

    def test_emag_outage_notifies_once_after_a_while(self):
        s = self.make()
        self.assertTrue(s.run_once())
        before = len(self.notes.titles())
        for i, err in enumerate(["eMAG HTTP 502 on /order/read: <html>bad gateway</html>",
                                 "eMAG HTTP 504 on /order/read: <!DOCTYPE HTML>",
                                 "Unexpected error: TimeoutError('The read operation timed out')",
                                 "eMAG HTTP 502 on /order/read: { \"message\": \"upstream\" }"]):
            self.client.fail = err
            self.assertFalse(s.run_once())
            self.clock[0] += 300                               # 4 failures = 15 minutes: nothing yet
        self.assertEqual(len(self.notes.titles()), before)
        for _ in range(4):                                     # past 20 minutes: one notification
            self.client.fail = "eMAG HTTP 502 on /order/read: <html>x</html>"
            self.assertFalse(s.run_once())
            self.clock[0] += 300
        new = self.notes.titles()[before:]
        self.assertEqual(new, ["eMAG sync problem"])
        self.assertIn("on eMAG's side", self.notes.sent[-1][1])
        self.assertNotIn("<html>", self.notes.sent[-1][1])
        self.client.fail = None
        self.assertTrue(s.run_once())
        self.assertEqual(self.notes.titles()[-1], "eMAG sync working again")

    def test_short_emag_blip_says_nothing(self):
        s = self.make()
        self.assertTrue(s.run_once())
        before = len(self.notes.titles())
        self.client.fail = "eMAG HTTP 502 on /order/read: <html>x</html>"
        self.assertFalse(s.run_once())
        self.clock[0] += 300
        self.client.fail = None
        self.assertTrue(s.run_once())
        self.assertEqual(len(self.notes.titles()), before)     # no problem, so no "working again" either

    def test_problem_to_act_on_after_an_outage_still_notifies(self):
        s = self.make()
        self.assertTrue(s.run_once())
        before = len(self.notes.titles())
        self.client.fail = "eMAG HTTP 502 on /order/read: x"
        self.assertFalse(s.run_once())
        self.client.fail = "eMAG refused the call (HTTP 403): your IP is probably not whitelisted yet"
        self.assertFalse(s.run_once())
        self.assertFalse(s.run_once())
        self.assertEqual(self.notes.titles()[before:], ["eMAG sync problem"])
        self.assertIn("HTTP 403", self.notes.sent[-1][1])

    def test_state_survives_restart(self):
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(600)]
        self.run_cycle(s)
        s2 = self.make()
        self.run_cycle(s2)
        self.assertEqual(len(self.store.data["orders"]), 1)
        self.assertNotIn("eMAG sync connected", self.notes.titles()[1:])

    def test_no_atelier_data_yet(self):
        self.store = MemStore(None)
        s = self.make()
        self.run_cycle(s)
        self.client.orders = [emag_order(700)]
        self.run_cycle(s)
        msg = [m for t, m, _ in self.notes.sent if t == "New eMAG order #700"][0]
        self.assertIn("Not added to Atelier", msg)


class ClientTests(unittest.TestCase):
    def _client(self, responses):
        seen = []

        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=None):
            seen.append(req)
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return Resp(json.dumps(r).encode())

        return emag_sync.EmagClient("user", "pw", "ro", urlopen=fake_urlopen, min_interval=0), seen

    def test_pagination_and_auth_header(self):
        page1 = {"isError": False, "results": [{"id": i} for i in range(100)]}
        page2 = {"isError": False, "results": [{"id": 100}]}
        c, seen = self._client([page1, page2])
        res = c.read_all("/order/read", {"status": 1})
        self.assertEqual(len(res), 101)
        self.assertEqual(seen[0].full_url, "https://marketplace-api.emag.ro/api-3/order/read")
        self.assertTrue(seen[0].headers["Authorization"].startswith("Basic "))
        body = json.loads(seen[1].data)
        self.assertEqual(body, {"status": 1, "currentPage": 2, "itemsPerPage": 100})

    def test_is_error_raises(self):
        c, _ = self._client([{"isError": True, "messages": ["Invalid vendor ip"]}])
        with self.assertRaises(emag_sync.EmagError) as cm:
            c.call("/order/read", {})
        self.assertIn("Invalid vendor ip", str(cm.exception))

    def test_http_401_is_explained(self):
        err = urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)
        err.read = lambda *a: b""
        c, _ = self._client([err])
        with self.assertRaises(emag_sync.EmagError) as cm:
            c.call("/order/read", {})
        self.assertIn("whitelisted", str(cm.exception))


class NotifierTests(unittest.TestCase):
    def test_uses_notify_service_or_persistent_notification(self):
        reqs = []

        class Resp:
            def read(self):
                return b"[]"

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout=None):
            reqs.append(req)
            return Resp()

        emag_sync.Notifier("notify.mobile_app_s22", token="T", urlopen=fake).send("T1", "M1", "tag1")
        emag_sync.Notifier("", token="T", urlopen=fake).send("T2", "M2", "tag2")
        self.assertEqual(reqs[0].full_url, "http://supervisor/core/api/services/notify/mobile_app_s22")
        self.assertEqual(json.loads(reqs[0].data)["data"]["tag"], "tag1")
        self.assertEqual(json.loads(reqs[0].data)["data"]["priority"], "high")   # wakes an idle phone
        self.assertEqual(json.loads(reqs[0].data)["data"]["ttl"], 0)
        self.assertEqual(reqs[1].full_url,
                         "http://supervisor/core/api/services/persistent_notification/create")
        self.assertEqual(reqs[0].headers["Authorization"], "Bearer T")


class ServerTests(unittest.TestCase):
    """Starts server.py's handler on a free port against a temp data dir."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        index = os.path.join(cls.tmp, "index.html")
        with open(index, "w") as f:
            f.write("<html>app</html>")
        os.environ["ATELIER_DATA_DIR"] = cls.tmp
        os.environ["ATELIER_INDEX"] = index
        import importlib
        import server
        cls.server = importlib.reload(server)
        from http.server import ThreadingHTTPServer
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), cls.server.Handler)
        cls.base = "http://127.0.0.1:%d/api/hassio_ingress/tok" % cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(self.base + path, data=data, method="POST" if data else "GET",
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_revision_flow(self):
        code, body = self.req("/data")
        self.assertEqual((code, body), (200, b"null"))
        self.assertEqual(json.loads(self.req("/data/rev")[1]), {"rev": 0})
        code, body = self.req("/data", {"orders": [], "_rev": 0})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["rev"], 1)
        # the eMAG sync writes through the store
        self.assertTrue(self.server.STORE.mutate(lambda d: d["orders"].append({"id": "e1"}) or True))
        self.assertEqual(json.loads(self.req("/data/rev")[1]), {"rev": 2})
        # a tab still on rev 1 is refused and gets the current data back
        code, body = self.req("/data", {"orders": [{"id": "t1"}], "_rev": 1})
        self.assertEqual(code, 409)
        self.assertEqual(json.loads(body)["orders"], [{"id": "e1"}])
        code, body = self.req("/data", {"orders": [{"id": "e1"}, {"id": "t1"}], "_rev": 2})
        self.assertEqual(code, 200)
        self.assertEqual(len(json.loads(self.req("/data")[1])["orders"]), 2)
        self.assertTrue(os.listdir(os.path.join(self.tmp, "backups")))

    def test_emag_status_when_not_configured_and_index(self):
        code, body = self.req("/emag/status")
        self.assertEqual(json.loads(body), {"configured": False})
        code, body = self.req("/")
        self.assertEqual(body, b"<html>app</html>")
        self.assertEqual(self.req("/data", [1, 2])[0], 400)


class FakeRates:
    def __init__(self, rates):
        self.rates = rates

    def rate(self, currency):
        return 1.0 if currency == "RON" else self.rates.get(currency)


class CountryTests(unittest.TestCase):
    """eMAG RO, BG and HU are separate platforms: one Sync each, sharing the Atelier data."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = MemStore(atelier_data())
        self.notes = FakeNotifier()
        self.clock = [NOW]
        self.rates = FakeRates({"EUR": 5.0, "HUF": 0.0125})
        self.clients = {c: FakeClient() for c in ("ro", "bg", "hu")}
        self.syncs = {c: emag_sync.Sync(self.clients[c], self.store, self.notes, {"poll_minutes": 5},
                                        emag_sync.state_file(self.tmp, c), clock=lambda: self.clock[0],
                                        country=c, rates=self.rates) for c in self.clients}
        self.multi = emag_sync.MultiSync(self.syncs)
        for s in self.syncs.values():
            self.assertTrue(s.run_once())
        self.clock[0] += 300
        self.notes.sent.clear()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cycle(self):
        for s in self.syncs.values():
            self.assertTrue(s.run_once(), s.state.get("last_error"))
        self.clock[0] += 300

    def test_same_order_number_in_two_countries_imports_both_and_converts_prices(self):
        self.clients["ro"].orders = [emag_order(500)]
        self.clients["hu"].orders = [emag_order(500, products=[
            {"id": 1, "ext_part_number": "LAMP1", "status": 1, "quantity": 1, "sale_price": 10000,
             "vat": "0.27", "currency": "HUF", "name": "Hold lampa"}])]
        self.clients["bg"].orders = [emag_order(501, products=[
            {"id": 1, "ext_part_number": "SV-01", "status": 1, "quantity": 2, "sale_price": 10,
             "vat": "0.20", "name": "Ваза"}])]  # no currency on the line: platform default (EUR)
        self.cycle()
        orders = {(o["emag"]["country"], o["emag"]["id"]): o for o in self.store.data["orders"]}
        self.assertEqual(set(orders), {("ro", 500), ("hu", 500), ("bg", 501)})
        hu = orders[("hu", 500)]
        self.assertEqual(hu["items"][0]["itemSellPrice"], 158.75)  # 12 700 HUF x 0.0125
        self.assertIn("eMAG HU #500 - 12700.00 HUF (RON at BNR 0.0125)", hu["notes"])
        bg = orders[("bg", 501)]
        self.assertEqual(bg["items"][0]["itemSellPrice"], 60.0)  # 12 EUR x 5
        self.assertEqual(bg["items"][0]["product"], "Spiral vase")
        self.assertEqual(orders[("ro", 500)]["items"][0]["itemSellPrice"], 60.5)
        # inventory decremented for RO (2 lamps) and HU (1 lamp): 7 - 4 - 2 = 1
        self.assertEqual(self.store.data["inventory"][0]["qty"], 1)
        titles = self.notes.titles()
        self.assertIn("New eMAG order #500", titles)
        self.assertIn("New eMAG HU order #500", titles)
        self.assertIn("New eMAG BG order #501", titles)
        hu_msg = [m for t, m, _ in self.notes.sent if t == "New eMAG HU order #500"][0]
        self.assertIn("Total 12700.00 HUF", hu_msg)
        tags = {t: tag for t, _, tag in self.notes.sent}
        self.assertEqual(tags["New eMAG HU order #500"], "hu-emag-order-500")
        self.assertEqual(tags["New eMAG order #500"], "emag-order-500")

    def test_status_change_only_touches_its_own_country(self):
        self.clients["ro"].orders = [emag_order(600)]
        self.clients["bg"].orders = [emag_order(600)]
        self.cycle()
        self.clients["bg"].orders = [emag_order(600, status=0)]
        self.cycle()
        st = {o["emag"]["country"]: o["status"] for o in self.store.data["orders"]}
        self.assertEqual(st, {"ro": "Pending", "bg": "Cancelled"})
        self.assertIn("eMAG BG order cancelled", self.notes.titles())

    def test_missing_rate_records_zero_and_says_so(self):
        self.rates.rates = {}
        self.clients["hu"].orders = [emag_order(700, products=[
            {"id": 1, "ext_part_number": "LAMP1", "status": 1, "quantity": 1, "sale_price": 100,
             "vat": "0", "currency": "HUF", "name": "x"}])]
        self.cycle()
        o = self.store.data["orders"][0]
        self.assertEqual(o["items"][0]["itemSellPrice"], 0)
        self.assertIn("no exchange rate", o["notes"])

    def test_orders_saved_without_a_rate_are_priced_once_a_rate_is_known(self):
        self.rates.rates = {}
        line = {"id": 1, "ext_part_number": "SV-01", "status": 1, "quantity": 1, "sale_price": 4.83,
                "vat": "0.20", "currency": "EUR", "name": "x"}
        self.clients["bg"].orders = [emag_order(900, products=[dict(line)]),
                                     emag_order(901, products=[dict(line)])]
        self.cycle()
        orders = {o["emag"]["id"]: o for o in self.store.data["orders"]}
        self.assertEqual(orders[900]["items"][0]["itemSellPrice"], 0)
        orders[901]["items"][0]["itemSellPrice"] = 30          # set by hand: left alone
        self.cycle()                                              # still no rate: nothing changes
        self.assertEqual(orders[900]["items"][0]["itemSellPrice"], 0)
        self.rates.rates = {"EUR": 5.3489}
        self.cycle()
        self.assertEqual(orders[900]["items"][0]["itemSellPrice"], 31.02)  # 5.80 EUR x 5.3489
        self.assertIn("(RON at BNR 5.3489)", orders[900]["notes"])
        self.assertNotIn("no exchange rate", orders[900]["notes"])
        self.assertEqual(orders[901]["items"][0]["itemSellPrice"], 30)
        self.assertIn("no exchange rate", orders[901]["notes"])
        self.assertEqual(self.store.data["orders"][0]["emag"]["country"], "bg")

    def test_old_links_without_country_belong_to_ro(self):
        self.store.data["orders"].append({"id": "a", "status": "Pending", "items": [],
                                          "emag": {"id": 800, "status": 1}})
        self.assertFalse(self.syncs["bg"]._set_order_status(self.store.data, 800, "In Progress", 2))
        self.assertTrue(self.syncs["ro"]._set_order_status(self.store.data, 800, "In Progress", 2))

    def test_multi_status_and_errors(self):
        self.clients["hu"].fail = "eMAG refused the call (HTTP 403)"
        self.syncs["hu"].run_once()
        st = self.multi.status(self.store.data)
        self.assertEqual([c["country"] for c in st["countries"]], ["ro", "bg", "hu"])
        self.assertEqual(st["last_error"], "eMAG HU: eMAG refused the call (HTTP 403)")
        self.assertEqual(st["connection"]["state"], "error")
        self.assertIn("HTTP 403", st["connection"]["detail"])
        self.assertIn("eMAG HU sync problem", self.notes.titles())
        self.assertIs(self.multi.get("BG"), self.syncs["bg"])
        with self.assertRaises(emag_sync.EmagError):
            emag_sync.MultiSync({"ro": self.syncs["ro"]}).get("hu")

    def test_countries_from_options_and_state_files(self):
        self.assertEqual(emag_sync.countries_from({"emag_countries": ["ro", "HU", "xx", "ro"]}), ["ro", "hu"])
        self.assertEqual(emag_sync.countries_from({"emag_country": "bg"}), ["bg"])
        self.assertEqual(emag_sync.countries_from({"emag_countries": []}), ["ro"])
        self.assertEqual(emag_sync.countries_from({"emag_countries": "ro, bg"}), ["ro", "bg"])
        self.assertTrue(emag_sync.state_file("/d", "ro").endswith("emag-state.json"))
        self.assertTrue(emag_sync.state_file("/d", "hu").endswith("emag-state-hu.json"))


class ConnectionLightTests(unittest.TestCase):
    """The eMAG light in the sidebar: green / red / connecting."""

    def part(self, **kw):
        p = {"label": "eMAG RO", "last_run": NOW - 60, "last_ok": NOW - 60, "last_error": None}
        p.update(kw)
        return p

    def test_ok(self):
        self.assertEqual(emag_sync.connection([self.part(), self.part(label="eMAG BG")], NOW, 5)["state"], "ok")

    def test_error_names_the_country(self):
        c = emag_sync.connection([self.part(), self.part(label="eMAG BG", last_error="timed out")], NOW, 5)
        self.assertEqual(c, {"state": "error", "detail": "eMAG BG: timed out"})

    def test_no_check_for_a_long_time_is_an_error(self):
        c = emag_sync.connection([self.part(last_run=NOW - 21 * 60, last_ok=NOW - 21 * 60)], NOW, 5)
        self.assertEqual(c["state"], "error")
        self.assertIn("no check for 21 min", c["detail"])
        self.assertEqual(emag_sync.connection([self.part(last_run=NOW - 19 * 60)], NOW, 5)["state"], "ok")

    def test_starting_and_off(self):
        self.assertEqual(emag_sync.connection([self.part(last_ok=None)], NOW, 5)["state"], "starting")
        self.assertEqual(emag_sync.connection([], NOW, 5)["state"], "off")


class ProductCheckTests(unittest.TestCase):
    def test_offers_match_by_codes_not_names(self):
        client = FakeClient()
        client.offers = [
            {"id": 11, "name": "Lampa Minecraft eMAG title", "part_number": "Lamp-1", "part_number_key": "D1", "status": 1},
            {"id": 12, "name": "Felinar", "part_number": "SV 01", "part_number_key": "D2", "status": 1},
            {"id": 13, "name": "Ceva", "part_number": "", "part_number_key": "D3", "status": 1},
            {"id": 14, "name": "Old", "part_number": "OLD", "part_number_key": "D4", "status": 0},
        ]
        data = {"products": [
            {"code": "Lamp-1", "name": "Minecraft Lamp"},                    # by product code
            {"code": "Lantern", "name": "Lantern", "emagPartNumber": "HU-9, sv01"},  # one of its eMAG part numbers
            {"code": "Cube", "name": "Cube", "emagPartNumber": "D3"},          # by eMAG PNK
        ]}
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        s = emag_sync.Sync(client, MemStore(atelier_data()), FakeNotifier(), {}, os.path.join(tmp, "s.json"),
                           clock=lambda: NOW)
        res = s.check_products(data)
        by = {o["id"]: o for o in res["offers"]}
        self.assertEqual((by[11]["product"], by[11]["via"]), ("Lamp-1", "product code"))
        self.assertEqual((by[12]["product"], by[12]["via"]), ("Lantern", "eMAG part number"))
        self.assertEqual(by[13]["product"], "Cube")
        self.assertIsNone(by[14]["product"])
        self.assertEqual(by[14]["key"], "OLD")
        self.assertEqual(res["offers"][0]["id"], 14)    # unmatched first
        # an order line for the PNK-linked offer goes to the same product
        self.assertEqual(emag_sync.match_product(data["products"], {"product_id": 13, "part_number_key": "D3"})["code"], "Cube")


class LinkTests(unittest.TestCase):
    """Orders that were on eMAG before the sync: linked by hand or imported one at a time."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.client = FakeClient()
        self.store = MemStore(atelier_data())
        self.notes = FakeNotifier()
        self.clock = [NOW]
        self.sync = emag_sync.Sync(self.client, self.store, self.notes, {"poll_minutes": 5},
                                   os.path.join(self.tmp, "state.json"), clock=lambda: self.clock[0])
        self.shipped = emag_order(900, status=4, cashed_cod=0)
        self.client.orders = [self.shipped]
        self.assertTrue(self.sync.run_once())   # baseline: order 900 remembered, not imported
        self.clock[0] += 300
        self.notes.sent.clear()
        self.client.orders = []                  # not modified any more
        self.client.lookup = [self.shipped]      # but still readable by id

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cycle(self, advance=300):
        self.assertTrue(self.sync.run_once(), self.sync.state.get("last_error"))
        self.clock[0] += advance

    def manual(self, oid, status="Shipped", country=None):
        em = {"id": oid}
        if country:
            em["country"] = country
        self.store.data["orders"].append({"id": "m%s" % oid, "status": status, "items": [], "emag": em})
        return self.store.data["orders"][-1]

    def test_link_gets_status_then_cash_collected_means_delivered(self):
        o = self.manual(900, status="Pending")
        self.cycle()
        self.assertEqual(o["emag"]["status"], 4)
        self.assertEqual(o["status"], "In Progress")   # finalized: Shipped comes from the courier
        self.assertEqual(self.notes.sent, [])
        # still not cashed: re-read only once an hour
        reads = lambda: len([c for c in self.client.calls if c[0] == "/order/read" and c[1] == {"id": 900}])
        n = reads()
        self.cycle()
        self.assertEqual(reads(), n)
        self.shipped["cashed_cod"] = "126.99"
        self.clock[0] += 3600
        self.cycle()
        self.assertEqual(o["status"], "Delivered")
        self.assertEqual(self.notes.titles(), ["eMAG order delivered"])
        n = reads()
        self.clock[0] += 7200
        self.cycle()
        self.assertEqual(reads(), n)  # delivered: no more checks

    def test_status_change_on_a_linked_order_follows_and_notifies(self):
        o = self.manual(900)
        self.cycle()
        self.client.orders = [dict(self.shipped, status=5)]
        self.cycle()
        self.assertEqual(o["status"], "Returned")
        self.assertIn("eMAG order returned", self.notes.titles())

    def test_wrong_number_or_country_is_reported_once(self):
        o = self.manual(12345)
        self.cycle()
        self.cycle()
        self.assertEqual(self.notes.titles(), ["eMAG order #12345 not found"])
        self.assertEqual(o["emag"]["status"], -1)
        bg = self.manual(900, country="bg")   # a BG link is not this (RO) sync's business
        self.cycle()
        self.assertNotIn("status", bg["emag"])

    def test_import_one(self):
        res = self.sync.import_one(900)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "In Progress")
        o = self.store.data["orders"][-1]
        self.assertEqual(o["emag"], {"id": 900, "status": 4, "country": "ro"})
        self.assertEqual(o["items"][0]["product"], "Moon lamp")
        self.assertEqual(self.store.data["inventory"][0]["qty"], 3)  # 7 - 2 x 2 tea lights
        self.assertTrue(self.sync.state["orders"]["900"]["linked"])
        with self.assertRaises(emag_sync.EmagError):
            self.sync.import_one(900)
        with self.assertRaises(emag_sync.EmagError):
            self.sync.import_one(4242)

    def test_card_orders_are_not_marked_delivered(self):
        self.shipped["payment_mode_id"] = 3
        self.shipped["cashed_cod"] = 1
        o = self.manual(900)
        self.cycle()
        self.assertEqual(o["status"], "Shipped")

    def test_is_cashed(self):
        for v in (1, "126.99", True, "2026-12-01 10:00:00"):
            self.assertTrue(emag_sync.is_cashed(v), v)
        for v in (0, "0", "0.00", None, "", False, "0000-00-00 00:00:00"):
            self.assertFalse(emag_sync.is_cashed(v), v)


class ChargesTests(unittest.TestCase):
    """Orders keep the delivery fee and vouchers the customer paid (order.charges, in lei)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.client = FakeClient()
        self.store = MemStore(atelier_data())
        self.notes = FakeNotifier()
        self.clock = [NOW]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self, country="ro", rates=None):
        return emag_sync.Sync(self.client, self.store, self.notes, {"poll_minutes": 5},
                              os.path.join(self.tmp, country + ".json"), clock=lambda: self.clock[0],
                              country=country, rates=rates)

    def cycle(self, s):
        self.assertTrue(s.run_once(), s.state.get("last_error"))
        self.clock[0] += 300

    VOUCHER = [{"voucher_id": 1, "sale_price": -29.55, "sale_price_vat": -6.21}]

    def test_new_order_gets_delivery_fee_and_voucher(self):
        s = self.make()
        self.cycle(s)
        self.client.orders = [emag_order(300, shipping_tax=10, vouchers=self.VOUCHER)]
        self.cycle(s)
        o = self.store.data["orders"][0]
        self.assertEqual(o["charges"], {"shipping": 10.0, "voucher": -35.76})
        self.assertTrue(s.state["charges"]["300"])     # imported with its charges: never re-read for them

    def test_foreign_order_is_converted_at_the_import_rate(self):
        s = self.make("hu", rates=FakeRates({"HUF": 0.0125}))
        self.cycle(s)
        prods = [{"id": 1, "ext_part_number": "LAMP1", "status": 1, "quantity": 1, "sale_price": 2000,
                  "vat": "0.27", "currency": "HUF"}]
        self.client.orders = [emag_order(301, products=prods, shipping_tax=1000)]
        self.cycle(s)
        self.assertEqual(self.store.data["orders"][0]["charges"], {"shipping": 12.5, "voucher": 0.0})

    def test_older_orders_are_filled_a_few_per_cycle(self):
        s = self.make()
        self.cycle(s)
        self.client.lookup = []
        for n in range(7):
            oid = 400 + n
            self.store.data["orders"].append({"id": "x%d" % n, "status": "Delivered", "emag": {"id": oid, "status": 4},
                                              "items": [{"product": "Moon lamp", "quantity": 1, "itemSellPrice": 60.5}]})
            self.client.lookup.append(emag_order(oid, status=4, shipping_tax=12.99 if n else 0, products=[
                {"id": 1, "ext_part_number": "LAMP1", "status": 1, "quantity": 1, "sale_price": 50.0, "vat": "0.21"}]))
        self.cycle(s)
        filled = [o for o in self.store.data["orders"] if "charges" in o]
        self.assertEqual(len(filled), emag_sync.CHARGES_BUDGET)
        self.cycle(s)
        self.assertTrue(all("charges" in o for o in self.store.data["orders"]))
        self.assertEqual(self.store.data["orders"][0]["charges"], {"shipping": 0, "voucher": 0})
        self.assertEqual(self.store.data["orders"][1]["charges"], {"shipping": 12.99, "voucher": 0.0})
        self.assertNotIn("401", s.state["orders"])     # no sync record invented for these orders
        n = len(self.client.calls)
        self.cycle(s)
        self.assertEqual([c for c in self.client.calls[n:] if c[0] == "/order/read" and "id" in (c[1] or {})], [])

    def test_missing_order_is_not_asked_again(self):
        s = self.make()
        self.cycle(s)
        self.client.lookup = []
        self.store.data["orders"].append({"id": "g", "status": "Delivered", "emag": {"id": 999, "status": 4},
                                          "items": []})
        self.cycle(s)
        self.cycle(s)
        reads = [c for c in self.client.calls if c[0] == "/order/read" and c[1] == {"id": 999}]
        self.assertEqual(len(reads), 1)
        self.assertNotIn("charges", self.store.data["orders"][0])

    def test_charges_set_by_hand_are_kept(self):
        s = self.make()
        self.cycle(s)
        self.client.lookup = [emag_order(500, status=4, shipping_tax=12.99)]
        self.store.data["orders"].append({"id": "h", "status": "Delivered", "emag": {"id": 500, "status": 4},
                                          "items": [], "charges": {"shipping": 5, "voucher": 0}})
        self.cycle(s)
        self.assertEqual(self.store.data["orders"][0]["charges"], {"shipping": 5, "voucher": 0})


class RatesTests(unittest.TestCase):
    XML = ('<DataSet><Body><Cube date="2026-12-03"><Rate currency="EUR">5.0912</Rate>'
           '<Rate currency="HUF" multiplier="100">1.3050</Rate></Cube></Body></DataSet>')

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fetches = 0
        self.clock = [NOW]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def opener(self, fail=False):
        test = self

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return test.XML.encode()

        def urlopen(req, timeout=None):
            test.fetches += 1
            if fail:
                raise urllib.error.URLError("offline")
            return Resp()
        return urlopen

    def test_new_bnr_address_first_and_old_one_as_fallback(self):
        test = self
        asked = []

        class Resp:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self.body

        def urlopen(req, timeout=None):
            asked.append(req.full_url)
            if "curs.bnr.ro" in req.full_url:
                return Resp(b"<html>maintenance</html>")       # no rates: try the next address
            return Resp(test.XML.encode())
        r = emag_sync.Rates(os.path.join(self.tmp, "fx.json"), urlopen=urlopen, clock=lambda: self.clock[0])
        self.assertEqual(r.rate("EUR"), 5.0912)
        self.assertEqual(asked, ["https://curs.bnr.ro/nbrfxrates.xml", "https://www.bnr.ro/nbrfxrates.xml"])

    def test_parse_fetch_cache_and_offline(self):
        path = os.path.join(self.tmp, "fx.json")
        r = emag_sync.Rates(path, urlopen=self.opener(), clock=lambda: self.clock[0])
        self.assertEqual(r.rate("EUR"), 5.0912)
        self.assertAlmostEqual(r.rate("HUF"), 0.01305)
        self.assertEqual(r.rate("RON"), 1.0)
        self.assertEqual(self.fetches, 1)  # cached for the day
        # restart while offline: the saved rates are still used
        self.clock[0] += 13 * 3600
        r2 = emag_sync.Rates(path, urlopen=self.opener(fail=True), clock=lambda: self.clock[0])
        self.assertEqual(r2.rate("EUR"), 5.0912)
        # nothing cached and offline: no rate
        r3 = emag_sync.Rates(os.path.join(self.tmp, "none.json"), urlopen=self.opener(fail=True))
        self.assertIsNone(r3.rate("EUR"))


if __name__ == "__main__":
    unittest.main()
