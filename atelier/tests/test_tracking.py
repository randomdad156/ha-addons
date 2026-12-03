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


class FakeCourier:
    def __init__(self):
        self.answers = {}
        self.calls = []
        self.down = False

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append(url)
        if self.down:
            raise urllib.error.URLError("offline")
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


if __name__ == "__main__":
    unittest.main()
