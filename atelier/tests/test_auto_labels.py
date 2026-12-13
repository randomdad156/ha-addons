"""Automatic labels for new eMAG orders. No network: fake eMAG client, memory store."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import auto_labels  # noqa: E402
import emag_awb  # noqa: E402
import emag_sync  # noqa: E402
from test_emag_awb import FakeClient, FakeSync, SHIPPING, cod_order  # noqa: E402
from test_emag_sync import MemStore, FakeNotifier  # noqa: E402
import test_emag_sync  # noqa: E402


class Gate:
    def __init__(self, is_open=True):
        self.is_open = is_open

    def open(self, cfg=None):
        return self.is_open

    def require(self, what, force=False):
        if not self.is_open and not force:
            raise PermissionError("closed")


def data(auto=True, cod=False, weight=120):
    return {
        "settings": {"shipping": dict(SHIPPING, autoLabel=auto, autoLabelCod=cod)},
        "products": [{"name": "Lampa", "materialWeight": weight, "packagingWeight": 80, "materials": []}],
        "inventory": [],
        "orders": [{"id": "x1", "status": "Pending", "items": [{"product": "Lampa", "quantity": 2}],
                    "emag": {"id": 777, "status": 2}}],
    }


class AutoLabelTests(unittest.TestCase):
    def setUp(self):
        emag_awb.log = emag_sync.log = auto_labels.log = lambda m: None
        self.tmp = tempfile.mkdtemp()
        self.client = FakeClient(cod_order(payment_mode_id=3))
        self.store = MemStore(data())
        self.sync = FakeSync(self.client, self.tmp)
        self.printed = []
        self.gate = Gate()
        self.notes = FakeNotifier()
        self.clock = [1_000_000.0]
        self.labels = emag_awb.Labels({"ro": self.sync}, self.store,
                                      lambda d, what="", force=False: self.printed.append(d) or {"printed": True},
                                      lambda pdf: b"TSPL")
        self.labels.gate = self.gate
        self.auto = self.make()

    def make(self):
        return auto_labels.AutoLabels(os.path.join(self.tmp, "auto.json"), self.labels, self.store, self.gate,
                                      self.notes, clock=lambda: self.clock[0])

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def saves(self):
        return [c[1] for c in self.client.calls if c[0] == "/awb/save"]

    def test_off_by_default(self):
        self.store.data = data(auto=False)
        self.assertFalse(self.auto.new_order(777))
        self.assertEqual(self.auto.run_once(), 0)
        self.assertEqual(self.saves(), [])

    def test_new_order_gets_its_label(self):
        self.assertTrue(self.auto.new_order(777))
        self.assertEqual(self.auto.run_once(), 1)
        save = self.saves()
        self.assertEqual(len(save), 1)
        self.assertEqual(save[0]["data"]["weight"], 0.32)          # 2 x 120 g + 80 g box
        self.assertEqual(save[0]["data"]["cod"], 0.0)
        self.assertEqual(self.printed, [b"TSPL"])
        self.assertIn("Label made for #777", self.notes.titles())
        self.assertEqual(self.auto.summary(), [])
        self.assertEqual(self.auto.run_once(), 0)                    # never a second one
        self.assertEqual(len(self.saves()), 1)

    def test_waits_for_working_hours(self):
        self.gate.is_open = False
        self.auto.new_order(777)
        self.assertEqual(self.auto.run_once(), 0)
        self.assertEqual(self.saves(), [])
        self.assertEqual(len(self.make().summary()), 1)              # kept across restarts
        self.gate.is_open = True
        self.assertEqual(self.auto.run_once(), 1)

    def test_cash_on_delivery_is_left_to_you_unless_allowed(self):
        self.client.order = cod_order()                              # payment_mode_id 1
        self.auto.new_order(777)
        self.auto.run_once()
        self.assertEqual(self.saves(), [])
        self.assertIn("Label not made automatically", self.notes.titles())
        self.assertIn("cash on delivery", self.notes.sent[-1][1])

    def test_cash_on_delivery_when_allowed(self):
        self.client.order = cod_order()
        self.store.data = data(cod=True)
        self.auto.new_order(777)
        self.assertEqual(self.auto.run_once(), 1)
        self.assertEqual(self.saves()[0]["data"]["cod"], 126.99)

    def test_missing_weight_is_left_to_you(self):
        self.store.data = data(weight=0)
        self.auto.new_order(777)
        self.auto.run_once()
        self.assertEqual(self.saves(), [])
        self.assertIn("weights are missing", self.notes.sent[-1][1])

    def test_label_made_elsewhere_is_skipped_quietly(self):
        self.client.order = cod_order(payment_mode_id=3, awb=[{"emag_id": 5}])
        self.auto.new_order(777)
        self.auto.run_once()
        self.assertEqual(self.saves(), [])
        self.assertEqual(self.notes.titles(), [])
        self.assertEqual(self.auto.summary(), [])

    def test_cancelled_order_is_left_to_you(self):
        self.client.order = cod_order(payment_mode_id=3, status=5)
        self.auto.new_order(777)
        self.auto.run_once()
        self.assertEqual(self.saves(), [])
        self.assertIn("no longer New", self.notes.sent[-1][1])

    def test_interrupted_attempt_is_not_repeated(self):
        self.auto.new_order(777)
        key = "ro:777"
        self.auto.pending[key]["started"] = True
        self.auto._save()
        again = self.make()                                          # e.g. after a restart
        again.run_once()
        self.assertEqual(self.saves(), [])
        self.assertIn("Check this order's label", self.notes.titles())
        self.assertEqual(again.summary(), [])

    def test_unreachable_emag_is_retried_then_left(self):
        def down(path, payload=None, method="POST"):
            raise emag_sync.EmagError("Could not reach eMAG (timed out)")
        self.client.call = down
        self.auto.new_order(777)
        self.auto.run_once()
        self.auto.run_once()
        self.assertEqual(len(self.auto.summary()), 1)                # still waiting after 2 tries
        self.auto.run_once()
        self.assertEqual(self.auto.summary(), [])
        self.assertIn("Could not reach eMAG", self.notes.sent[-1][1])

    def test_refused_by_emag_is_left_to_you_at_once(self):
        def refuse(path, payload=None, method="POST"):
            if path == "/awb/save":
                raise emag_sync.EmagError("eMAG error on /awb/save: ERROR: weight is required")
            return FakeClient.call(self.client, path, payload, method)
        self.client.call = refuse
        self.auto.new_order(777)
        self.auto.run_once()
        self.assertEqual(self.auto.summary(), [])
        self.assertIn("weight is required", self.notes.sent[-1][1])
        self.assertNotIn("started", str(self.auto._load()))

    def test_no_locker_dropoff_falls_back_to_courier_pickup(self):
        self.store.data["settings"]["shipping"]["dropoffLocker"] = True
        def refuse_locker(path, payload=None, method="POST"):
            if path == "/awb/save" and "dropoff_locker" in str(payload):
                self.client.calls.append((path, payload))
                raise emag_sync.EmagError("eMAG error on /awb/save: ERROR: The drop-off in locker option is not "
                                          "available for this order.")
            return FakeClient.call(self.client, path, payload, method)
        self.client.call = refuse_locker
        self.auto.new_order(777)
        self.assertEqual(self.auto.run_once(), 1)
        saves = self.saves()
        self.assertEqual(len(saves), 2)
        self.assertIn("dropoff_locker", str(saves[0]))
        self.assertNotIn("dropoff_locker", str(saves[1]))
        o = self.store.data["orders"][0]
        self.assertTrue(o["emag"]["awb"]["pickup"])
        self.assertIn("Courier pickup", o["notes"])
        self.assertIn("courier picks it up", self.notes.sent[-1][1])
        self.assertEqual(self.auto.summary(), [])

    def test_locker_dropoff_label_has_no_pickup_note(self):
        self.store.data["settings"]["shipping"]["dropoffLocker"] = True
        self.auto.new_order(777)
        self.assertEqual(self.auto.run_once(), 1)
        o = self.store.data["orders"][0]
        self.assertNotIn("pickup", o["emag"]["awb"])
        self.assertNotIn("Courier pickup", o.get("notes") or "")

    def test_switching_off_forgets_waiting_orders(self):
        self.gate.is_open = False
        self.auto.new_order(777)
        self.store.data = data(auto=False)
        self.auto.run_once()
        self.assertEqual(self.auto.summary(), [])

    def test_old_waiting_order_is_left_to_you(self):
        self.auto.new_order(777)
        self.clock[0] += 6 * 86400
        self.auto.run_once()
        self.assertEqual(self.saves(), [])
        self.assertIn("more than 5 days", self.notes.sent[-1][1])


class SyncHandOffTests(unittest.TestCase):
    """The eMAG sync hands every new imported order to the automatic labels."""

    def test_new_orders_are_handed_over(self):
        tmp = tempfile.mkdtemp()
        try:
            client = test_emag_sync.FakeClient()
            store = MemStore(test_emag_sync.atelier_data())
            sync = emag_sync.Sync(client, store, FakeNotifier(), {"poll_minutes": 5},
                                  os.path.join(tmp, "state.json"), clock=lambda: test_emag_sync.NOW)
            got = []
            sync.on_new_order = lambda oid, country: got.append((oid, country))
            client.orders = [test_emag_sync.emag_order(100)]
            sync.run_once()                                          # first run: baseline only
            client.orders = [test_emag_sync.emag_order(200), test_emag_sync.emag_order(201, status=5)]
            sync.run_once()
            self.assertEqual(got, [("200", "ro")])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
