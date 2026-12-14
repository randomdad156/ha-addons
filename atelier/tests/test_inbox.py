"""Notifications page: messages kept from notifications, to-dos that close by themselves. Synthetic data."""
import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import inbox  # noqa: E402


class MemStore:
    def __init__(self, d):
        self.d = d

    def read(self):
        return json.loads(json.dumps(self.d))

    def mutate(self, fn):
        d = json.loads(json.dumps(self.d))
        if fn(d):
            self.d = d
            return True
        return False


class Phone:
    def __init__(self):
        self.sent = []

    def send(self, title, message, tag=None):
        self.sent.append((title, message, tag))
        return True


def data():
    return {
        "expenses": [
            {"date": "2027-01-10", "item": "eMAG commission C-MKTP-1", "cost": 12.5, "emagInvoice": "C-MKTP-1",
             "id": "e1", "review": True},
            {"date": "2027-01-11", "item": "Filament", "cost": 80},                 # added by hand
        ],
        "orders": [
            {"id": "o1", "status": "Delivered", "pointOfContact": "Ana", "emag": {"id": 1},
             "paid": {"date": "2027-01-15", "payout": "P1"}, "invoice": {"number": "F-AV-20270001", "ron": 50}},
            {"id": "o2", "status": "Delivered", "pointOfContact": "Bob", "emag": {"id": 2},
             "paid": {"date": "2027-01-15", "payout": "P1"}, "invoice": {"number": "F-AV-20270002", "ron": 30}},
            {"id": "o3", "status": "Delivered", "emag": {"id": 3}, "paid": {"date": "2027-01-15", "payout": "P1"}},
            {"id": "o4", "status": "Delivered", "emag": {"id": 4}},                  # waits for a payout
        ],
        "payouts": [{"id": "P0", "date": "2026-12-20", "imported": 50},              # before the page existed
                    {"id": "P1", "date": "2027-01-15", "imported": 200}],
    }


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "inbox.json")
        self.now = [100]
        self.day = [datetime.date(2027, 1, 16)]
        self.store = MemStore(data())
        self.phone = Phone()
        self.box = self.make()

    def make(self):
        return inbox.Inbox(self.path, self.store, self.phone, clock=lambda: self.now[0], today=lambda: self.day[0])

    def ids(self, listing):
        return sorted(t["id"] for t in listing["tasks"])

    def test_open_tasks_and_one_push(self):
        L = self.box.listing()
        self.assertEqual(self.ids(L), ["bill:e1", "collect:P1"])
        col = next(t for t in L["tasks"] if t["kind"] == "collect")
        self.assertEqual([i["order"] for i in col["data"]["invoices"]], ["o1", "o2"])
        self.assertEqual(col["data"]["noInvoice"], ["o3"])
        self.assertIn("80.00 lei", col["detail"])
        self.assertEqual(len(self.phone.sent), 1)
        self.assertIn("1 bill to approve, 1 collection to record", self.phone.sent[0][1])
        self.box.listing()                                    # nothing new: no second push
        self.assertEqual(len(self.phone.sent), 1)

    def test_payouts_before_the_page_are_left_alone(self):
        self.assertNotIn("collect:P0", self.ids(self.box.listing()))

    def test_approve_resolves_and_counts(self):
        self.box.listing()
        self.box.approve("e1")
        e = self.store.d["expenses"][0]
        self.assertNotIn("review", e)
        self.assertEqual(e["approved"], 100)
        L = self.box.listing()
        self.assertEqual(self.ids(L), ["collect:P1"])
        self.assertEqual(L["done"][0]["id"], "bill:e1")
        self.assertEqual(L["done"][0]["how"], "approved")

    def test_reject_marks_not_deductible(self):
        self.box.listing()
        self.box.approve("e1", ok=False)
        e = self.store.d["expenses"][0]
        self.assertTrue(e["nonDeductible"])
        self.assertEqual(self.box.listing()["done"][0]["how"], "rejected")

    def test_done_elsewhere_resolves_by_itself(self):
        self.box.listing()
        self.store.d["expenses"].pop(0)                        # deleted on the Expenses page
        L = self.box.listing()
        self.assertEqual(self.ids(L), ["collect:P1"])
        self.assertEqual(L["done"][0]["how"], "done")

    def test_collect_marks_the_invoices_on_the_payout_date(self):
        self.box.listing()
        res = self.box.collect("P1")
        self.assertEqual(res["collected"], 2)
        o1 = self.store.d["orders"][0]
        self.assertEqual(o1["invoice"]["collected"]["date"], "2027-01-15")
        self.assertEqual(o1["invoice"]["collected"]["payout"], "P1")
        L = self.box.listing()
        self.assertEqual(self.ids(L), ["bill:e1"])
        self.assertEqual(L["done"][0]["how"], "collected")

    def test_collection_comes_back_for_a_new_invoice(self):
        self.box.listing()
        self.box.collect("P1")
        self.store.d["orders"][2]["invoice"] = {"number": "F-AV-20270003", "ron": 20}
        self.assertIn("collect:P1", self.ids(self.box.listing()))

    def test_payout_due_after_a_gap_and_dismiss(self):
        self.day[0] = datetime.date(2027, 2, 5)                # 21 days after P1, o4 still waits
        L = self.box.listing()
        self.assertIn("payout-due:2027-01-15", self.ids(L))
        self.box.dismiss("payout-due:2027-01-15")
        self.assertNotIn("payout-due:2027-01-15", self.ids(self.box.listing()))
        self.store.d["payouts"].append({"id": "P2", "date": "2027-02-01", "imported": 300})
        self.store.d["orders"][3]["paid"] = {"date": "2027-02-01", "payout": "P2"}
        self.assertFalse([t for t in self.box.listing()["tasks"] if t["kind"] == "payout-due"])

    def test_invoice_not_collected_after_30_days(self):
        o = {"id": "o5", "status": "Delivered", "pointOfContact": "Cara", "emag": {"id": 5},
             "invoice": {"number": "F-AV-20270003", "date": "2027-01-02", "ron": 40}}
        self.store.d["orders"].append(o)
        self.day[0] = datetime.date(2027, 2, 1)                # 30 days: not yet
        self.assertFalse([t for t in self.box.listing()["tasks"] if t["kind"] == "overdue"])
        self.day[0] = datetime.date(2027, 2, 2)
        t = next(t for t in self.box.listing()["tasks"] if t["kind"] == "overdue")
        self.assertEqual((t["id"], t["data"]["order"], t["data"]["days"]), ("overdue:o5", "o5", 31))
        self.assertIn("F-AV-20270003", t["title"])
        o["paid"] = {"date": "2027-02-01", "payout": "P2"}     # the payout file that pays it
        L = self.box.listing()
        self.assertNotIn("overdue:o5", self.ids(L))
        self.assertEqual(next(x for x in L["done"] if x["id"] == "overdue:o5")["how"], "done")

    def test_overdue_skips_storno_cancelled_and_local_orders(self):
        self.day[0] = datetime.date(2027, 3, 1)
        old = {"number": "F-AV-20270009", "date": "2027-01-02", "ron": 10}
        self.store.d["orders"] += [
            {"id": "s", "status": "Returned", "emag": {"id": 6}, "invoice": dict(old, storno={"number": "X"})},
            {"id": "c", "status": "Cancelled", "emag": {"id": 7}, "invoice": dict(old)},
            {"id": "l", "status": "Delivered", "invoice": dict(old)},                     # sold by hand
            {"id": "k", "status": "Delivered", "emag": {"id": 8}, "invoice": dict(old, collected={"date": "x"})},
            {"id": "z", "status": "Delivered", "emag": {"id": 10}, "invoice": dict(old, ron=0)},  # voucher paid it all
            {"id": "r", "status": "Returned", "emag": {"id": 9}, "invoice": dict(old)}]
        over = [t for t in self.box.listing()["tasks"] if t["kind"] == "overdue"]
        self.assertEqual([t["data"]["order"] for t in over], ["r"])
        self.assertIn("storno", over[0]["detail"])
        self.box.dismiss("overdue:r")
        self.assertNotIn("overdue:r", self.ids(self.box.listing()))

    def test_zero_invoice_does_not_wait_for_a_payout(self):
        self.day[0] = datetime.date(2027, 2, 5)
        self.store.d["orders"][3]["invoice"] = {"number": "F-AV-20270004", "ron": 0}   # o4: voucher paid it all
        self.assertNotIn("payout-due:2027-01-15", self.ids(self.box.listing()))

    def test_bills_cannot_be_dismissed(self):
        self.box.listing()
        with self.assertRaises(ValueError):
            self.box.dismiss("bill:e1")

    def test_review_expense_without_id_gets_one(self):
        self.store.d["expenses"].append({"date": "2027-01-12", "item": "Boxes", "cost": 9, "review": True})
        L = self.box.listing()
        new = self.store.d["expenses"][2]
        self.assertTrue(new.get("id"))
        self.assertIn("bill:%s" % new["id"], self.ids(L))

    def test_recorder_keeps_messages_unread_and_tags_replace(self):
        rec = inbox.Recorder(self.phone, self.box)
        rec.send("Return", "Order 1", "rma-1")
        rec.send("Return", "Order 1 again", "rma-1")
        rec.send("Stock", "Low")
        L = self.box.listing()
        self.assertEqual(L["unread"], 2)
        self.assertEqual([m["message"] for m in L["messages"]].count("Order 1"), 0)
        self.box.read(all_=True)
        self.assertEqual(self.box.counts()["unread"], 0)
        self.assertEqual(len(self.phone.sent), 3 + 1)          # 3 messages + the to-do push

    def test_kept_across_restarts(self):
        self.box.listing()
        self.box.add_message("A", "b")
        again = self.make()
        self.assertEqual(again.counts(), {"ok": True, "open": 2, "unread": 1})
        self.assertEqual(again.state["since"], 100)


class PayoutReviewTests(unittest.TestCase):
    def test_payout_invoices_wait_for_approval(self):
        import payouts
        d = {"orders": [], "expenses": [], "payouts": []}
        parsed = {"payouts": [{"id": "P9", "country": "ro", "date": "2027-01-15", "total": -10, "currency": "RON",
                               "collections": [], "refunds": [], "other": [],
                               "invoices": [{"ref": "C-MKTP-9", "amount": 10, "date": "2027-01-10", "code": "DR"}]}],
                  "open": []}
        payouts.apply(parsed, d, expenses=["C-MKTP-9"], now=1)
        e = d["expenses"][0]
        self.assertTrue(e["review"])
        self.assertTrue(e["id"])


if __name__ == "__main__":
    unittest.main()
