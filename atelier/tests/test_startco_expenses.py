"""Which expenses are declared: linked to the documents StartCo lists (read only). No network."""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import startco  # noqa: E402
from test_emag_sync import MemStore  # noqa: E402

NOW = time.mktime((2026, 12, 13, 12, 0, 0, 0, 0, -1))


class FakeStartco:
    def __init__(self, docs):
        self.docs = docs          # year -> [{number, ...}]
        self.calls = []

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        assert method == "GET" and path.startswith("/developer/expense?")
        year = int(path.split("fromDate=")[1][:4])
        return [dict(d) for d in self.docs.get(year, [])]


class ExpenseLinkTests(unittest.TestCase):
    def setUp(self):
        startco.log = lambda m: None
        self.client = FakeStartco({2026: [{"number": "C-MKTP-1", "documentId": 1},
                                          {"number": "FCT 77", "documentId": 2}], 2025: []})
        self.store = MemStore({"expenses": [
            {"date": "2026-10-01", "item": "eMAG commission", "cost": 10, "emagInvoice": "C-MKTP-1"},
            {"date": "2026-10-02", "item": "Filament", "cost": 50, "docNumber": "fct77"},
            {"date": "2026-10-03", "item": "Caps", "cost": 30, "startcoDoc": "OLD-9"},
            {"date": "2026-10-04", "item": "Gift", "cost": 20},
            {"date": "2024-01-01", "item": "Old", "cost": 5, "startcoDoc": "X"}]})
        self.ex = startco.Expenses(self.client, self.store, clock=lambda: NOW)

    def e(self, i):
        return self.store.data["expenses"][i]

    def test_links_by_number_and_marks_removed_ones(self):
        res = self.ex.link()
        self.assertEqual(self.e(0)["startcoDoc"], "C-MKTP-1")
        self.assertEqual(self.e(1)["startcoDoc"], "FCT 77")
        self.assertTrue(self.e(2)["startcoMissing"])        # StartCo no longer has it
        self.assertNotIn("startcoDoc", self.e(3))
        self.assertNotIn("startcoMissing", self.e(4))       # years outside the check are left alone
        self.assertEqual((len(res["linked"]), len(res["missing"])), (2, 1))
        self.assertTrue(all(m == "GET" for m, _ in self.client.calls))
        writes = self.store.writes
        self.ex.link()
        self.assertEqual(self.store.writes, writes)        # nothing new: nothing written

    def test_dry_run_changes_nothing(self):
        res = self.ex.link(dry=True)
        self.assertEqual(len(res["linked"]), 2)
        self.assertNotIn("startcoDoc", self.e(0))
        self.assertEqual(self.store.writes, 0)

    def test_unread_documents_keep_links(self):
        self.client.docs[2026].append({"number": None, "documentId": 3})   # not read by the accountant yet
        res = self.ex.link()
        self.assertNotIn("startcoMissing", self.e(2))
        self.assertEqual(res["unread"], [2026])

    def test_comes_back_when_startco_has_it_again(self):
        self.ex.link()
        self.client.docs[2026].append({"number": "OLD-9"})
        res = self.ex.link()
        self.assertNotIn("startcoMissing", self.e(2))
        self.assertEqual(len(res["back"]), 1)


if __name__ == "__main__":
    unittest.main()
