import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import emag_awb  # noqa: E402
import emag_sync  # noqa: E402
import hours  # noqa: E402
from test_emag_awb import FakeClient as AwbClient, FakeSync, atelier, cod_order  # noqa: E402
from test_emag_sync import FakeClient, FakeNotifier, MemStore, atelier_data, emag_order  # noqa: E402


def at(text):
    """A local time from 'Mon 08:59' (week of 7 Dec 2026, Monday)."""
    day, hm = text.split()
    return time.strptime("2026-12-%02d %s" % (7 + hours.DAYS.index(day), hm), "%Y-%m-%d %H:%M")


WH = {"enabled": True, "weekdays": {"from": "09:00", "to": "18:00"},
      "weekend": {"open": True, "from": "10:00", "to": "13:00"}, "holdNotifications": True}


class FixedGate(hours.Gate):
    def __init__(self, store, when):
        super().__init__(store)
        self.when = when

    def open(self, cfg=None):
        return hours.is_open(cfg or self.cfg(), at(self.when))

    def require(self, what, force=False):
        if not force and not self.open():
            raise PermissionError(hours.closed_message(self.cfg(), what))


class HoursTests(unittest.TestCase):
    def test_is_open(self):
        cfg = hours.config({"settings": {"workHours": WH}})
        self.assertFalse(hours.is_open(cfg, at("Mon 08:59")))
        self.assertTrue(hours.is_open(cfg, at("Mon 09:00")))
        self.assertTrue(hours.is_open(cfg, at("Fri 17:59")))
        self.assertFalse(hours.is_open(cfg, at("Fri 18:00")))
        self.assertTrue(hours.is_open(cfg, at("Sat 10:30")))
        self.assertFalse(hours.is_open(cfg, at("Sun 13:00")))
        closed = hours.config({"settings": {"workHours": dict(WH, weekend={"open": False})}})
        self.assertFalse(hours.is_open(closed, at("Sat 10:30")))
        # off: always open
        self.assertTrue(hours.is_open(hours.config({}), at("Sun 03:00")))

    def test_window_past_midnight(self):
        cfg = hours.config({"settings": {"workHours": dict(WH, weekdays={"from": "20:00", "to": "02:00"})}})
        self.assertTrue(hours.is_open(cfg, at("Tue 23:00")))
        self.assertTrue(hours.is_open(cfg, at("Wed 01:59")))
        self.assertFalse(hours.is_open(cfg, at("Wed 02:00")))
        self.assertTrue(hours.is_open(cfg, at("Sat 01:00")))     # Friday's evening runs into Saturday

    def test_bad_times_mean_closed_that_day(self):
        cfg = hours.config({"settings": {"workHours": dict(WH, weekdays={"from": "nine", "to": "18:00"})}})
        self.assertFalse(hours.is_open(cfg, at("Mon 12:00")))


class QuietNotifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = MemStore({"settings": {"workHours": WH}})
        self.gate = FixedGate(self.store, "Mon 22:00")
        self.gate.clock = lambda: 0
        self.inner = FakeNotifier()
        self.path = os.path.join(self.tmp, "held.json")
        self.q = hours.QuietNotifier(self.inner, self.gate, self.path)
        self.q.holding = lambda: (self.store.data["settings"]["workHours"]["holdNotifications"]
                                  and not self.gate.open())

    def test_held_while_closed_then_one_summary(self):
        self.q.send("eMAG new order", "Order #1", "emag-order-1")
        self.q.send("Parcel delivered", "AWB X", "trk-x")
        self.q.send("eMAG order finalized", "Order #1", "emag-order-1")   # replaces the first (same tag)
        self.assertEqual(self.inner.sent, [])
        self.assertEqual(self.q.flush(), 0)                               # still closed
        # survives a restart
        self.assertEqual(len(hours.QuietNotifier(self.inner, self.gate, self.path).held), 2)
        self.gate.when = "Tue 09:00"
        self.assertEqual(self.q.flush(), 2)
        self.assertEqual(self.inner.titles(), ["Atelier: 2 updates while closed"])
        self.assertIn("Parcel delivered: AWB X", self.inner.sent[0][1])
        self.assertEqual(self.q.flush(), 0)

    def test_sent_right_away_when_open_or_not_holding(self):
        self.gate.when = "Mon 10:00"
        self.q.send("a", "b")
        self.gate.when = "Mon 22:00"
        self.store.data["settings"]["workHours"]["holdNotifications"] = False
        self.q.send("c", "d")
        self.assertEqual(self.inner.titles(), ["a", "c"])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_no_awb_or_print_outside_hours_unless_forced(self):
        client = AwbClient(cod_order())
        data = atelier()
        data["settings"]["workHours"] = WH
        store = MemStore(data)
        printed = []
        labels = emag_awb.Labels({"ro": FakeSync(client, self.tmp)}, store,
                              lambda data, what='', force=False: printed.append(data), lambda pdf: pdf)
        labels.gate = FixedGate(store, "Sun 20:00")
        with self.assertRaises(emag_sync.EmagError) as e:
            labels.create(777, 0.62, 1, 127)
        self.assertIn("outside working hours", str(e.exception))
        self.assertEqual([c for c in client.calls if c[0] == "/awb/save"], [])   # no courier booked
        res = labels.create(777, 0.62, 1, 127, force=True)
        self.assertTrue(res["printed"])
        with self.assertRaises(emag_sync.EmagError):
            labels.reprint(777)
        labels.gate.when = "Mon 09:30"
        self.assertTrue(labels.reprint(777)["printed"])

    def test_auto_acknowledge_waits_for_working_hours(self):
        data = atelier_data()
        data.setdefault("settings", {})["workHours"] = WH
        store = MemStore(data)
        client = FakeClient()
        s = emag_sync.Sync(client, store, FakeNotifier(), {"poll_minutes": 5, "auto_acknowledge": True},
                           os.path.join(self.tmp, "s.json"), clock=lambda: 1764770000.0)
        s.gate = FixedGate(store, "Sat 23:00")
        s.run_once()
        client.orders = [emag_order(500)]
        s.run_once()
        acks = lambda: [c for c in client.calls if c[0].startswith("/order/acknowledge/")]
        self.assertEqual(acks(), [])
        self.assertEqual(store.data["orders"][-1]["status"], "Pending")   # imported, waits
        s.gate.when = "Mon 09:05"
        s.run_once()
        self.assertEqual(acks(), [("/order/acknowledge/500", None)])
        self.assertEqual(store.data["orders"][-1]["status"], "In Progress")


class VacationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.client = FakeClient()
        self.client.offers = [
            {"id": 11, "name": "Lamp", "stock": [{"warehouse_id": 1, "value": 5}], "status": 1},
            {"id": 12, "name": "Ore", "stock": [{"warehouse_id": 1, "value": 2}], "status": 1},
            {"id": 13, "name": "Sold out", "stock": [{"warehouse_id": 1, "value": 0}], "status": 1},
            {"id": 14, "name": "Old style", "general_stock": 3, "status": 1},
        ]
        orig = self.client.call

        def call(path, payload=None, method="POST"):
            if path == "/offer/save":          # apply like eMAG would
                for row in payload["data"]:
                    of = next(o for o in self.client.offers if o["id"] == row["id"])
                    of["stock"] = row["stock"]
                    of.pop("general_stock", None)
            return orig(path, payload, method)
        self.client.call = call
        self.path = os.path.join(self.tmp, "s.json")
        self.sync = self.make()

    def make(self):
        return emag_sync.Sync(self.client, MemStore(atelier_data()), FakeNotifier(), {}, self.path,
                              clock=lambda: 1764770000.0)

    def stock(self):
        return {o["id"]: emag_sync.stock_total(emag_sync.offer_stock(o)) for o in self.client.offers}

    def test_on_then_off_restores_stock(self):
        res = self.sync.vacation_on()
        self.assertEqual(res["zeroed"], 3)
        self.assertEqual(self.stock(), {11: 0, 12: 0, 13: 0, 14: 0})
        self.assertTrue(self.sync.status()["vacation"])
        # switching on again (e.g. a retry) does not overwrite the saved stock with the zeros
        self.make().vacation_on()
        res = self.make().vacation_off()          # also after a restart: the saved stock is on disk
        self.assertEqual(res["restored"], 3)
        self.assertEqual(self.stock(), {11: 5, 12: 2, 13: 0, 14: 3})
        self.assertFalse(self.make().status()["vacation"])

    def test_stock_changed_by_hand_during_vacation_is_kept(self):
        self.sync.vacation_on()
        self.client.offers[0]["stock"] = [{"warehouse_id": 1, "value": 1}]
        res = self.sync.vacation_off()
        self.assertEqual(res["restored"], 2)
        self.assertEqual(res["skipped"], ["Lamp"])
        self.assertEqual(self.stock()[11], 1)

    def test_batches_of_50(self):
        self.client.offers = [{"id": i, "name": str(i), "stock": [{"warehouse_id": 1, "value": 1}]}
                              for i in range(1, 121)]
        self.sync.vacation_on()
        saves = [c for c in self.client.calls if c[0] == "/offer/save"]
        self.assertEqual([len(c[1]["data"]) for c in saves], [50, 50, 20])

    def test_multi_reports_failing_country(self):
        bad = FakeClient()
        bad.fail = "eMAG error"
        bad_sync = emag_sync.Sync(bad, MemStore({}), FakeNotifier(), {}, os.path.join(self.tmp, "bg.json"),
                                  country="bg")
        multi = emag_sync.MultiSync({"ro": self.sync, "bg": bad_sync})
        res = multi.vacation(True)
        self.assertFalse(res["ok"])
        self.assertIn("eMAG BG", res["error"])
        self.assertEqual(res["results"][0]["zeroed"], 3)


class TimeZoneTests(unittest.TestCase):
    """Working hours follow Home Assistant's time zone, not the container clock (UTC)."""

    def tearDown(self):
        hours.ZONE = None

    def test_saturday_noon_in_bucharest_is_open(self):
        # Sat 5 Dec 2026 10:11 UTC = 12:11 in Bucharest; weekend hours 11:00 - 00:00
        ts = 1796465460  # 2026-12-05 10:11:00 UTC
        cfg = hours.config({"settings": {"workHours": {
            "enabled": True, "weekdays": {"from": "10:00", "to": "00:00"},
            "weekend": {"open": True, "from": "11:00", "to": "00:00"}}}})
        self.assertTrue(hours.use_zone("UTC"))
        self.assertFalse(hours.is_open(cfg, ts))            # what the container saw
        self.assertTrue(hours.use_zone("Europe/Bucharest"))
        self.assertEqual(time.strftime("%a %H:%M", hours.local(ts)), "Sat 12:11")
        self.assertTrue(hours.is_open(cfg, ts))

    def test_zone_comes_from_home_assistant(self):
        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        seen = []

        def urlopen(req, timeout):
            seen.append((req.full_url, req.get_header("Authorization")))
            return Resp(b'{"time_zone": "Europe/Bucharest", "unit_system": {}}')
        tz = hours.find_zone(urlopen, {"SUPERVISOR_TOKEN": "t", "TZ": "UTC"})
        self.assertEqual(tz, "Europe/Bucharest")
        self.assertEqual(seen, [("http://supervisor/core/api/config", "Bearer t")])

    @unittest.skipUnless(hasattr(time, "tzset"), "time.tzset is Unix only")
    def test_built_in_rules_when_the_database_is_missing(self):
        env = {}
        old = (hours.ZoneInfo, os.environ.get("TZ"))
        hours.ZoneInfo = None
        hours.log = lambda m: None
        try:
            self.assertTrue(hours.use_zone("Europe/Bucharest", env))
            self.assertEqual(env["TZ"], "EET-2EEST,M3.5.0/3,M10.5.0/4")
        finally:
            hours.ZoneInfo = old[0]

    def test_unknown_zone_without_database_is_reported(self):
        msgs = []
        old = hours.ZoneInfo
        hours.ZoneInfo = None
        hours.log = msgs.append
        try:
            self.assertFalse(hours.use_zone("Asia/Tokyo", {}))
        finally:
            hours.ZoneInfo = old
        self.assertIn("not usable", msgs[0])

    def test_zone_falls_back_to_tz(self):
        def down(req, timeout):
            raise OSError("no supervisor")
        hours.log = lambda m: None
        self.assertEqual(hours.find_zone(down, {"SUPERVISOR_TOKEN": "t", "TZ": "Europe/Sofia"}), "Europe/Sofia")
        self.assertIsNone(hours.find_zone(down, {}))


if __name__ == "__main__":
    unittest.main()
