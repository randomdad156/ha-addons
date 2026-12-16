"""How much income an order brings (Orders, dashboard, Taxes): the invoice amount when the order has
an invoice, else products + delivery fee - vouchers. Runs the app's own block in node."""
import json
import os
import shutil
import subprocess
import unittest

TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "build", "app_template.html")
START = "/* ==== order income"
END = "/* ==== end order income ==== */"
NODE = shutil.which("node")
STUBS = ("function orderItems(o){return o.items||[];}"
         "function fmt(n){return (+n).toFixed(2);}"
         "function escapeHtml(s){return String(s);}"
         "function roDate(d){return d.split('-').reverse().join('.');}\n")


def run(expr):
    with open(TEMPLATE, encoding="utf-8") as f:
        s = f.read()
    i = s.index(START)
    js = STUBS + s[i:s.index(END, i)] + "\nprocess.stdout.write(JSON.stringify(" + expr + "));\n"
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


ITEMS = "items:[{product:'Lamp',quantity:1,itemSellPrice:35.76}]"


@unittest.skipUnless(NODE, "node is not installed")
class OrderIncomeTests(unittest.TestCase):
    def test_products_only(self):
        self.assertAlmostEqual(run("orderIncome({%s})" % ITEMS), 35.76)

    def test_delivery_fee_and_voucher_count(self):
        # lamp fully covered by a voucher, 10 lei delivery: the customer paid 10
        self.assertAlmostEqual(run("orderIncome({%s,charges:{shipping:10,voucher:-35.76}})" % ITEMS), 10)
        self.assertAlmostEqual(run("orderIncome({%s,charges:{shipping:12.99,voucher:0}})" % ITEMS), 48.75)

    def test_invoice_amount_wins(self):
        self.assertAlmostEqual(run("orderIncome({%s,charges:{shipping:12.99},invoice:{number:'F-AV-20269002',"
                                   "ron:50.1}})" % ITEMS), 50.1)

    def test_manual_invoice_typed_in(self):
        inv = run("manualInvoice(null,' F-AV-20269001 ','2026-12-12','36,6',40,[])")
        self.assertEqual(inv, {"number": "F-AV-20269001", "date": "2026-12-12", "ron": 36.6, "source": "StartCo"})
        self.assertEqual(run("manualInvoice(null,'X 1','2026-12-12','',32.94,[]).ron"), 32.94)   # blank = customer pays
        self.assertEqual(run("manualInvoice(null,'X 1','2026-12-12','0',32.94,[]).ron"), 0)     # voucher paid it all

    def test_manual_invoice_blank_number_means_none(self):
        self.assertIsNone(run("manualInvoice({number:'X 1',ron:5,source:'StartCo'},'  ','2026-12-12','5',5,[])"))

    def test_manual_invoice_storno(self):
        prev = "{number:'X 1',ron:5,source:'StartCo',storno:{number:'X 2',date:'2026-12-01',ron:-5,note:'k'}}"
        st = run("manualInvoice(%s,'X 1','2026-12-12','6',5,[],'X 2','2026-12-02').storno" % prev)
        self.assertEqual(st, {"number": "X 2", "date": "2026-12-02", "ron": -6, "note": "k"})   # same storno keeps the rest
        self.assertNotIn("storno", run("manualInvoice(%s,'X 1','2026-12-12','6',5,[],'','')" % prev))   # cleared
        self.assertEqual(run("manualInvoice(null,'X 1','2026-12-12','6',5,[],'X 3','2026-12-14').storno.ron"), -6)
        self.assertIn("own number", run("manualInvoice(null,'X 1','2026-12-12','6',5,[],'X 1','2026-12-14').error"))
        self.assertIn("storno date", run("manualInvoice(null,'X 1','2026-12-12','6',5,[],'X 3','').error"))

    def test_manual_invoice_errors(self):
        self.assertIn("another order", run("manualInvoice(null,'X 1','2026-12-12','5',5,['X 1']).error"))
        self.assertIn("date", run("manualInvoice(null,'X 1','','5',5,[]).error"))
        self.assertIn("0 or more", run("manualInvoice(null,'X 1','2026-12-12','-3',5,[]).error"))
        self.assertIn("0 or more", run("manualInvoice(null,'X 1','2026-12-12','abc',5,[]).error"))
        self.assertIn("Atelier", run("manualInvoice({number:'F-AV-20270001',source:'Atelier'},'X','2027-01-02','1',1,[]).error"))

    def test_invoice_without_lei_amount_falls_back(self):
        self.assertAlmostEqual(run("orderIncome({%s,invoice:{number:'X 1',ron:''}})" % ITEMS), 35.76)

    def test_foreign_startco_invoice_is_not_taken_as_lei(self):
        self.assertAlmostEqual(run("orderIncome({%s,emag:{invoice:{series:'F-AV-2026',number:3,total:2320.8,"
                                   "currency:'HUF'}}})" % ITEMS), 35.76)
        self.assertAlmostEqual(run("orderIncome({%s,emag:{invoice:{series:'F-AV-2026',number:4,total:40,"
                                   "currency:'RON'}}})" % ITEMS), 40)

    def test_line_under_the_total(self):
        line = run("chargesLine({%s,charges:{shipping:10,voucher:-35.76},invoice:{number:'F-AV-20269001',ron:10}})"
                   % ITEMS)
        self.assertIn("+10.00 delivery", line)
        self.assertIn("-35.76 voucher", line)
        self.assertIn("F-AV-20269001", line)
        self.assertTrue(line.endswith("10.00</div>"))
        self.assertEqual(run("chargesLine({%s})" % ITEMS), "")


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(NODE, "node is not installed")
class PaidDotTests(unittest.TestCase):
    def test_states(self):
        cases = {
            "{emag:{id:1},status:'Delivered',paid:{date:'2026-12-08',payout:'P1'}}": "paid",
            "{emag:{id:1},status:'Returned',paid:{date:'2026-12-08',refund:{date:'2026-12-10'}}}": "paid",
            "{emag:{id:1},status:'Delivered'}": "unpaid",
            "{emag:{id:1},status:'Shipped'}": "unpaid",
            "{emag:{id:1},status:'Returned'}": "paid",       # nothing to collect
            "{emag:{id:1},status:'Returned',invoice:{number:'X',ron:9}}": "unpaid",                      # needs a storno
            "{emag:{id:1},status:'Returned',invoice:{number:'X',ron:9,storno:{number:'Y'}}}": "paid",
            "{emag:{id:1},status:'Returned',invoice:{number:'X',ron:9},paid:{date:'2026-12-08',refund:{date:'2026-12-10'}}}": "unpaid",
            "{emag:{id:1},status:'Cancelled',invoice:{number:'X',ron:9}}": "unpaid",
            "{emag:{id:1},status:'Returned',invoice:{number:'X',ron:0}}": "paid",                        # 0 lei: nothing to cancel
            "{emag:{id:1},status:'Cancelled'}": "paid",
            "{emag:{id:1},status:'Delivered',invoice:{number:'X',ron:0}}": "paid",   # voucher paid it all
            "{platform:'Vinted',status:'Delivered'}": "paid",  # paid on the spot
            "{platform:'Emag 21',status:'Delivered'}": "paid",  # 2025, before payouts were tracked
            "{platform:'Local',status:'Delivered',paid:{date:'2026-12-01'}}": "paid",
        }
        for order, want in cases.items():
            self.assertEqual(run("payState(%s)" % order), want, order)

    def test_dot(self):
        dot = run("payDot({emag:{id:1},status:'Delivered',paid:{date:'2026-12-08',payout:'P1'}})")
        self.assertIn('class="paydot paid"', dot)
        self.assertIn("Paid 08.12.2026", dot)
        self.assertIn("P1", dot)
        self.assertIn('class="paydot unpaid"', run("payDot({emag:{id:1},status:'Delivered'})"))
        self.assertIn("Not paid yet", run("payDot({emag:{id:1},status:'Delivered'})"))
        self.assertIn("refunded 10.12.2026", run("payDot({emag:{id:1},status:'Returned',paid:{date:'2026-12-08',refund:{date:'2026-12-10'}}})"))
        self.assertIn("Paid on the spot (OLX)", run("payDot({platform:'OLX',status:'Delivered'})"))
        self.assertIn("before Atelier", run("payDot({platform:'Emag 21',status:'Delivered'})"))
        self.assertIn("Returned before", run("payDot({emag:{id:1},status:'Returned'})"))
        self.assertIn("voucher", run("payDot({emag:{id:1},status:'Delivered',invoice:{number:'X',ron:0}})"))
        self.assertIn("X needs a storno", run("payDot({emag:{id:1},status:'Returned',invoice:{number:'X',ron:9}})"))


@unittest.skipUnless(NODE, "node is not installed")
class ReturnLineTests(unittest.TestCase):
    def test_open_and_closed(self):
        self.assertTrue(run("returnOpen({rma:{status:2}})"))
        self.assertTrue(run("returnOpen({rma:{status:6}})"))
        self.assertFalse(run("returnOpen({rma:{status:7}})"))
        self.assertFalse(run("returnOpen({})"))

    def test_line_shows_type_status_and_reason(self):
        line = run("returnLine({id:'a',rma:{id:5,status:2,statusText:'New',type:3,typeText:'refund',"
                   "reason:'Produsul nu corespunde descrierii'}})")
        self.assertIn("Refund", line)
        self.assertIn("New", line)
        self.assertIn("Produsul nu corespunde descrierii", line)
        self.assertIn("rmaline open", line)
        self.assertEqual(run("returnLine({id:'b'})"), "")


@unittest.skipUnless(NODE, "node is not installed")
class PickupLineTests(unittest.TestCase):
    def test_pickup_line(self):
        self.assertIn("Courier pickup · have it ready", run("pickupLine({status:'In Progress',emag:{awb:{pickup:true}}})"))
        self.assertNotIn("have it ready", run("pickupLine({status:'Delivered',emag:{awb:{pickup:true}}})"))
        self.assertEqual(run("pickupLine({status:'In Progress',emag:{awb:{number:'X'}}})"), "")


@unittest.skipUnless(NODE, "node is not installed")
class StockBadgeTests(unittest.TestCase):
    def test_limit_defaults_to_3(self):
        self.assertEqual(run("stockLimit({})"), 3)
        self.assertEqual(run("stockLimit({productLowStock:0})"), 0)

    def test_badges(self):
        self.assertEqual(run("stockState({emagStock:{value:0}},3)"), "out")
        self.assertEqual(run("stockState({emagStock:{value:3}},3)"), "low")
        self.assertEqual(run("stockState({emagStock:{value:4}},3)"), "ok")
        self.assertEqual(run("stockBadge({name:'x'},3)"), "")
        self.assertIn("Out of stock", run("stockBadge({emagStock:{value:0}},3)"))
        self.assertIn("5 in stock", run("stockBadge({emagStock:{value:5}},3)"))


@unittest.skipUnless(NODE, "node is not installed")
class DeclaredExpenseTests(unittest.TestCase):
    def test_only_declared_and_deductible_count(self):
        self.assertTrue(run("expenseCounted({startcoDoc:'C-MKTP-1'})"))
        self.assertFalse(run("expenseCounted({emagInvoice:'C-MKTP-1'})"))           # paid by offset, not in StartCo
        self.assertFalse(run("expenseCounted({docNumber:'FCT 1'})"))                 # typed, not linked yet
        self.assertFalse(run("expenseCounted({startcoDoc:'X',startcoMissing:true})"))
        self.assertFalse(run("expenseCounted({startcoDoc:'X',nonDeductible:true})"))
        self.assertFalse(run("expenseCounted({startcoDoc:'X',review:true})"))          # waits for approval
        self.assertEqual(run("expenseWhy({startcoDoc:'X',review:true})"), "waiting for approval")
        self.assertTrue(run("expenseCounted({efactura:'123'})"))

    def test_reason(self):
        self.assertEqual(run("expenseWhy({startcoDoc:'X'})"), "")
        self.assertIn("not declared", run("expenseWhy({})"))
        self.assertIn("no longer", run("expenseWhy({startcoDoc:'X',startcoMissing:true})"))
        self.assertIn("not deductible", run("expenseWhy({startcoDoc:'X',nonDeductible:true})"))
