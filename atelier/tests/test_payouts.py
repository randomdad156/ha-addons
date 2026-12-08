"""eMAG payout import: account statement export -> orders paid on the payout date. Synthetic data only."""
import base64
import io
import os
import sys
import unittest
import zipfile
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import payouts  # noqa: E402

HEAD = ["Customer ID", "Seller company", "VAT number", "Numerical CUI", "SAP document ID", "Document code",
        "Document type", "Document date", "Due date", "Document fiscal year", "Status document", "Reference ID",
        "Order ID", "Clearing document", "Clearing document year", "Document amount", "Credit", "Debit",
        "Balance", "Document currency", "Marketplace Platform", "Marketplace company", "Company code",
        "Amount in local company currency", "Local company currency"]


def row(code, typ, date, ref, amount, clearing="4100000001", platform="MKTP eMAG RO"):
    return [1, "Test PFA", 1, 1, 9000, code, typ, date, date, 2027, "Closed", ref, None, clearing,
            2027 if clearing else None, amount, min(amount, 0), max(amount, 0), amount, "RON", platform,
            "Test FS", "RO25", amount, "RON"]


def xlsx(rows, inline=False):
    """A minimal .xlsx like eMAG's export (shared strings; numbers as numbers)."""
    strings, out = [], []

    def cell(r, c, v):
        ref = "%s%d" % (chr(65 + c) if c < 26 else "A" + chr(65 + c - 26), r)
        if v is None:
            return '<c r="%s"/>' % ref
        if isinstance(v, (int, float)):
            return '<c r="%s"><v>%s</v></c>' % (ref, v)
        if inline:
            return '<c r="%s" t="inlineStr"><is><t>%s</t></is></c>' % (ref, escape(v))
        strings.append(v)
        return '<c r="%s" t="s"><v>%d</v></c>' % (ref, len(strings) - 1)
    for i, r in enumerate(rows, 1):
        out.append('<row r="%d">%s</row>' % (i, "".join(cell(i, c, v) for c, v in enumerate(r))))
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet %s><sheetData>%s</sheetData></worksheet>' % (ns, "".join(out)))
        z.writestr("xl/sharedStrings.xml", '<sst %s>%s</sst>' % (
            ns, "".join("<si><t>%s</t></si>" % escape(x) for x in strings)))
    return buf.getvalue()


BAL0 = [None] * 15 + ["Initial balance 2026-01-01", 0.0, 0.0, 0.0, "RON"]
BAL1 = [None] * 15 + ["Actual balance 2026-12-09", -10.0, 10.0, 0.0, "RON"]

STATEMENT = [HEAD, BAL0,
             row("DM", "Factura (DM)", "2026-12-02", "C-MKTP-100", 20.5),
             row("DH", "Stornare factura (DH)", "2026-12-02", "C-MKTP-101", -2.5),
             row("KD", "Incasare card online (KD)", "2026-11-18", 500000001, -100.0),
             row("P6", "Incasare Revolving (P6)", "2026-11-15", 500000002, -50.0, platform=None),
             row("ZC", "Restituire card online (ZC)", "2026-11-25", 500000003, 30.0),
             row("KD", "Incasare card online (KD)", "2026-11-20", 500000009, -40.0),
             row("ZP", "Compensare la payout (ZP)", "2026-12-07", None, 60.0),
             row("ZP", "Compensare la payout (ZP)", "2026-12-07", None, 52.0),
             row("KD", "Incasare card online (KD)", "2026-12-08", 500000004, -25.0, clearing=None),
             BAL1]


def data():
    def order(oid, emag_id, status="Delivered", country=None):
        em = {"id": emag_id}
        if country:
            em["country"] = country
        return {"id": oid, "orderDate": "2026-11-10", "status": status, "emag": em,
                "items": [{"product": "Thing %s" % oid, "quantity": 1, "itemSellPrice": 10}]}
    return {"orders": [order("a", 500000001), order("b", 500000002, country="ro"),
                       order("c", 500000003, status="Returned"), order("h", 500000009, country="hu")],
            "expenses": [{"date": "2026-11-30", "item": "Other", "cost": 99}]}


class ParseTest(unittest.TestCase):
    def test_groups_rows_by_payout(self):
        res = payouts.parse(xlsx(STATEMENT))
        self.assertEqual(res["open"], 1)
        p, = res["payouts"]
        self.assertEqual(p["id"], "2027-4100000001")
        self.assertEqual(p["date"], "2026-12-07")
        self.assertEqual(p["total"], 112.0)
        self.assertEqual(p["country"], "ro")
        self.assertEqual([r["ref"] for r in p["collections"]], ["500000001", "500000002", "500000009"])
        self.assertEqual(p["collections"][0]["amount"], 100.0)
        self.assertEqual(p["refunds"][0]["amount"], 30.0)
        self.assertEqual([(r["ref"], r["amount"]) for r in p["invoices"]], [("C-MKTP-100", 20.5), ("C-MKTP-101", -2.5)])

    def test_inline_strings_and_dates(self):
        rows = [HEAD, row("KD", "Incasare card online (KD)", "18.11.2026", "500000001", -1.0),
                row("ZP", "Compensare la payout (ZP)", 46363, None, 1.0)]
        p, = payouts.parse(xlsx(rows, inline=True))["payouts"]
        self.assertEqual(p["collections"][0]["date"], "2026-11-18")
        self.assertEqual(p["date"], "2026-12-07")      # Excel serial 46363

    def test_not_a_statement(self):
        with self.assertRaises(payouts.PayoutError):
            payouts.parse(b"not a zip")
        with self.assertRaises(payouts.PayoutError):
            payouts.parse(xlsx([["Some", "Other", "Sheet"], [1, 2, 3]]))

    def test_values(self):
        self.assertEqual(payouts._text(500012345.0), "500012345")
        self.assertEqual(payouts._text("5.00012345E8"), "500012345")
        self.assertEqual(payouts._num("1.234,56"), 1234.56)
        self.assertEqual(payouts._num("-35,67"), -35.67)
        self.assertEqual(payouts._code({"type": "Incasare card online (KD)"}), "KD")
        self.assertEqual(payouts._country({"platform": "MKTP eMAG HU"}), "hu")


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.parsed = payouts.parse(xlsx(STATEMENT))

    def test_preview_states(self):
        pv = payouts.preview(self.parsed, data())
        p, = pv["payouts"]
        st = {r["ref"]: (r["kind"], r["state"]) for r in p["orders"]}
        self.assertEqual(st["500000001"], ("collection", "new"))
        self.assertEqual(st["500000002"], ("collection", "new"))
        self.assertEqual(st["500000003"], ("refund", "new"))
        self.assertEqual(st["500000009"], ("collection", "missing"))   # an HU order, statement is RO
        self.assertEqual({r["ref"]: r["state"] for r in p["invoices"]}, {"C-MKTP-100": "new", "C-MKTP-101": "new"})

    def test_apply_marks_paid_and_is_idempotent(self):
        d = data()
        res = payouts.apply(self.parsed, d, expenses=["C-MKTP-100"], now=1)
        self.assertEqual((res["marked"], res["refunds"], res["expenses"]), (2, 1, 1))
        a = d["orders"][0]
        self.assertEqual(a["paid"], {"date": "2026-12-07", "payout": "2027-4100000001", "amount": 100.0,
                                     "country": "ro"})
        self.assertEqual(d["orders"][2]["paid"]["refund"]["amount"], 30.0)
        self.assertNotIn("paid", d["orders"][3])
        exp = d["expenses"][-1]
        self.assertEqual((exp["date"], exp["cost"], exp["emagInvoice"]), ("2026-12-07", 20.5, "C-MKTP-100"))
        self.assertIn("commission", exp["item"])
        self.assertEqual(d["payouts"][0]["orders"], 3)
        again = payouts.apply(self.parsed, d, expenses=["C-MKTP-100"], now=2)
        self.assertEqual((again["marked"], again["refunds"], again["expenses"]), (0, 0, 0))
        self.assertEqual(len(d["payouts"]), 1)
        self.assertEqual(sum(1 for e in d["expenses"] if e.get("emagInvoice")), 1)
        pv = payouts.preview(self.parsed, d)
        self.assertTrue(pv["payouts"][0]["imported"])

    def test_invoice_already_an_expense(self):
        d = data()
        d["expenses"].append({"date": "2026-12-03", "item": "eMAG commission C-MKTP-100", "cost": 20.5})
        d["expenses"].append({"date": "2026-12-01", "item": "Fee", "cost": -2.5})
        st = {r["ref"]: r["state"] for r in payouts.preview(self.parsed, d)["payouts"][0]["invoices"]}
        self.assertEqual(st, {"C-MKTP-100": "exists", "C-MKTP-101": "maybe"})
        res = payouts.apply(self.parsed, d, expenses=["C-MKTP-100"])
        self.assertEqual(res["expenses"], 0)

    def test_payout_without_date_needs_one(self):
        rows = [HEAD, row("KD", "Incasare card online (KD)", None, 500000001, -100.0)]
        parsed = payouts.parse(xlsx(rows))
        pv = payouts.preview(parsed, data())
        self.assertTrue(pv["payouts"][0]["needsDate"])
        with self.assertRaises(payouts.PayoutError):
            payouts.apply(parsed, data())
        d = data()
        payouts.apply(parsed, d, dates={"2027-4100000001": "2026-12-07"})
        self.assertEqual(d["orders"][0]["paid"]["date"], "2026-12-07")

    def test_moved_to_another_payout(self):
        d = data()
        d["orders"][0]["paid"] = {"date": "2026-11-20", "payout": "2027-4100000000"}
        st = {r["ref"]: r["state"] for r in payouts.preview(self.parsed, d)["payouts"][0]["orders"]}
        self.assertEqual(st["500000001"], "moved")

    def test_store_wrapper(self):
        class Store:
            def __init__(self):
                self.d = data()

            def read(self):
                return self.d

            def mutate(self, fn):
                return fn(self.d)
        s = Store()
        body = {"file": "data:application/octet-stream;base64," + base64.b64encode(xlsx(STATEMENT)).decode()}
        self.assertTrue(payouts.Payouts(s).preview(body)["ok"])
        self.assertEqual(payouts.Payouts(s).apply(body)["marked"], 2)
        with self.assertRaises(payouts.PayoutError):
            payouts.Payouts(s).preview({})


class MoreTypesTest(unittest.TestCase):
    def test_cod_ropay_voucher_offset_and_open(self):
        rows = [HEAD,
                row("KX", "Incasare ramburs (KX)", "2026-09-01", 500000001, -60.0),
                row("KM", "Decont voucher (KM)", "2026-09-01", 500000001, -5.0),
                row("KM", "Decont voucher (KM)", "2026-09-02", "V-MKTP-1", -3.0),
                row("ZP", "Compensare la payout (ZP)", "2026-09-17", None, 68.0),
                # settled inside eMAG: no ZP row, date = latest document date
                row("LF", "Incasare RoPay (LF)", "2026-10-08", 500000002, -35.0, clearing="230000001"),
                row("C2", "Notificare transfer datorii (C2)", "2026-10-09", "0230000001", 35.0,
                    clearing="230000001"),
                # clearing document 0 = not cleared yet
                row("KX", "Incasare ramburs (KX)", "2026-12-03", 500000009, -11.0, clearing=0)]
        parsed = payouts.parse(xlsx(rows))
        self.assertEqual(parsed["open"], 1)
        pay, off = parsed["payouts"]
        self.assertFalse(pay["offset"])
        self.assertEqual([r["ref"] for r in pay["collections"]], ["500000001", "500000001"])
        self.assertEqual([r["ref"] for r in pay["other"]], ["V-MKTP-1"])
        self.assertTrue(off["offset"])
        self.assertEqual(off["date"], "2026-10-09")
        d = data()
        res = payouts.apply(parsed, d)
        self.assertEqual(res["marked"], 2)
        self.assertEqual(d["orders"][0]["paid"]["amount"], 65.0)      # COD + voucher add up
        self.assertEqual(d["orders"][0]["paid"]["date"], "2026-09-17")
        self.assertEqual(d["orders"][1]["paid"]["date"], "2026-10-09")
        payouts.apply(parsed, d)
        self.assertEqual(d["orders"][0]["paid"]["amount"], 65.0)      # re-import changes nothing
        self.assertTrue(d["orders"][1]["paid"]["offset"])
        self.assertNotIn("offset", d["orders"][0]["paid"])
        self.assertTrue(next(p for p in d["payouts"] if p["id"] == off["id"])["offset"])

    OFFSET = [HEAD,
              row("LF", "Incasare RoPay (LF)", "2026-10-08", 500000001, -35.0, clearing="230000001"),
              row("C2", "Notificare transfer datorii (C2)", "2026-10-09", "0230000001", 35.0,
                  clearing="230000001")]
    REAL = [HEAD,
            row("KD", "Incasare card online (KD)", "2026-10-08", 500000001, -35.0),
            row("ZP", "Compensare la payout (ZP)", "2026-10-20", None, 35.0)]

    def test_offset_group_never_replaces_a_real_payout(self):
        off, real = payouts.parse(xlsx(self.OFFSET)), payouts.parse(xlsx(self.REAL))
        for first, second in ((real, off), (off, real)):
            d = data()
            payouts.apply(first, d)
            if first is real:
                st = payouts.preview(off, d)["payouts"][0]["orders"][0]["state"]
                self.assertEqual(st, "kept")
            payouts.apply(second, d)
            paid = d["orders"][0]["paid"]
            self.assertEqual((paid["date"], paid["payout"]), ("2026-10-20", "2027-4100000001"))
            self.assertNotIn("offset", paid)

    def test_offset_group_does_not_replace_a_collection_entered_elsewhere(self):
        d = data()
        d["orders"][0]["paid"] = {"date": "2026-01-05", "payout": "2026-4100000099", "amount": 35.0,
                                  "source": "StartCo collection"}
        res = payouts.apply(payouts.parse(xlsx(self.OFFSET)), d)
        self.assertEqual(res["marked"], 0)
        self.assertEqual(d["orders"][0]["paid"]["date"], "2026-01-05")

    def test_offset_group_moves_an_older_offset(self):
        d = data()
        d["orders"][0]["paid"] = {"date": "2026-09-01", "payout": "2026-230000000", "offset": True}
        st = payouts.preview(payouts.parse(xlsx(self.OFFSET)), d)["payouts"][0]["orders"][0]["state"]
        self.assertEqual(st, "moved")


class ImageTest(unittest.TestCase):
    def test_every_server_module_is_copied_into_the_image(self):
        """server.py imports these modules; the Dockerfile COPY line must list each one."""
        here = os.path.join(os.path.dirname(__file__), "..")
        src = open(os.path.join(here, "server.py"), encoding="utf-8").read()
        docker = open(os.path.join(here, "Dockerfile"), encoding="utf-8").read()
        import re
        mods = set(re.findall(r"^import (\w+)  # noqa: E402", src, re.M))
        self.assertIn("payouts", mods)
        copied = set(re.findall(r"(\w+)\.py", " ".join(l for l in docker.splitlines() if l.startswith("COPY"))))
        self.assertEqual(sorted(m for m in mods if os.path.exists(os.path.join(here, m + ".py")) and m not in copied), [])


if __name__ == "__main__":
    unittest.main()
