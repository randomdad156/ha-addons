"""PFA registers (payments register, fiscal register, sales journal): runs the app's own blocks in node.
Synthetic data only."""
import json
import os
import shutil
import subprocess
import unittest

TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "build", "app_template.html")
BLOCKS = (("/* ==== order income", "/* ==== end order income ==== */"),
          ("/* ==== registers", "/* ==== end registers ==== */"))
NODE = shutil.which("node")
STUBS = ("function orderItems(o){return o.items||[];}"
         "function fmt(n){return (+n).toFixed(2);}"
         "function escapeHtml(s){return String(s);}"
         "function roDate(d){return d.split('-').reverse().join('.');}"
         "function orderIncomeDate(o){return (o.paid&&o.paid.date)||o.orderDate;}"
         "function yearOf(iso){return iso?parseInt(iso.slice(0,4),10):null;}\n")

ORDERS = """[
 {id:'o1',orderDate:'2027-01-03',status:'Delivered',pointOfContact:'Ana',emag:{id:1},items:[{quantity:1,itemSellPrice:40}],
  paid:{date:'2027-01-15',payout:'P1'},invoice:{number:'F-AV-20270001',date:'2027-01-04',ron:50,collected:{date:'2027-01-15'}}},
 {id:'o2',orderDate:'2027-01-20',status:'Delivered',pointOfContact:'Bob',emag:{id:2,country:'bg'},items:[{quantity:1,itemSellPrice:30}],
  paid:{date:'2027-02-01',payout:'P2'},invoice:{number:'F-AV-20270002',date:'2027-01-21',ron:30,currency:'EUR',total:6.02,
  storno:{number:'F-AV-20270003',date:'2027-01-25',ron:-30}}},
 {id:'o3',orderDate:'2027-02-10',status:'Delivered',pointOfContact:'Cash buyer',items:[{quantity:2,itemSellPrice:10}],payMethod:'cash'},
 {id:'o4',orderDate:'2027-02-11',status:'Cancelled',items:[{quantity:1,itemSellPrice:99}]},
 {id:'o5',orderDate:'2026-12-30',status:'Delivered',emag:{id:5},items:[{quantity:1,itemSellPrice:15}],paid:{date:'2027-01-05',payout:'P0'},
  invoice:{number:'F-AV-20260200',date:'2026-12-30',ron:15}}
]"""
EXPENSES = """[
 {date:'2027-01-15',item:'eMAG commission C-MKTP-1',category:'eMAG fees',cost:5,emagInvoice:'C-MKTP-1',startcoDoc:'C-MKTP-1',
  notes:'Paid by offset in eMAG payout P1 (invoice date 2027-01-10).'},
 {date:'2027-01-15',item:'Boxes',category:'Packaging',cost:20,startcoDoc:'R 1',notes:'From StartCo: R 1, ROGRI SRL.'},
 {date:'2027-02-02',item:'Book',category:'Other',cost:45,startcoDoc:'B 2',nonDeductible:true,payMethod:'cash'},
 {date:'2027-02-03',item:'Filament',category:'Materials',cost:80},
 {date:'2027-02-04',item:'eMAG fee',category:'eMAG fees',cost:3,emagInvoice:'D-MKTP-2',startcoDoc:'D-MKTP-2',review:true},
 {date:'2027-02-05',item:'Wrong bill',category:'Other',cost:9,startcoDoc:'X 9',review:false,rejected:1,nonDeductible:true}
]"""
COUNTS = "o=>['Delivered','Shipped'].includes(o.status)"


def run(expr):
    with open(TEMPLATE, encoding="utf-8") as f:
        s = f.read()
    js = STUBS
    for a, b in BLOCKS:
        i = s.index(a)
        js += s[i:s.index(b, i)] + "\n"
    js += "const ORDERS=%s,EXPENSES=%s,COUNTS=%s;\nprocess.stdout.write(JSON.stringify(%s));\n" % (
        ORDERS, EXPENSES, COUNTS, expr)
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class CashbookTests(unittest.TestCase):
    def book(self):
        return run("regCashbook(ORDERS,EXPENSES,2027,COUNTS)")

    def test_rows_by_date_receipts_first(self):
        b = self.book()
        self.assertEqual([(r["n"], r["date"], r["kind"]) for r in b["rows"]], [
            (1, "2027-01-05", "in"),       # o5: 2026 order paid in 2027 counts in 2027
            (2, "2027-01-15", "in"), (3, "2027-01-15", "out"), (4, "2027-01-15", "out"),
            (5, "2027-02-01", "in"), (6, "2027-02-02", "out"), (7, "2027-02-10", "in")])

    def test_what_is_left_out(self):
        texts = " ".join(r["text"] for r in self.book()["rows"])
        self.assertNotIn("Filament", texts)        # not declared
        self.assertNotIn("eMAG fee", texts)         # waiting for approval
        self.assertNotIn("Wrong bill", texts)       # rejected
        self.assertNotIn("comanda o4", texts)       # cancelled order

    def test_documents_and_texts(self):
        rows = {r["n"]: r for r in self.book()["rows"]}
        self.assertEqual(rows[2]["doc"], "Aviz plată eMAG P1")
        self.assertIn("factura F-AV-20270001 – Ana", rows[2]["text"])
        self.assertEqual(rows[3]["doc"], "Factura C-MKTP-1")
        self.assertIn("compensat în plata eMAG", rows[3]["text"])
        self.assertIn("– ROGRI SRL", rows[4]["text"])                  # supplier from the StartCo note
        self.assertIn("(6.02 EUR)", rows[5]["text"])                   # foreign currency in the text
        self.assertIn("fără factură", rows[7]["text"])
        self.assertEqual(rows[7]["doc"], "Comanda o3")

    def test_cash_and_bank_totals(self):
        b = self.book()
        self.assertEqual(b["year"], {"inCash": 20, "inBank": 95, "outCash": 45, "outBank": 25})
        self.assertEqual(b["months"]["2027-01"], {"inCash": 0, "inBank": 65, "outCash": 0, "outBank": 25})
        self.assertEqual(b["months"]["2027-02"], {"inCash": 20, "inBank": 30, "outCash": 45, "outBank": 0})

    def test_receipts_equal_the_taxes_gross(self):
        b = self.book()
        gross = run("ORDERS.filter(o=>COUNTS(o)&&yearOf(orderIncomeDate(o))===2027).reduce((a,o)=>a+orderIncome(o),0)")
        self.assertAlmostEqual(b["year"]["inCash"] + b["year"]["inBank"], gross)


@unittest.skipUnless(NODE, "node is not installed")
class FiscalAndSalesTests(unittest.TestCase):
    def test_fiscal_register(self):
        f = run("regFiscal({gross:115,expenses:25},expenseDeductions(EXPENSES,2027,115,5))")
        self.assertEqual((f["gross"], f["expenses"], f["net"], f["loss"], f["own"]), (115, 25, 90, 0, True))
        self.assertEqual([(c["type"], c["amount"]) for c in f["full"]], [("stocks", 20), ("services", 5)])
        self.assertEqual(f["limited"], [])
        self.assertFalse(run("regFiscal({gross:115,expenses:99},expenseDeductions(EXPENSES,2027,115,5)).own"))
        self.assertEqual(run("regFiscal({gross:10,expenses:25},{rows:[],total:0}).loss"), 15)

    def test_sales_journal(self):
        j = run("regSales(ORDERS,2027)")
        self.assertEqual([(r["n"], r["number"], r["ron"]) for r in j["rows"]],
                         [(1, "F-AV-20270001", 50), (2, "F-AV-20270002", 30), (3, "F-AV-20270003", -30)])
        self.assertEqual(j["total"], 50)
        self.assertEqual(j["rows"][0]["collected"], "2027-01-15")
        self.assertEqual(j["rows"][1]["cur"], "6.02 EUR")
        self.assertIn("stornare F-AV-20270002", j["rows"][2]["client"])
        self.assertEqual(run("regSales(ORDERS,2026).rows.map(r=>r.number)"), ["F-AV-20260200"])

    def test_csv(self):
        c = run("regCsv(['A','B'],[['x;y',1.5],['q\"',2]])")
        self.assertEqual(c, '﻿A;B\r\n"x;y";1,50\r\n"q""";2,00')


def ex(cost, t, date="2027-03-10", **kw):
    d = dict(date=date, item=t, cost=cost, taxType=t, docNumber="D1")
    d.update(kw)
    return d


def ded(expenses, gross=100000, rate=5, y=2027):
    out = run("expenseDeductions(%s,%d,%s,%s)" % (json.dumps(expenses), y, gross, rate))
    return out, {r["type"]: r for r in out["rows"]}


@unittest.skipUnless(NODE, "node is not installed")
class DeductionTests(unittest.TestCase):
    def test_declared_from_2027_by_document(self):
        self.assertTrue(run("expenseCounted({date:'2027-01-02',docNumber:'F1'})"))
        self.assertTrue(run("expenseCounted({date:'2027-01-02',emagInvoice:'C-1'})"))
        self.assertFalse(run("expenseCounted({date:'2026-12-30',docNumber:'F1'})"))   # StartCo years
        self.assertFalse(run("expenseCounted({date:'2027-01-02'})"))
        self.assertEqual(run("expenseWhy({date:'2027-01-02'})"), "no document number")

    def test_guessed_types_are_fully_deductible(self):
        self.assertEqual(run("[{category:'eMAG fees'},{category:'Shipping'},{category:'Materials'},{category:'Packaging'},"
                             "{category:'Printer'},{category:'Bank'}].map(expenseType)"),
                         ["services", "services", "stocks", "stocks", "other", "bank"])
        self.assertEqual(run("expenseType({category:'Materials',taxType:'car'})"), "car")
        self.assertEqual(run("expenseType({taxType:'nope'})"), "other")
        # a year without set types deducts exactly what was counted before
        self.assertEqual(run("expenseDeductions(EXPENSES,2027,115,0).total"), 25)

    def test_shares(self):
        _, t = ded([ex(200, "car"), ex(100, "car", businessShare=100), ex(300, "utilities", businessShare=20)])
        self.assertEqual((t["car"]["paid"], t["car"]["deductible"]), (300, 200))
        self.assertEqual(t["utilities"]["deductible"], 60)
        self.assertFalse(t["car"]["full"])

    def test_not_deductible(self):
        out, t = ded([ex(50, "sponsorship"), ex(70, "state"), ex(10, "personal"), ex(8, "nondeductible"), ex(5, "stocks")])
        self.assertEqual(out["total"], 5)
        self.assertEqual(t["state"]["paid"], 70)

    def test_eur_caps(self):
        out, t = ded([ex(1500, "pension"), ex(1000, "health"), ex(300, "sport"), ex(800, "pension", date="2027-11-01")], rate=5)
        self.assertEqual(t["pension"]["deductible"], 2000)     # 400 EUR × 5
        self.assertEqual(t["health"]["deductible"], 1000)      # under the cap
        self.assertEqual(t["sport"]["deductible"], 300)        # 100 EUR = 500 lei
        self.assertFalse(out["needRate"])
        out, t = ded([ex(1500, "pension"), ex(5, "stocks")], rate=0)
        self.assertTrue(out["needRate"])
        self.assertEqual((t["pension"]["deductible"], out["total"]), (0, 5))

    def test_percent_of_gross_and_base(self):
        # base = 10,000 - 4,000 other deductibles = 6,000: protocol max 120, scholarship max 300
        _, t = ded([ex(4000, "stocks"), ex(500, "protocol"), ex(1000, "scholarship"), ex(900, "profContrib")], gross=10000)
        self.assertEqual(t["profContrib"]["deductible"], 500)  # 5% of gross
        # profContrib counts in the base: 10,000 - (4,000 + 500) = 5,500
        self.assertEqual(t["protocol"]["deductible"], 110)
        self.assertEqual(t["scholarship"]["deductible"], 275)
        _, t = ded([ex(50, "protocol")], gross=10000)
        self.assertEqual(t["protocol"]["deductible"], 50)

    def test_fixed_asset_amortisation(self):
        laptop = ex(7200, "fixed", date="2027-03-15", lifeMonths=36)      # from April 2027
        self.assertEqual(run("[2027,2028,2029,2030,2031].map(y=>amortYear(%s,y))" % json.dumps(laptop)),
                         [1800, 2400, 2400, 600, 0])
        out, t = ded([laptop], y=2027)
        self.assertEqual((t["fixed"]["paid"], t["fixed"]["deductible"]), (7200, 1800))
        out, t = ded([laptop], y=2028)
        self.assertEqual((t["fixed"]["paid"], t["fixed"]["deductible"]), (0, 2400))
        self.assertEqual(run("amortYear({date:'2027-12-01',cost:3600},2028)"), 1200)   # 36 months by default

    def test_cashbook_keeps_the_full_payment(self):
        b = run("regCashbook([],%s,2027,COUNTS)" % json.dumps([ex(7200, "fixed"), ex(500, "protocol")]))
        self.assertEqual(b["year"]["outBank"], 7700)


if __name__ == "__main__":
    unittest.main()
