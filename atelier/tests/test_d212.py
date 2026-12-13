"""The D212 (Declaratia unica) calculation on the Taxes page.

The functions live in build/app_template.html between the "D212 calc" markers; these tests
cut that block out and run it in node, so they check the exact code the app ships.
"""
import json
import os
import shutil
import subprocess
import unittest

TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "build", "app_template.html")
START = "/* ==== D212 calc"
END = "/* ==== end D212 calc ==== */"
NODE = shutil.which("node")


def calc_block():
    with open(TEMPLATE, encoding="utf-8") as f:
        s = f.read()
    i = s.index(START)
    return s[i:s.index(END, i)]


def run(expr):
    """Evaluate a JS expression after the calc block and return its JSON value."""
    js = calc_block() + "\nprocess.stdout.write(JSON.stringify(" + expr + "));\n"
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class D212Tests(unittest.TestCase):
    def test_pfa_with_salary_plus_rent(self):
        # PFA 5,000 gross / 4,800 expenses with a salary, plus 10,000 lei of rent
        r = run("d212Person({year:2025,pfa:{gross:5000,expenses:4800,lossCarried:0,salaryCovers:true},"
                "rents:[10000],otherIncome:0})")
        p = r["pfa"]
        self.assertEqual((p["net"], p["cas"], p["cassBase"], p["cass"], p["taxable"], p["tax"]),
                         (200, 0, 200, 20, 180, 18))
        self.assertEqual(r["rents"], [{"gross": 10000, "flat": 2000, "net": 8000, "tax": 800}])
        self.assertEqual((r["incomeTax"], r["cass22"], r["total"], r["bonus"]), (818, 0, 838, 25))
        self.assertEqual(r["minWage"], 4050)

    def test_rounds_to_whole_lei_like_the_form(self):
        # net 140 -> CASS 14 -> taxable 126 -> tax 12.6, filed as 13
        p = run("d212Pfa({year:2025,gross:1140,expenses:1000,lossCarried:0,salaryCovers:true})")
        self.assertEqual((p["cass"], p["taxable"], p["tax"]), (14, 126, 13))

    def test_loss_means_no_tax_and_no_cass_and_is_carried_forward(self):
        p = run("d212Pfa({year:2026,gross:1000,expenses:3000,lossCarried:500,salaryCovers:false})")
        self.assertEqual((p["net"], p["loss"], p["cass"], p["cas"], p["tax"]), (0, 2000, 0, 0, 0))
        self.assertEqual(p["lossLeft"], 2500)

    def test_carried_loss_offsets_at_most_70_percent(self):
        p = run("d212Pfa({year:2026,gross:20000,expenses:10000,lossCarried:9000,salaryCovers:true})")
        self.assertEqual((p["lossUsed"], p["netRecalc"], p["lossLeft"]), (7000, 3000, 2000))
        # CASS is on the profit before losses; the tax base is after them
        self.assertEqual((p["cass"], p["taxable"], p["tax"]), (1000, 2000, 200))

    def test_without_a_salary_cass_is_topped_up_to_6_minimum_wages(self):
        p = run("d212Pfa({year:2026,gross:15000,expenses:5000,lossCarried:0,salaryCovers:false})")
        self.assertEqual((p["cassBase"], p["cass"], p["taxable"], p["tax"]), (24300, 2430, 7570, 757))

    def test_cas_from_12_and_24_minimum_wages_and_cass_cap(self):
        p = run("d212Pfa({year:2026,gross:60000,expenses:0,lossCarried:0,salaryCovers:true})")
        self.assertEqual((p["casBase"], p["cas"]), (48600, 12150))
        p = run("d212Pfa({year:2026,gross:100000,expenses:0,lossCarried:0,salaryCovers:true})")
        self.assertEqual((p["casBase"], p["cas"]), (97200, 24300))
        p = run("d212Pfa({year:2026,gross:400000,expenses:0,lossCarried:0,salaryCovers:true})")
        self.assertEqual(p["cassBase"], 72 * 4050)
        p = run("d212Pfa({year:2025,gross:400000,expenses:0,lossCarried:0,salaryCovers:true})")
        self.assertEqual(p["cassBase"], 60 * 4050)

    def test_cass_on_rent_and_other_income_uses_fixed_bases(self):
        self.assertEqual(run("d212Cass22(24299,4050)"), {"base": 0, "cass": 0})
        self.assertEqual(run("d212Cass22(24300,4050)"), {"base": 24300, "cass": 2430})
        self.assertEqual(run("d212Cass22(50000,4050)"), {"base": 48600, "cass": 4860})
        self.assertEqual(run("d212Cass22(100000,4050)"), {"base": 97200, "cass": 9720})
        # a co-owner with only rent: no PFA, CASS only above 6 minimum wages
        r = run("d212Person({year:2026,pfa:null,rents:[30000],otherIncome:1000})")
        self.assertEqual((r["rentNet"], r["otherTotal"], r["cass22"], r["incomeTax"], r["total"]),
                         (24000, 25000, 2430, 2400, 4830))

    def test_rent_months_counted_from_the_start_day(self):
        self.assertEqual(run("d212RentPeriods('2025-02-15','',2025)"), 11)
        self.assertEqual(run("d212RentPeriods('2025-02-15','',2026)"), 12)
        self.assertEqual(run("d212RentPeriods('2026-01-01','2026-06-30',2026)"), 6)
        self.assertEqual(run("d212RentPeriods('2026-03-31','',2026)"), 10)  # 31st -> last day of short months
        self.assertEqual(run("d212RentPeriods('2027-01-01','',2026)"), 0)
        self.assertEqual(run("d212RentPeriods('','',2026)"), 0)
        # A rent month that would start on the end date is not due: 15.02-15.04 is two months.
        self.assertEqual(run("d212RentPeriods('2026-02-15','2026-04-15',2026)"), 2)
        self.assertEqual(run("d212RentPeriods('2025-02-15','2026-04-15',2026)"), 3)
        self.assertEqual(run("d212RentPeriods('2026-06-01','2026-11-30',2026)"), 6)

    def test_minimum_wage_table(self):
        self.assertEqual(run("[d212MinWage(2024),d212MinWage(2025),d212MinWage(2026),d212MinWage(2027)]"),
                         [3300, 4050, 4050, 4050])


if __name__ == "__main__":
    unittest.main()
