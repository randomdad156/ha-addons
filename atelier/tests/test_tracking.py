"""Tests for courier tracking by AWB number (Sameday public tracking). No network."""
import io
import json
import os
import sys
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import tracking  # noqa: E402
from test_emag_sync import MemStore, FakeNotifier, NOW  # noqa: E402


def ev(date, sid, state, text="", reason=""):
    return {"county": "Cluj", "country": "Romania", "status": text or state, "statusId": 1, "statusState": state,
            "statusStateId": sid, "transitLocation": "", "reasonId": "", "reason": reason, "statusDate": date}


REGISTERED = ev("2026-11-30T14:42:02+02:00", 1, "Expedierea a fost înregistrată")
PICKED = ev("2026-12-01T16:02:41+02:00", 2, "Coletul a intrat în posesia noastră")
OUT = ev("2026-12-03T10:43:16+02:00", 4, "Curierul Sameday urmează să efectueze livrarea")
FAILED = ev("2026-12-03T13:33:51+02:00", 10, "Încercare de livrare eșuată",
            reason="Recipient not found on first delivery attempt")
LOCKER = ev("2026-12-03T15:15:19+02:00", 18, "Colet încărcat în punctul de livrare")
DELIVERED = ev("2026-12-03T16:11:51+02:00", 5, "Coletul a fost livrat cu succes")


def devalue(root):
    """Encode like Nuxt's __NUXT_DATA__: a flat array where containers hold indexes."""
    arr = []

    def put(v):
        i = len(arr)
        arr.append(None)
        if isinstance(v, dict):
            arr[i] = {k: put(x) for k, x in v.items()}
        elif isinstance(v, list):
            arr[i] = [put(x) for x in v]
        else:
            arr[i] = v
        return i
    arr.append(["ShallowReactive", 1])
    put(root)
    return arr


def packeta_page(get_packet):
    data = devalue({"data": {"getPacket": get_packet}, "state": {}})
    return ('<html><body><div id="__nuxt"></div><script type="application/json" data-nuxt-data="nuxt-app" '
            'id="__NUXT_DATA__">%s</script></body></html>' % json.dumps(data))


def packeta_packet(status, details, ext=()):
    return {"status": "success", "errors": [],
            "item": {"barcode": "1234567890", "packetStatus": status, "packetStatusId": "1",
                     "branchAddress": "HU Test Box", "trackingDetails": [{"time": t, "text": x} for t, x in details]},
            "extTracking": {"status": "success", "items": [{"carrierName": "HU Test Box",
                                                          "events": [{"date": d, "status": st, "note": None} for d, st in ext]}]}}


class FakeCourier:
    def __init__(self):
        self.answers = {}
        self.packeta = {}
        self.calls = []
        self.down = False

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        if self.down:
            raise urllib.error.URLError("offline")
        if "tracking.packeta.com" in url:
            page = self.packeta.get(url.rsplit("/Z", 1)[1], packeta_page({"status": "error", "item": None}))

            class Page:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return page.encode()
            return Page()
        awb = url.split("/awb/")[1].split("/")[0]
        if awb not in self.answers:
            raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b'{"error":{"code":404}}'))
        events, extra = self.answers[awb]
        body = dict({"awbNumber": awb, "awbHistory": list(reversed(events)), "isReturn": False,
                     "isLockerService": True}, **extra)

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps(body).encode()
        return Resp()


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.store = MemStore({"orders": [
            {"id": "a", "status": "Shipped", "pointOfContact": "Client A", "items": [],
             "emag": {"id": 501, "status": 4}, "tracking": {"number": "4emg 0000 0001"}},
            {"id": "b", "status": "In Progress", "pointOfContact": "Client B", "items": [],
             "tracking": {"number": "4EMG00000002"}},
            {"id": "c", "status": "Pending", "items": []},
        ]})
        self.courier = FakeCourier()
        self.notes = FakeNotifier()
        self.clock = [NOW]
        self.t = tracking.Tracker(self.store, self.notes, urlopen=self.courier, clock=lambda: self.clock[0])
        self.t.gap = 0

    def order(self, oid):
        return next(o for o in self.store.data["orders"] if o["id"] == oid)

    def test_first_look_is_silent_and_sets_status(self):
        self.courier.answers = {"4EMG00000001": ([REGISTERED, PICKED, OUT, FAILED, DELIVERED], {}),
                                "4EMG00000002": ([REGISTERED, PICKED], {})}
        self.assertEqual(self.t.run_once(), 2)
        a, b = self.order("a"), self.order("b")
        self.assertEqual(a["status"], "Delivered")
        self.assertTrue(a["tracking"]["final"])
        self.assertEqual(a["tracking"]["state"], "Coletul a fost livrat cu succes")
        self.assertEqual(a["tracking"]["history"][0]["stateId"], 5)  # newest first
        self.assertEqual(a["tracking"]["history"][1]["reason"], "Recipient not found on first delivery attempt")
        self.assertEqual(b["status"], "Shipped")
        self.assertEqual(self.notes.sent, [])
        self.assertTrue(self.courier.calls[0].endswith("/awb/4EMG00000001/awb-history"))
        # delivered is final; the other one waits 30 minutes
        self.clock[0] += 600
        self.assertEqual(self.t.run_once(), 0)

    def test_changes_notify(self):
        self.courier.answers = {"4EMG00000002": ([REGISTERED, PICKED], {})}
        self.t.run_once()
        steps = [(OUT, None), (FAILED, "Delivery attempt failed"), (LOCKER, "Parcel waiting at the pickup point"),
                 (DELIVERED, "Parcel delivered")]
        events = [REGISTERED, PICKED]
        for e, title in steps:
            events.append(e)
            self.courier.answers["4EMG00000002"] = (list(events), {})
            self.clock[0] += tracking.CHECK_EVERY_S
            self.notes.sent.clear()
            self.t.run_once()
            self.assertEqual(self.notes.titles(), [title] if title else [], e["statusState"])
        self.assertEqual(self.order("b")["status"], "Delivered")
        msg = self.notes.sent[0][1]
        self.assertIn("Client B", msg)
        self.assertIn("4EMG00000002", msg)

    def test_return_is_reported_and_status_left_alone(self):
        self.courier.answers = {"4EMG00000002": ([REGISTERED, PICKED], {})}
        self.t.run_once()
        self.courier.answers["4EMG00000002"] = ([REGISTERED, PICKED, ev("2026-12-05T10:00:00+02:00", 7, "Retur")],
                                                {"isReturn": True})
        self.clock[0] += tracking.CHECK_EVERY_S
        self.t.run_once()
        self.assertEqual(self.notes.titles(), ["Parcel coming back"])
        self.assertEqual(self.order("b")["status"], "Shipped")

    def test_unknown_number_gives_up_after_three_misses_and_retries_when_edited(self):
        self.t.run_once()
        b = self.order("b")
        self.assertIn("does not know", b["tracking"]["error"])
        for _ in range(2):
            self.clock[0] += tracking.CHECK_EVERY_S
            self.t.run_once()
        self.assertTrue(b["tracking"]["final"])
        n = len(self.courier.calls)
        self.clock[0] += tracking.CHECK_EVERY_S
        self.t.run_once()
        self.assertEqual(len(self.courier.calls), n)
        # the user fixes the number in the order editor
        b["tracking"] = {"number": "4EMG00000003"}
        self.courier.answers["4EMG00000003"] = ([REGISTERED, PICKED], {})
        self.t.run_once()
        self.assertEqual(b["tracking"]["stateId"], 2)
        self.assertNotIn("error", b["tracking"])

    def test_courier_down_changes_nothing(self):
        self.courier.down = True
        self.t.run_once()
        self.assertNotIn("checked", self.order("b")["tracking"])

    def test_label_made_in_atelier_is_followed_without_duplicate_notifications(self):
        o = self.order("c")
        o["emag"] = {"id": 7, "awb": {"emag_id": 1, "number": "4EMG00000009"}}
        o["status"] = "Shipped"
        self.courier.answers = {"4EMG00000009": ([REGISTERED, PICKED], {})}
        self.t.run_once()
        self.courier.answers["4EMG00000009"] = ([REGISTERED, PICKED, DELIVERED], {})
        self.clock[0] += tracking.CHECK_EVERY_S
        self.t.run_once()
        self.assertEqual(o["status"], "Delivered")
        self.assertEqual([t for t in self.notes.titles() if t == "Parcel delivered"], [])

    def test_cancelled_orders_and_status_never_go_back(self):
        self.order("b")["status"] = "Cancelled"
        self.courier.answers = {"4EMG00000002": ([REGISTERED, PICKED, DELIVERED], {})}
        self.t.run_once()
        self.assertEqual(self.order("b")["status"], "Cancelled")
        self.assertEqual(tracking.advance("Delivered", "Shipped"), "Delivered")
        self.assertEqual(tracking.clean_awb(" 4emg-24 200 "), "4EMG24200")


class FanCourierTests(unittest.TestCase):
    """FAN Courier parcels follow the AWB statuses eMAG reported; nothing is asked from FAN Courier."""
    def setUp(self):
        self.store = MemStore({"orders": [
            {"id": "f", "status": "In Progress", "items": [],
             "emag": {"id": 601, "status": 4, "awb": {"number": "7000123456789", "pickup": True},
                      "awbHistory": [{"date": "2026-12-13T10:00:00Z", "text": "New - Awb created"}]}}]})
        self.courier = FakeCourier()
        self.t = tracking.Tracker(self.store, FakeNotifier(), urlopen=self.courier, clock=lambda: NOW)
        self.t.gap = 0

    def o(self):
        return self.store.data["orders"][0]

    def test_follows_emag_statuses_without_asking_the_courier(self):
        self.t.run_once()
        t = self.o()["tracking"]
        self.assertEqual(self.courier.calls, [])
        self.assertEqual((t["courier"], t["kind"], t.get("error")), ("FAN Courier", "created", None))
        self.assertIn("fancourier.ro", t["url"])
        self.assertEqual(self.o()["status"], "In Progress")
        self.assertEqual(self.t.run_once(), 0)                    # nothing new from eMAG: not looked at
        self.o()["emag"]["awbHistory"].append({"date": "2026-12-14T09:00:00Z", "text": "In tranzit"})
        self.t.run_once()
        self.assertEqual(self.o()["status"], "Shipped")
        self.o()["emag"]["awbHistory"].append({"date": "2026-12-15T09:00:00Z", "text": "Livrat"})
        self.t.run_once()
        self.assertEqual((self.o()["status"], self.o()["tracking"]["kind"]), ("Delivered", "delivered"))

    def test_earlier_sameday_error_is_cleared(self):
        self.o()["tracking"] = {"number": "7000123456789", "checked": NOW - 60, "error": "not found", "misses": 3,
                                "final": True}
        self.t.run_once()
        self.assertNotIn("error", self.o()["tracking"])
        self.assertEqual(self.o()["tracking"]["courier"], "FAN Courier")

    def test_summary_kinds(self):
        k = lambda *texts: tracking.emag_summary({"emag": {"awbHistory": [
            {"date": "2026-12-1%dT00:00:00Z" % i, "text": x} for i, x in enumerate(texts)]}})
        self.assertEqual(k()["kind"], "created")
        self.assertEqual(k("New - Awb created", "Colet depus in FANbox, disponibil pentru ridicare")["kind"], "pickup")
        self.assertEqual(k("New - Awb created", "Refuzat - retur")["isReturn"], True)
        self.assertEqual(k("New - Awb created", "Nelivrat")["kind"], "transit")


class GlsTests(unittest.TestCase):
    """GLS has no open tracking: its 10-digit numbers look like Packeta, so the courier eMAG names wins
    and the parcel follows eMAG's AWB statuses."""
    GLS = "eMAG Pactic GLS Office Crossborder RO HU Courier"

    def setUp(self):
        self.store = MemStore({"orders": [
            {"id": "g", "status": "In Progress", "items": [],
             "emag": {"id": 701, "status": 4, "country": "hu", "awb": {"number": "3400000001", "pickup": True},
                      "awbHistory": [{"date": "2026-12-16T19:57:54Z", "text": "New - Awb created", "courier": self.GLS}]}}]})
        self.courier = FakeCourier()
        self.t = tracking.Tracker(self.store, FakeNotifier(), urlopen=self.courier, clock=lambda: NOW)
        self.t.gap = 0

    def o(self):
        return self.store.data["orders"][0]

    def test_courier_named_by_emag(self):
        h = lambda c: {"emag": {"awbHistory": [{"text": "x", "courier": c}]}}
        self.assertEqual(tracking.courier_of(h(self.GLS), "3400000001"), "gls")
        self.assertEqual(tracking.courier_of(h("eMAG Courier Locker FANBox"), "1"), "fan")
        self.assertEqual(tracking.courier_of(h("eMAG Courier Locker EasyBox"), "1234567890"), "sameday")
        self.assertEqual(tracking.courier_of(h("eMAG Courier XB Locker EasyBox RO-BG"), "4EMG1"), "sameday")
        self.assertEqual(tracking.courier_of(h("Someone new"), "1234567890"), "packeta")   # unknown: by the number
        self.assertEqual(tracking.courier_of({}, "1234567890"), "packeta")

    def test_follows_emag_statuses_without_asking_anyone(self):
        self.t.run_once()
        t = self.o()["tracking"]
        self.assertEqual(self.courier.calls, [])
        self.assertEqual((t["courier"], t["kind"], t.get("error")), ("GLS", "created", None))
        self.assertIn("gls-group.com/HU/", t["url"])
        self.assertIn("3400000001", t["url"])
        self.o()["emag"]["awbHistory"].append({"date": "2026-12-17T09:00:00Z", "text": "In tranzit", "courier": self.GLS})
        self.t.run_once()
        self.assertEqual(self.o()["status"], "Shipped")
        self.o()["emag"]["awbHistory"].append({"date": "2026-12-18T09:00:00Z", "text": "Delivered", "courier": self.GLS})
        self.t.run_once()
        self.assertEqual((self.o()["status"], self.o()["tracking"]["kind"]), ("Delivered", "delivered"))

    def test_wrong_packeta_guess_is_redone(self):
        self.o()["tracking"] = {"number": "3400000001", "checked": NOW - 60, "courier": "Packeta",
                                "error": "The courier (Packeta) does not know this AWB number.", "misses": 3, "final": True}
        self.assertTrue(self.t.due(self.o(), NOW))
        self.t.run_once()
        t = self.o()["tracking"]
        self.assertEqual((t["courier"], t.get("error")), ("GLS", None))
        self.assertEqual(self.courier.calls, [])


class PacketaTests(unittest.TestCase):
    def setUp(self):
        self.store = MemStore({"orders": [{"id": "h", "status": "In Progress", "pointOfContact": "Client H", "items": [],
                                           "emag": {"id": 9, "status": 4, "country": "hu"},
                                           "tracking": {"number": "1234567890"}}]})
        self.courier = FakeCourier()
        self.notes = FakeNotifier()
        self.clock = [NOW]
        self.t = tracking.Tracker(self.store, self.notes, urlopen=self.courier, clock=lambda: self.clock[0])
        self.t.gap = 0
        self.o = self.store.data["orders"][0]

    def step(self, page):
        self.courier.packeta["1234567890"] = page
        self.clock[0] += tracking.CHECK_EVERY_S
        self.notes.sent.clear()
        self.t.run_once()

    def test_courier_is_picked_from_the_number(self):
        self.assertEqual(tracking.courier_for("1234567890"), "packeta")
        self.assertEqual(tracking.courier_for("Z1234567890"), "packeta")
        self.assertEqual(tracking.courier_for("4EMGXX000000001"), "sameday")
        self.assertEqual(tracking.courier_for("123456789"), "sameday")
        self.assertEqual(tracking.courier_for("7000123456789"), "fan")

    def test_packeta_journey(self):
        created = [("2026-12-02 21:10:17", "We are aware of your parcel and are waiting for the sender.")]
        self.step(packeta_page(packeta_packet("We are waiting for the package handover", created,
                                              [("2026-12-02T21:10:18+01:00", "Created")])))
        t = self.o["tracking"]
        self.assertTrue(self.courier.calls[-1].endswith("tracking.packeta.com/en/Z1234567890"))
        self.assertEqual((t["courier"], t["kind"], t["state"]), ("Packeta", "created", "We are waiting for the package handover"))
        self.assertEqual(t["history"][0]["state"], "HU Test Box: Created")
        self.assertEqual(t["history"][1]["date"], "2026-12-02T21:10:17")
        self.assertEqual(t["url"], "https://tracking.packeta.com/en/Z1234567890")
        self.assertEqual(self.o["status"], "In Progress")     # not handed over yet
        transit = created + [("2026-12-03 09:00:00", "The parcel is on its way.")]
        self.step(packeta_page(packeta_packet("The parcel is on its way", transit)))
        self.assertEqual(self.o["status"], "Shipped")
        self.assertEqual(self.notes.sent, [])
        ready = transit + [("2026-12-04 10:00:00", "Ready for pick-up.")]
        self.step(packeta_page(packeta_packet("The parcel is ready for pick-up", ready)))
        self.assertEqual(self.notes.titles(), ["Parcel waiting at the pickup point"])
        done = ready + [("2026-12-05 12:00:00", "Delivered.")]
        self.step(packeta_page(packeta_packet("The package has been delivered", done)))
        self.assertEqual(self.o["status"], "Delivered")
        self.assertTrue(self.o["tracking"]["final"])
        self.assertEqual(self.notes.titles(), ["Parcel delivered"])  # portal label: tracking is the only notifier

    def test_unknown_packeta_number(self):
        self.t.run_once()
        self.assertIn("Packeta", self.o["tracking"]["error"])

    def test_html_is_stripped_and_kinds(self):
        self.assertEqual(tracking.strip_html('Number: <a href="x">CL1</a> &amp; more'), "Number: CL1 & more")
        self.assertEqual(tracking.packeta_kind("The parcel has been returned to the sender")[1], True)
        self.assertEqual(tracking.packeta_kind("The package has been delivered")[0], "delivered")
        with self.assertRaises(tracking.TrackError):
            tracking.nuxt_payload("<html>no data</html>")



class OldAwbTests(unittest.TestCase):
    def setUp(self):
        self.courier = FakeCourier()
        self.notes = FakeNotifier()
        self.clock = [NOW]

    def tracker(self, orders):
        self.store = MemStore({"orders": orders})
        t = tracking.Tracker(self.store, self.notes, urlopen=self.courier, clock=lambda: self.clock[0])
        t.gap = 0
        return t

    def test_unknown_awb_on_a_finished_order_is_just_old(self):
        t = self.tracker([
            {"id": "d", "status": "Delivered", "items": [], "tracking": {"number": "4EMG00000091"}},
            {"id": "r", "status": "Returned", "items": [], "tracking": {"number": "4EMG00000092"}},
            {"id": "e", "status": "Delivered", "items": [], "tracking": {"number": "4EMG00000093"}},
            {"id": "s", "status": "Shipped", "items": [], "tracking": {"number": "4EMG00000094"}},
        ])
        self.courier.answers = {"4EMG00000093": ([], {})}          # known, but no history left
        t.run_once()
        by = {o["id"]: o for o in self.store.data["orders"]}
        for oid in ("d", "r", "e"):
            self.assertTrue(by[oid]["tracking"]["archived"], oid)
            self.assertTrue(by[oid]["tracking"]["final"], oid)
            self.assertNotIn("error", by[oid]["tracking"])
        self.assertEqual(by["d"]["status"], "Delivered")
        self.assertIn("error", by["s"]["tracking"])                   # not finished: a real problem
        self.assertEqual(self.notes.sent, [])
        n = len(self.courier.calls)
        self.clock[0] += 3600
        t.run_once()
        self.assertEqual(len(self.courier.calls), n + 1)              # only the shipped one again

    def test_earlier_error_on_a_finished_order_is_settled(self):
        t = self.tracker([{"id": "r", "status": "Returned", "items": [], "tracking": {
            "number": "4EMG00000092", "checked": NOW - 100, "first": NOW - 100, "misses": 1,
            "error": "The courier (Sameday) does not know this AWB number."}}])
        t.run_once()
        tr = self.store.data["orders"][0]["tracking"]
        self.assertTrue(tr["archived"])
        self.assertNotIn("error", tr)

    def test_new_numbers_first_and_backlog(self):
        orders = [{"id": "old%d" % i, "status": "Shipped", "items": [], "tracking": {
            "number": "4EMG1%07d" % i, "checked": NOW - 7200, "first": NOW - 7200}} for i in range(30)]
        orders += [{"id": "new%d" % i, "status": "Shipped", "items": [], "tracking": {"number": "4EMG2%07d" % i}}
                   for i in range(40)]
        t = self.tracker(orders)
        self.assertEqual(t.run_once(), tracking.MAX_PER_RUN)
        self.assertTrue(all("/awb/4EMG2" in c for c in self.courier.calls))   # new ones first
        self.assertEqual(t.backlog, 40 - tracking.MAX_PER_RUN)
        t.run_once()
        self.assertEqual(t.backlog, 0)


if __name__ == "__main__":
    unittest.main()


class EmagAwbHistoryTests(unittest.TestCase):
    def test_new_statuses_are_kept_on_the_order_once(self):
        import emag_sync
        s = emag_sync.Sync.__new__(emag_sync.Sync)
        s._mine = lambda em: True
        d = {"orders": [{"id": "f", "emag": {"id": 601}}]}
        self.assertTrue(s._awb_history(d, "601", "New - Awb created", "eMAG Courier Locker FANBox", NOW))
        self.assertFalse(s._awb_history(d, "601", "New - Awb created", "", NOW + 60))
        self.assertTrue(s._awb_history(d, "601", "In tranzit", "", NOW + 120))
        self.assertEqual([h["text"] for h in d["orders"][0]["emag"]["awbHistory"]], ["New - Awb created", "In tranzit"])
        self.assertFalse(s._awb_history(d, "999", "x", "", NOW))
