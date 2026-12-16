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
        "reminders": [],                                                     # seeding has its own test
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

    def vat(self):
        return {t["id"]: t for t in self.box.listing()["tasks"] if t["kind"] == "vat"}

    def test_vat_limit_near_and_passed(self):
        orders = self.store.d["orders"]
        orders[0]["invoice"].update(date="2027-01-05", ron=320000)        # 81 %
        self.assertEqual(list(self.vat()), ["vat:2027:near"])
        self.box.dismiss("vat:2027:near")                                  # a warning can be hidden
        self.assertEqual(list(self.vat()), [])
        orders[1]["invoice"].update(date="2027-01-06", ron=80000)         # 400,000: over
        t = self.vat()["vat:2027:limit"]
        self.assertIn("400,000 lei", t["title"])
        with self.assertRaises(ValueError):
            self.box.dismiss("vat:2027:limit")
        orders[1]["invoice"]["storno"] = {"number": "S1", "date": "2027-01-07", "ron": -80000}
        self.assertEqual(list(self.vat()), [])                             # the storno takes it back

    def test_eu_distance_sales(self):
        o = self.store.d["orders"][0]
        o["emag"]["country"] = "hu"
        o["invoice"].update(date="2027-01-05", ron=40000)                 # 86 % of 46,337
        self.assertEqual(list(self.vat()), ["vat:2027:eu-near"])
        o["invoice"]["date"] = "2026-06-01"                                # last year: 40,000 only
        self.store.d["orders"][1]["emag"]["country"] = "bg"
        self.store.d["orders"][1]["invoice"].update(date="2026-07-01", ron=7000)
        self.assertEqual(list(self.vat()), ["vat:2027:eu"])                # over last year -> this year too
        self.assertEqual(inbox.invoiced(self.store.d, 2026), (47000.0, 47000.0))

    def test_builtin_reminders_seeded_once(self):
        del self.store.d["reminders"]
        self.box.listing()
        r = {x["id"]: x for x in self.store.d["reminders"]}
        self.assertEqual(r["d212"]["date"], "2027-05-25")
        self.assertEqual(r["bnr-eur"]["date"], "2028-01-10")              # 10 Jan already passed
        self.store.d["reminders"] = []                                     # deleted all: not seeded again
        self.box.listing()
        self.assertEqual(self.store.d["reminders"], [])

    def test_reminder_from_lead_days_until_done(self):
        self.store.d["reminders"] = [
            {"id": "cert", "title": "Renew the certificate", "date": "2027-02-10", "lead": 30},
            {"id": "d212", "title": "D212", "date": "2027-05-25", "repeat": "year", "lead": 30}]
        self.day[0] = datetime.date(2027, 1, 10)
        self.assertNotIn("remind:cert:2027-02-10", self.ids(self.box.listing()))
        self.day[0] = datetime.date(2027, 1, 11)                           # 30 days before
        t = next(t for t in self.box.listing()["tasks"] if t["kind"] == "remind")
        self.assertEqual(t["id"], "remind:cert:2027-02-10")
        self.assertIn("in 30 days", t["detail"])
        self.box.remind_done("cert")
        L = self.box.listing()
        self.assertFalse([t for t in L["tasks"] if t["kind"] == "remind"])
        self.assertEqual(next(x for x in L["done"] if x["id"] == "remind:cert:2027-02-10")["how"], "done")
        self.day[0] = datetime.date(2027, 6, 3)                            # D212 9 days late
        self.assertIn("9 days ago", next(t for t in self.box.listing()["tasks"] if t["kind"] == "remind")["detail"])
        self.assertEqual(self.box.remind_done("d212")["next"], "2028-05-25")
        self.assertFalse([t for t in self.box.listing()["tasks"] if t["kind"] == "remind"])

    def test_repeating_dates(self):
        self.assertEqual(inbox._shift(datetime.date(2027, 1, 31), "month"), datetime.date(2027, 2, 28))
        self.assertEqual(inbox._shift(datetime.date(2028, 2, 29), "year"), datetime.date(2029, 2, 28))
        d = {"reminders": [{"id": "afm", "date": "2027-01-25", "repeat": "month"}]}
        self.assertEqual(inbox.remind_done(d, "afm", datetime.date(2027, 4, 2)), "2027-04-25")   # skips missed ones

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
        rec.send("New eMAG return request", "Order 1", "rma-1")
        rec.send("New eMAG return request", "Order 1 again", "rma-1")
        rec.send("eMAG sync problem", "Down")
        L = self.box.listing()
        self.assertEqual(L["unread"], 2)
        self.assertEqual([m["message"] for m in L["messages"]].count("Order 1"), 0)
        self.box.read(all_=True)
        self.assertEqual(self.box.counts()["unread"], 0)
        self.assertEqual(len(self.phone.sent), 3 + 1)          # 3 messages + the to-do push

    def test_kept_across_restarts(self):
        self.box.listing()
        self.box.add_message("eMAG order returned", "b")
        again = self.make()
        self.assertEqual(again.counts(), {"ok": True, "open": 2, "unread": 1})
        self.assertEqual(again.state["since"], 100)


    def test_only_important_messages_count(self):
        rec = inbox.Recorder(self.phone, self.box)
        rec.send("eMAG shipping update", "Order 7: in transit", "emag-awb-7")
        rec.send("New eMAG order #8", "Lamp", "emag-order-8")
        rec.send("Low stock: Lamp", "2 left")
        rec.send("New eMAG BG return request", "Order 9", "emag-rma-9")
        L = self.box.listing()
        self.assertEqual(len(L["messages"]), 4)                     # all kept on the page
        self.assertEqual(L["unread"], 2)                            # the return and the low stock count
        self.assertEqual(sorted(m["title"] for m in L["messages"] if not m["read"]),
                         ["Low stock: Lamp", "New eMAG BG return request"])

    def test_old_quiet_messages_become_read(self):
        self.box.state["messages"] = [{"id": "a", "at": 1, "title": "eMAG shipping update", "message": "x", "read": False},
                                      {"id": "b", "at": 2, "title": "eMAG order returned", "message": "y", "read": False}]
        self.box._save()
        again = self.make()
        self.assertEqual({m["id"]: m["read"] for m in again.state["messages"]}, {"a": True, "b": False})
        self.assertEqual(again.counts()["unread"], 1)

    def test_important(self):
        for t in ("New eMAG return request", "eMAG HU order returned", "eMAG sync problem", "Atelier: ANAF connection",
                  "Label not made automatically", "Invoice not issued", "eMAG order #5 not found",
                  "Low stock: Lamp", "Out of stock: 2 products", "Labels waiting for the printer"):
            self.assertTrue(inbox.important(t), t)
        for t in ("eMAG shipping update", "eMAG order delivered", "Label made for #5", "Stock put back",
                  "eMAG sync working again", "eMAG refund finalized", "Atelier: 3 updates while closed"):
            self.assertFalse(inbox.important(t), t)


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
