"""Packaging EPR: the calc block of the Packaging page (run in node) and the monthly AFM reminder.

All figures are made up (public repo).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import epr  # noqa: E402

TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "build", "app_template.html")
START = "/* ==== EPR calc"
END = "/* ==== end EPR calc ==== */"
NODE = shutil.which("node")


def run(expr, ctx=""):
    with open(TEMPLATE, encoding="utf-8") as f:
        s = f.read()
    i = s.index(START)
    js = s[i:s.index(END, i)] + "\n" + ctx + "\nprocess.stdout.write(JSON.stringify(" + expr + "));\n"
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


CTX = """
const e=eprFix({kits:[{id:'s',name:'Small',parts:{paper:60,plastic:10}},{id:'b',name:'Big',parts:{paper:150,plastic:20}}],
  defaultKit:'s',noPackaging:['Local']});
const products=[{code:'A',name:'Lamp'},{code:'B',name:'Lantern',eprKit:'b'},
  {code:'P',name:'Pack',isPack:true,components:[{code:'A',qty:1},{code:'B',qty:1}]}];
const o=(date,status,platform,items,country)=>({orderDate:date,status,platform,items:items.map(n=>({product:n,quantity:1})),
  emag:country?{country}:undefined});
const orders=[
  o('2026-03-02','Delivered','Emag 21',['Lamp'],'ro'),
  o('2026-03-20','Returned','OLX',['Lamp','Lantern']),
  o('2026-03-21','Cancelled','Emag 21',['Lamp'],'ro'),
  o('2026-03-22','In Progress','Emag 21',['Lamp'],'ro'),
  o('2026-03-23','Delivered','Local',['Lantern']),
  o('2026-04-01','Shipped','Emag 21',['Pack'],'hu'),
  o('2025-12-30','Delivered','Emag 21',['Lamp'],'ro')];
"""


@unittest.skipUnless(NODE, "node is not installed")
class EprCalcTests(unittest.TestCase):
    def test_parcels_by_country_and_month_with_the_biggest_kit(self):
        r = run("eprMonths(orders,products,e,2026)", CTX)
        # March RO: the eMAG lamp (small) + the returned OLX order (lamp + lantern -> big kit);
        # cancelled, in progress and Local orders are left out, 2025 is another year
        self.assertEqual(r["RO"]["2026-03"], {"parcels": 2, "g": {"paper": 210, "plastic": 30}})
        # a pack without its own kit ships in the biggest kit of its products
        self.assertEqual(r["HU"]["2026-04"], {"parcels": 1, "g": {"paper": 150, "plastic": 20}})
        self.assertEqual(sorted(r), ["HU", "RO"])

    def test_contribution_is_rate_on_the_target_share(self):
        # 12 kg cardboard x 75% x 2 lei + 2 kg plastic x 50% x 2 lei
        r = run("eprContribution({paper:12000,plastic:2000},eprFix({}))")
        self.assertEqual(r["total"], 20)
        self.assertEqual([x["owed"] for x in r["rows"]], [18, 2])
        # targets and rate can be changed
        r = run("eprContribution({paper:1000},eprFix({rate:3,targets:{paper:80}}))")
        self.assertEqual(r["total"], 2.4)

    def test_etax_rows_use_etax_names_and_whole_kg(self):
        r = run("eprEtaxRows({paper:1860,plastic:310,aluminium:0})")
        self.assertEqual(r, [{"material": "paper", "etax": "hârtie/carton", "type": "1,86", "kept": 2}])   # plastic 0,31 -> 0 kg: no line
        self.assertEqual(run("eprEtaxRows({plastic:520})")[0]["kept"], 1)
        self.assertEqual(run("eprEtaxRows({})"), [])

    def test_eee_and_batteries_by_month(self):
        ctx = CTX + """
products[0].materials=[{invId:'tl',qty:1}];                       // Lamp: 1 tea light
products.push({code:'C',name:'Creeper',materials:[{invId:'kit',qty:1}]});
products.push({code:'M',name:'Mood lamp'});
products[2].materials=[{invId:'tl',qty:3}];                       // Pack: 3 tea lights of its own
e.eee={parts:[{id:'t',name:'Tea light',invId:'tl',eeeG:12,batteryG:3,batteryType:'CR2032',cat:'5',declare:true},
  {id:'k',name:'LED kit',invId:'kit',eeeG:58,cat:'5',declare:true},
  {id:'c',name:'Cord set',eeeG:90,cat:'5',declare:true,extra:{M:1}},
  {id:'b',name:'Bulb (bought in RO)',eeeG:40,cat:'3',declare:false,extra:{M:1}}]};
orders.push(o('2026-03-24','Delivered','Local',['Mood lamp']));
orders.push(o('2026-03-25','Shipped','Emag 21',['Creeper'],'bg'));
orders.push({orderDate:'2026-03-26',status:'Delivered',platform:'OLX',items:[{product:'Pack',quantity:2}]});
"""
        r = run("eeeMonths(orders,products,eprFix(e),2026)", ctx)
        m = r["RO"]["2026-03"]
        # Lamp delivered (1) + Lamp in progress/cancelled not counted + returned OLX order (Lamp+Lantern: 1) + 2 packs x 3
        self.assertEqual(m["units"], {"t": 8, "c": 1})
        self.assertEqual(m["eee"], {"5": 8 * 12 + 90})
        self.assertEqual(m["bat"], {"CR2032": 24})
        self.assertEqual(m["batN"], {"CR2032": 8})
        self.assertEqual(r["BG"]["2026-03"]["eee"], {"5": 58})
        self.assertNotIn("2025-12", r["RO"])
        self.assertEqual(run("eeeMonths(orders,products,eprFix({}),2026)", ctx), {})

    def test_eee_defaults(self):
        r = run("eprFix({}).eee")
        self.assertEqual(r, {"parts": [], "startMonth": ""})

    def test_next_month_to_file(self):
        self.assertEqual(run("eprNextToFile(eprFix({startMonth:'2026-11'}),'2026-12')"), "2026-11")
        self.assertEqual(run("eprNextToFile(eprFix({startMonth:'2026-11',filed:{'2026-11':{date:'x'}}}),'2026-12')"), "")
        self.assertEqual(run("eprNextToFile(eprFix({startMonth:'2026-11',filed:{'2026-11':{date:'x'}}}),'2027-02')"), "2026-12")
        self.assertEqual(run("eprNextToFile(eprFix({}),'2027-02')"), "")

    def test_defaults_and_due_dates(self):
        r = run("[eprFix(null).defaultKit,eprFix({kits:[{id:'x',parts:{}}],defaultKit:'gone'}).defaultKit,"
                "eprDue('2026-11'),eprDue('2026-12'),eprKitGrams({parts:{paper:60,plastic:10}})]")
        self.assertEqual(r, ["kbox", "x", "2026-12-25", "2027-01-25", 70])


class FakeStore:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, title, message, tag=None):
        self.sent.append(message)


def day(y, m, d):
    return time.struct_time((y, m, d, 10, 0, 0, 0, 1, -1))


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "epr.json")
        self.data = {"epr": {"startMonth": "2026-11", "filed": {}}}
        self.clock = [day(2026, 12, 17)]
        self.n = FakeNotifier()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def rem(self):
        return epr.Reminder(FakeStore(self.data), self.n, self.path, now=lambda: self.clock[0])

    def test_reminds_on_the_18th_23rd_25th_and_once_late(self):
        r = self.rem()
        self.assertIsNone(r.check())                          # 17th: nothing yet
        for d in (18, 19, 23, 24, 25, 26, 28):
            self.clock[0] = day(2026, 12, d)
            r.check()
        self.assertEqual(len(self.n.sent), 4)
        self.assertIn("November 2026 is due by 25 December 2026", self.n.sent[0])
        self.assertIn("was due on 25 December 2026", self.n.sent[3])

    def test_reminder_says_where_to_file(self):
        self.clock[0] = day(2026, 12, 18)
        text = self.rem().check()
        self.assertIn("File it on https://online.afm.ro", text)
        self.assertIn("Mark it filed there once sent.", text)

    def test_filed_month_or_no_start_means_no_reminder(self):
        self.clock[0] = day(2026, 12, 20)
        self.data["epr"]["filed"]["2026-11"] = {"date": "2026-12-10"}
        self.assertIsNone(self.rem().check())
        self.data["epr"] = {"startMonth": "", "filed": {}}
        self.assertIsNone(self.rem().check())
        self.data.pop("epr")
        self.assertIsNone(self.rem().check())

    def test_december_mentions_the_yearly_contribution_and_older_open_months(self):
        self.clock[0] = day(2027, 1, 18)
        text = self.rem().check()
        self.assertIn("December 2026 is due by 25 January 2027", text)
        self.assertIn("yearly packaging contribution", text)
        self.assertIn("Also not marked filed: November 2026", text)

    def test_state_survives_a_restart(self):
        self.clock[0] = day(2026, 12, 18)
        self.rem().check()
        self.assertIsNone(self.rem().check())                 # new instance, same day: not repeated
        self.assertEqual(len(self.n.sent), 1)

    def test_only_an_older_month_open_gets_one_late_reminder(self):
        self.clock[0] = day(2027, 1, 20)
        self.data["epr"]["filed"]["2026-12"] = {"date": "2027-01-05"}
        r = self.rem()
        text = r.check()
        self.assertIn("November 2026 was due on 25 December 2026", text)
        self.clock[0] = day(2027, 1, 25)
        self.assertIsNone(r.check())


if __name__ == "__main__":
    unittest.main()
