"""Product stock kept by eMAG and shown in Atelier. No network: fake eMAG listings, memory store."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import emag_stock  # noqa: E402
import emag_sync  # noqa: E402
from test_emag_sync import MemStore, FakeNotifier  # noqa: E402


class Listings:
    """eMAG listings: /product_offer/read lists them, /offer/save changes their stock."""
    def __init__(self, offers):
        self.offers = offers
        self.saves = []

    def read_all(self, path, filters=None, per_page=100, max_pages=20):
        assert path == "/product_offer/read"
        return [dict(o, stock=[dict(s) for s in o["stock"]]) for o in self.offers]

    def call(self, path, payload=None, method="POST"):
        assert path == "/offer/save"
        self.saves.append(payload)
        for item in payload["data"]:
            for o in self.offers:
                if o["id"] == item["id"]:
                    o["stock"] = item["stock"]
        return []


class FakeSync:
    def __init__(self, client):
        self.client = client
        self.state = {}


def offer(oid, pn, value, name="Lampa listing"):
    return {"id": oid, "part_number": pn, "part_number_key": "PNK%s" % oid, "name": name,
            "stock": [{"warehouse_id": 1, "value": value}]}


class StockTests(unittest.TestCase):
    def setUp(self):
        emag_stock.log = emag_sync.log = lambda m: None
        self.tmp = tempfile.mkdtemp()
        self.client = Listings([offer(11, "LAMP-1", 7), offer(12, "CANDLE-1", 2, "Candle listing")])
        self.sync = FakeSync(self.client)
        self.store = MemStore({"settings": {}, "orders": [], "products": [
            {"name": "Lampa", "code": "L1", "emagPartNumber": "LAMP-1"},
            {"name": "Candle", "code": "C1", "emagPartNumber": "candle-1"},
            {"name": "Mug", "code": "M1"}]})
        self.notes = FakeNotifier()
        self.stock = emag_stock.Stock(self.sync, self.store, self.notes, os.path.join(self.tmp, "stock.json"),
                                      clock=lambda: 1000)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def product(self, name):
        return next(p for p in self.store.data["products"] if p["name"] == name)

    def test_reads_the_stock_onto_linked_products(self):
        self.assertEqual(self.stock.refresh(), {"Lampa": 7, "Candle": 2})
        self.assertEqual(self.product("Lampa")["emagStock"]["value"], 7)
        self.assertEqual(self.product("Lampa")["emagStock"]["offers"][0]["id"], 11)
        self.assertNotIn("emagStock", self.product("Mug"))

    def test_unchanged_stock_is_not_written_again(self):
        self.stock.refresh()
        writes = self.store.writes
        self.stock.refresh()
        self.assertEqual(self.store.writes, writes)

    def test_low_stock_warns_once_at_3(self):
        self.stock.refresh()
        self.assertEqual(self.notes.titles(), ["Low stock: Candle"])
        self.stock.refresh()
        self.assertEqual(len(self.notes.sent), 1)
        self.client.offers[1]["stock"][0]["value"] = 5      # restocked: warns again next time it drops
        self.stock.refresh()
        self.client.offers[1]["stock"][0]["value"] = 3
        self.stock.refresh()
        self.assertEqual(self.notes.titles(), ["Low stock: Candle", "Low stock: Candle"])

    def test_out_of_stock_has_its_own_notification(self):
        self.stock.refresh()                                  # Candle 2: low
        self.client.offers[1]["stock"][0]["value"] = 0        # already low, now out
        self.stock.refresh()
        self.assertEqual(self.notes.titles(), ["Low stock: Candle", "Out of stock: Candle"])
        self.stock.refresh()
        self.assertEqual(len(self.notes.sent), 2)             # once
        self.client.offers[1]["stock"][0]["value"] = 1        # one back: still low, no new low warning
        self.stock.refresh()
        self.client.offers[1]["stock"][0]["value"] = 0        # out again: warns again
        self.stock.refresh()
        self.assertEqual(self.notes.titles()[2:], ["Out of stock: Candle"])

    def test_straight_to_zero_sends_only_out_of_stock(self):
        self.client.offers[0]["stock"][0]["value"] = 0
        self.client.offers[1]["stock"][0]["value"] = 0
        self.stock.refresh()
        self.assertEqual(self.notes.titles(), ["Out of stock: 2 products"])

    def test_low_stock_limit_from_settings(self):
        self.store.data["settings"]["productLowStock"] = 8
        self.stock.refresh()
        self.assertEqual(self.notes.titles(), ["Low stock: 2 products"])
        self.assertIn("Lampa 7", self.notes.sent[0][1])

    def test_set_sends_the_stock_to_emag(self):
        res = self.stock.set("Lampa", 12)
        self.assertEqual(self.client.saves, [{"data": [{"id": 11, "stock": [{"warehouse_id": 1, "value": 12}]}]}])
        self.assertEqual((res["old"], res["value"]), (7, 12))
        self.assertEqual(self.product("Lampa")["emagStock"]["value"], 12)

    def test_set_refuses_bad_values_and_unlinked_products(self):
        for bad in (-1, "x"):
            with self.assertRaises(emag_sync.EmagError):
                self.stock.set("Lampa", bad)
        with self.assertRaises(emag_sync.EmagError):
            self.stock.set("Mug", 3)
        self.assertEqual(self.client.saves, [])

    def test_set_is_refused_in_vacation_mode(self):
        self.sync.state["vacation"] = {"on": 1, "saved": {}}
        with self.assertRaises(emag_sync.EmagError):
            self.stock.set("Lampa", 3)
        self.assertEqual(self.client.saves, [])

    def test_cancelled_order_puts_the_pieces_back_once(self):
        order = {"products": [{"part_number": "LAMP-1", "quantity": 2, "name": "Lampa"}]}
        self.assertEqual(len(self.stock.restock(order, "555", "ro")), 1)
        self.assertEqual(self.client.offers[0]["stock"][0]["value"], 9)
        self.assertEqual(self.product("Lampa")["emagStock"]["value"], 9)
        self.assertEqual(self.stock.restock(order, "555", "ro"), [])     # never twice
        self.assertEqual(self.client.offers[0]["stock"][0]["value"], 9)
        self.assertIn("Stock put back", self.notes.titles())

    def test_cancelled_order_of_an_unlinked_product_is_left_alone(self):
        order = {"products": [{"part_number": "OTHER", "quantity": 1, "name": "Other"}]}
        self.assertEqual(self.stock.restock(order, "556", "ro"), [])
        self.assertEqual(self.client.saves, [])


class CancelHookTests(unittest.TestCase):
    """The sync asks for the stock back only when the order was cancelled before it was shipped."""
    def setUp(self):
        emag_sync.log = lambda m: None
        self.calls = []

    def sync_with(self, atelier_status):
        s = emag_sync.Sync.__new__(emag_sync.Sync)
        s.country = "ro"
        s.store = MemStore({"orders": [{"id": "x", "status": atelier_status, "emag": {"id": 9, "country": "ro"}}]})
        s.on_cancel = lambda o, oid, c: self.calls.append(oid)
        s._notify = lambda *a: None
        s._set_order_status = lambda d, oid, st, es=None: False
        s._mine = lambda em: True
        return s

    def test_cancel_before_shipping_puts_stock_back(self):
        self.sync_with("In Progress")._on_status_change({"id": 9}, "9", 2, 0)
        self.assertEqual(self.calls, ["9"])

    def test_cancel_after_shipping_leaves_stock(self):
        self.sync_with("Shipped")._on_status_change({"id": 9}, "9", 3, 0)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
