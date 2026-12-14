"""Atelier's own invoices: building, numbering, storno, auto-issue after a label, e-Factura XML.
Synthetic data only (made-up seller, buyers and fiscal codes)."""
import copy
import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import invoices as I  # noqa: E402

CBC = "{urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2}"
CAC = "{urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2}"


class MemStore:
    def __init__(self, d):
        self.d = d

    def read(self):
        return copy.deepcopy(self.d)

    def mutate(self, fn):
        d = copy.deepcopy(self.d)
        if fn(d):
            self.d = d


class Labels:
    def __init__(self, orders):
        self.orders = orders

    def read_order(self, oid, country="ro"):
        return self.orders[oid]


class Rates:
    def rate(self, c):
        return {"HUF": 0.0125, "EUR": 5.0}.get(c)


class Phone:
    def __init__(self):
        self.sent = []

    def send(self, *a):
        self.sent.append(a)


SELLER = {"tax": {"pfa": {"name": "TEST PFA", "cif": "12345678"}},
          "settings": {"invoicing": {"street": "Str. Exemplu 1", "city": "Cluj-Napoca", "county": "Cluj",
                                     "regCom": "F12/1/2025"}}}
EMAG_RO = {"products": [{"name": "Lampa", "quantity": 2, "sale_price": 30, "vat": 0, "currency": "RON", "status": 1},
                        {"name": "Gone", "quantity": 1, "sale_price": 9, "status": 0}],
           "shipping_tax": 15.99, "vouchers": [{"sale_price": -5, "sale_price_vat": 0}],
           "customer": {"name": "Ion Test", "billing_name": "Ion Test", "billing_street": "Str. Flori 2",
                        "billing_city": "Brasov", "billing_suburb": "Brasov", "billing_country": "Romania",
                        "legal_entity": 0}}
EMAG_HU = {"products": [{"name": "Lampa", "quantity": 1, "sale_price": 3990, "currency": "HUF"}],
           "customer": {"name": "Teszt", "billing_street": "Fo utca 1", "billing_city": "Budapest",
                        "billing_country": "HU", "legal_entity": 0}}
EMAG_CO = {"products": [{"name": "Lampa", "quantity": 1, "sale_price": 50, "currency": "RON"}],
           "customer": {"legal_entity": 1, "company": "FIRMA TEST SRL", "code": "RO 1234567",
                        "registration_number": "J40/1/2020", "billing_street": "Bd. Unirii 1, sector 3",
                        "billing_city": "Bucuresti", "billing_suburb": "Bucuresti", "billing_country": "Romania"}}


def store(**extra):
    d = copy.deepcopy(SELLER)
    d["orders"] = [
        {"id": "a", "status": "Shipped", "emag": {"id": 1, "country": "ro"}, "pointOfContact": "Ion"},
        {"id": "b", "status": "Shipped", "emag": {"id": 2, "country": "hu"}},
        {"id": "c", "status": "Shipped", "emag": {"id": 3, "country": "ro"}},
        {"id": "loc", "status": "Delivered", "pointOfContact": "Ana", "items": [{"product": "Vaza", "quantity": 1, "itemSellPrice": 80}],
         "charges": {"shipping": 0, "voucher": -10}, "buyer": {"street": "Str. A 1", "city": "Cluj-Napoca", "county": "Cluj"}},
        {"id": "x", "status": "Cancelled", "emag": {"id": 1, "country": "ro"}}]
    d.update(extra)
    return MemStore(d)


def make(st=None, day="2027-01-05", phone=None):
    st = st or store()
    return I.Invoices(st, Labels({1: EMAG_RO, 2: EMAG_HU, 3: EMAG_CO}), Rates(), clock=lambda: 1800000000,
                      today=lambda: day, notifier=phone), st


class BuildTests(unittest.TestCase):
    def test_emag_lines_shipping_and_voucher(self):
        cur, lines, allowance = I.lines_from_emag(EMAG_RO)
        self.assertEqual(cur, "RON")
        self.assertEqual([(l["name"], l["qty"], l["amount"]) for l in lines], [("Lampa", 2, 60), ("Transport", 1, 15.99)])
        self.assertEqual(allowance, 5)

    def test_buyers(self):
        b = I.buyer_from_emag(EMAG_RO)
        self.assertEqual((b["name"], b["code"], b["country"], b["county"]), ("Ion Test", "", "RO", "Brasov"))
        b = I.buyer_from_emag(EMAG_CO)
        self.assertEqual((b["name"], b["code"], b["regCom"]), ("FIRMA TEST SRL", "RO1234567", "J40/1/2020"))
        self.assertEqual(I.buyer_from_emag(EMAG_HU, "hu")["country"], "HU")

    def test_county_codes(self):
        self.assertEqual([I.county_code(x) for x in ("Cluj", "Jud. Cluj", "CJ", "Bistrița-Năsăud", "Satu Mare",
                                                       "Bucuresti", "Sector 3", "Nowhere", "")],
                         ["CJ", "CJ", "CJ", "BN", "SM", "B", "B", "", ""])

    def test_preview_numbers_and_problems(self):
        inv, _ = make()
        p = inv.preview("a")
        self.assertEqual(p["problems"], [])
        self.assertEqual((p["invoice"]["next"], p["invoice"]["total"], p["invoice"]["ron"]), ("F-AV-20270001", 70.99, 70.99))
        self.assertIn("StartCo", inv.preview("a", "2026-12-20")["problems"][0])
        self.assertIn("cancelled", inv.preview("x")["problems"][0])
        bad, _ = make(store(tax={"pfa": {}}))
        self.assertTrue(any("PFA name" in m for m in bad.preview("a")["problems"]))

    def test_foreign_currency_keeps_the_currency_and_ron(self):
        inv, _ = make()
        i = inv.preview("b")["invoice"]
        self.assertEqual((i["currency"], i["total"], i["rate"], i["ron"]), ("HUF", 3990, 0.0125, 49.88))


class IssueTests(unittest.TestCase):
    def test_sequential_numbers_per_year(self):
        inv, st = make()
        self.assertEqual(inv.issue("a")["invoice"]["number"], "F-AV-20270001")
        self.assertEqual(inv.issue("b")["invoice"]["number"], "F-AV-20270002")
        self.assertEqual(st.d["invoicing"]["counters"], {"F-AV-2027": 2})
        o = next(x for x in st.d["orders"] if x["id"] == "a")
        self.assertEqual((o["invoice"]["source"], o["invoice"]["efactura"]["status"]), ("Atelier", "waiting"))
        with self.assertRaises(ValueError):
            inv.issue("a")                                   # already invoiced
        inv28, _ = make(st, "2028-01-02")
        self.assertEqual(inv28.issue("loc")["invoice"]["number"], "F-AV-20280001")

    def test_local_order(self):
        inv, st = make()
        i = inv.issue("loc")["invoice"]
        self.assertEqual((i["currency"], i["total"], i["allowance"], i["buyer"]["name"]), ("RON", 70, 10, "Ana"))

    def test_storno(self):
        inv, st = make()
        inv.issue("a")
        s = inv.storno("a", "2027-01-09")["storno"]
        self.assertEqual((s["number"], s["total"], s["stornoOf"]["number"]), ("F-AV-20270002", -70.99, "F-AV-20270001"))
        self.assertEqual([l["qty"] for l in s["lines"]], [-2, -1])
        with self.assertRaises(ValueError):
            inv.storno("a")
        with self.assertRaises(ValueError):
            inv.storno("c")                                  # no invoice

    def test_after_label(self):
        phone = Phone()
        inv, st = make(phone=phone)
        self.assertIsNone(inv.after_label(1))                # auto is off
        st.d["settings"]["invoicing"]["auto"] = True
        self.assertEqual(inv.after_label(1, "ro"), "F-AV-20270001")
        self.assertIsNone(inv.after_label(1, "ro"))          # already has one
        early, _ = make(st, "2026-12-30")
        self.assertIsNone(early.after_label(3, "ro"))        # before 2027: StartCo
        st.d["tax"]["pfa"] = {}
        self.assertIsNone(inv.after_label(3, "ro"))
        self.assertEqual(len(phone.sent), 1)                 # told why


class XmlTests(unittest.TestCase):
    def tree(self, oid, storno=False, day="2027-01-05"):
        inv, st = make(day=day)
        inv.issue(oid)
        if storno:
            inv.storno(oid)
        return ET.fromstring(inv.xml(oid, storno)["xml"].encode("utf-8"))

    def test_ro_invoice(self):
        t = self.tree("a")
        self.assertEqual(t.find(CBC + "CustomizationID").text, I.CUSTOMIZATION)
        self.assertEqual(t.find(CBC + "ID").text, "F-AV-20270001")
        self.assertEqual(t.find(CBC + "DueDate").text, "2027-01-05")
        self.assertIsNone(t.find(CBC + "TaxCurrencyCode"))
        self.assertEqual(t.find(CAC + "LegalMonetaryTotal/" + CBC + "PayableAmount").text, "70.99")
        self.assertEqual(t.find(CAC + "LegalMonetaryTotal/" + CBC + "AllowanceTotalAmount").text, "5.00")
        self.assertEqual(len(t.findall(CAC + "InvoiceLine")), 2)
        sup = t.find(CAC + "AccountingSupplierParty/" + CAC + "Party")
        self.assertEqual(sup.find(CAC + "PostalAddress/" + CBC + "CountrySubentity").text, "RO-CJ")
        self.assertEqual(sup.find(CAC + "PartyLegalEntity/" + CBC + "CompanyID").text, "12345678")
        cust = t.find(CAC + "AccountingCustomerParty/" + CAC + "Party")
        self.assertEqual(cust.find(CAC + "PartyLegalEntity/" + CBC + "CompanyID").text, I.NO_CODE)
        cat = t.find(CAC + "TaxTotal/" + CAC + "TaxSubtotal/" + CAC + "TaxCategory")
        self.assertEqual((cat.find(CBC + "ID").text, cat.find(CBC + "TaxExemptionReasonCode").text), ("O", "VATEX-EU-O"))
        self.assertIsNone(t.find(CAC + "AllowanceCharge/" + CAC + "TaxCategory/" + CBC + "TaxExemptionReasonCode"))
        self.assertIn("art. 310", t.find(CBC + "Note").text)

    def test_huf_has_ron_tax_total(self):
        t = self.tree("b")
        self.assertEqual(t.find(CBC + "DocumentCurrencyCode").text, "HUF")
        self.assertEqual(t.find(CBC + "TaxCurrencyCode").text, "RON")
        self.assertEqual([x.find(CBC + "TaxAmount").get("currencyID") for x in t.findall(CAC + "TaxTotal")], ["HUF", "RON"])

    def test_bucharest_company(self):
        t = self.tree("c")
        cust = t.find(CAC + "AccountingCustomerParty/" + CAC + "Party")
        self.assertEqual(cust.find(CAC + "PostalAddress/" + CBC + "CityName").text, "SECTOR3")
        self.assertEqual(cust.find(CAC + "PostalAddress/" + CBC + "CountrySubentity").text, "RO-B")
        self.assertEqual(cust.find(CAC + "PartyLegalEntity/" + CBC + "CompanyID").text, "1234567")

    def test_storno_refers_to_the_invoice(self):
        t = self.tree("a", storno=True)
        self.assertEqual(t.find(CAC + "BillingReference/" + CAC + "InvoiceDocumentReference/" + CBC + "ID").text, "F-AV-20270001")
        self.assertEqual(t.find(CAC + "LegalMonetaryTotal/" + CBC + "PayableAmount").text, "-70.99")
        self.assertEqual(t.find(CAC + "InvoiceLine/" + CBC + "InvoicedQuantity").text, "-2")
        ac = t.find(CAC + "AllowanceCharge")                 # the cancelled voucher is a charge
        self.assertEqual((ac.find(CBC + "ChargeIndicator").text, ac.find(CBC + "Amount").text), ("true", "5.00"))
        self.assertEqual(t.find(CAC + "LegalMonetaryTotal/" + CBC + "ChargeTotalAmount").text, "5.00")

    def test_escaping(self):
        x = I.ubl({"number": "F-AV-20270009", "date": "2027-01-05", "currency": "RON", "allowance": 0,
                   "lines": [{"name": "Lampă <mare> & \"mică\"", "qty": 1, "price": 1, "amount": 1}],
                   "seller": {"name": "A & B", "code": "1", "street": "s", "city": "c", "county": "Cluj"},
                   "buyer": {"name": "X", "street": "s", "city": "c", "county": "Cluj"}})
        ET.fromstring(x.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
