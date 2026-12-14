"""Atelier's own invoices (Atelier replaces StartCo from 1 January 2027).

- build(): the invoice of an order: lines from the eMAG order (its currency, as the customer paid:
  products, delivery fee, vouchers) or from the Atelier order (RON) for local sales; the buyer from
  the eMAG billing data; the seller from the PFA details.
- Invoices.issue(): gives it the next number of the year's series (F-AV-2027 + 0001 ->
  F-AV-20270001) inside one store write, so two invoices never share a number.
- Invoices.storno(): the cancelling invoice (negative quantities, next number, refers to the first).
- ubl(): the e-Factura XML (UBL 2.1, CIUS-RO 1.0.1). The PFA is not a VAT payer: every amount is
  VAT category O (not subject to VAT, VATEX-EU-O) and the invoice carries the art. 310 note.
Nothing here talks to ANAF; uploading comes with the ANAF connection.
"""
import json
import re
import time
import unicodedata
import urllib.request
from xml.sax.saxutils import escape

import emag_sync

START = "2027-01-01"          # Atelier numbers invoices from this date (2026 stays in StartCo)
PREFIX = "F-AV-"              # series = PREFIX + year, number = series + 4 digits
VAT_NOTE = ("Scutit de TVA conform art. 310 din Legea nr. 227/2015 privind Codul fiscal "
            "(regim special de scutire pentru întreprinderile mici).")
CUSTOMIZATION = "urn:cen.eu:en16931:2017#compliant#urn:efactura.mfinante.ro:CIUS-RO:1.0.1"
NO_CODE = "0000000000000"     # buyer without a fiscal code (a person)
VALIDATE_URL = "https://webservicesp.anaf.ro/prod/FCTEL/rest/validare/FACT1"   # public, no login
COUNTRY_CODES = {"ro": "RO", "romania": "RO", "românia": "RO", "bg": "BG", "bulgaria": "BG",
                 "българия": "BG", "hu": "HU", "hungary": "HU", "magyarország": "HU", "ungaria": "HU"}
# ISO 3166-2:RO county codes (e-Factura wants them for Romanian addresses)
COUNTIES = {
    "alba": "AB", "arad": "AR", "arges": "AG", "bacau": "BC", "bihor": "BH", "bistrita-nasaud": "BN",
    "botosani": "BT", "braila": "BR", "brasov": "BV", "bucuresti": "B", "buzau": "BZ", "calarasi": "CL",
    "caras-severin": "CS", "cluj": "CJ", "constanta": "CT", "covasna": "CV", "dambovita": "DB",
    "dolj": "DJ", "galati": "GL", "giurgiu": "GR", "gorj": "GJ", "harghita": "HR", "hunedoara": "HD",
    "ialomita": "IL", "iasi": "IS", "ilfov": "IF", "maramures": "MM", "mehedinti": "MH", "mures": "MS",
    "neamt": "NT", "olt": "OT", "prahova": "PH", "salaj": "SJ", "satu mare": "SM", "sibiu": "SB",
    "suceava": "SV", "teleorman": "TR", "timis": "TM", "tulcea": "TL", "valcea": "VL", "vaslui": "VS",
    "vrancea": "VN"}


def plain(s):
    """Lower case without diacritics, for matching names."""
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def county_code(name):
    """'Cluj' / 'Jud. Cluj' / 'CJ' / 'Bucuresti Sector 3' -> 'CJ' / 'B'; '' when unknown."""
    p = re.sub(r"^(jud(etul)?\.?|judet)\s*", "", plain(name)).replace("-", " ").strip()
    if not p:
        return ""
    if p.upper() in COUNTIES.values() or p.upper() == "B":
        return p.upper()
    if p.startswith("bucuresti") or p.startswith("sector"):
        return "B"
    for k, v in COUNTIES.items():
        if p == k.replace("-", " "):
            return v
    return ""


def country_code(v, fallback="RO"):
    p = plain(v)
    if len(p) == 2 and p.isalpha():
        return p.upper()
    return COUNTRY_CODES.get(p, fallback)


def series_for(date):
    return PREFIX + str(date)[:4]


def number_for(series, seq):
    return "%s%04d" % (series, int(seq))


def r2(x):
    return round(float(x or 0) + 0.0, 2)


def _active(line):
    try:
        return int(line.get("status", 1)) != 0 and int(line.get("quantity") or 0) > 0
    except (TypeError, ValueError):
        return True


def lines_from_emag(eo):
    """(currency, lines, allowance) from an eMAG order: what the customer pays, in its currency."""
    currency = next((str(l["currency"]).upper() for l in eo.get("products") or [] if l.get("currency")), "RON")
    lines = []
    for l in eo.get("products") or []:
        if not _active(l):
            continue
        q = int(l.get("quantity") or 1)
        price = r2(emag_sync.gross_price(l))
        lines.append({"name": str(l.get("name") or l.get("part_number") or "Produs")[:200], "qty": q,
                      "price": price, "amount": r2(price * q)})
    shipping, vouchers = emag_sync.order_charges(eo)
    if shipping > 0:
        lines.append({"name": "Transport", "qty": 1, "price": r2(shipping), "amount": r2(shipping)})
    return currency, lines, r2(-vouchers) if vouchers < 0 else 0.0


def lines_from_order(o):
    """(currency, lines, allowance) from an Atelier order (local sale, RON)."""
    lines = []
    for it in o.get("items") or []:
        q = int(float(it.get("quantity") or 0))
        if q <= 0:
            continue
        price = r2(it.get("itemSellPrice"))
        lines.append({"name": str(it.get("product") or "Produs")[:200], "qty": q, "price": price,
                      "amount": r2(price * q)})
    c = o.get("charges") or {}
    if float(c.get("shipping") or 0) > 0:
        lines.append({"name": "Transport", "qty": 1, "price": r2(c["shipping"]), "amount": r2(c["shipping"])})
    v = float(c.get("voucher") or 0)
    return "RON", lines, r2(-v) if v < 0 else 0.0


def buyer_from_emag(eo, country="ro"):
    c = eo.get("customer") or {}
    company = c.get("legal_entity") == 1 and (c.get("company") or c.get("legal_entity_name"))
    name = company or c.get("billing_name") or c.get("name") or c.get("shipping_contact") or "Client"
    code = re.sub(r"\s", "", str(c.get("code") or "")) if company else ""
    cc = country_code(c.get("billing_country") or "", country_code(country))
    return {"name": str(name).strip(), "code": code, "regCom": str(c.get("registration_number") or "").strip() if company else "",
            "street": (c.get("billing_street") or c.get("shipping_street") or "").strip(),
            "city": (c.get("billing_city") or c.get("shipping_city") or "").strip(),
            "county": (c.get("billing_suburb") or c.get("shipping_suburb") or "").strip(),
            "zip": str(c.get("billing_postal_code") or "").strip(), "country": cc}


def buyer_from_order(o):
    b = o.get("buyer") or {}
    return {"name": b.get("name") or o.get("pointOfContact") or "Client", "code": b.get("code") or "",
            "regCom": b.get("regCom") or "", "street": b.get("street") or "", "city": b.get("city") or "",
            "county": b.get("county") or "", "zip": b.get("zip") or "", "country": b.get("country") or "RO"}


def seller_from(d):
    p = ((d.get("tax") or {}).get("pfa") or {})
    inv = ((d.get("settings") or {}).get("invoicing") or {})
    return {"name": p.get("name") or "", "code": p.get("cif") or "", "regCom": inv.get("regCom") or p.get("regCom") or "",
            "street": inv.get("street") or "", "city": inv.get("city") or "", "county": inv.get("county") or "",
            "zip": inv.get("zip") or "", "country": "RO", "iban": inv.get("iban") or "", "bank": inv.get("bank") or "",
            "email": inv.get("email") or ""}


def seller_problems(s):
    out = []
    for k, label in (("name", "the PFA name"), ("code", "the CIF"), ("street", "the street"),
                     ("city", "the city"), ("county", "the county")):
        if not s.get(k):
            out.append("Fill in %s in Settings > Invoices & taxes." % label)
    if s.get("county") and not county_code(s["county"]):
        out.append("The county '%s' is not a Romanian county." % s["county"])
    return out


def build(seller, buyer, currency, lines, allowance, date, rate, note=VAT_NOTE):
    total = r2(sum(l["amount"] for l in lines) - allowance)
    rate = 1.0 if currency == "RON" else rate
    return {"date": date, "currency": currency, "rate": rate, "lines": lines, "allowance": allowance,
            "total": total, "ron": r2(total * rate) if rate else None, "buyer": buyer, "seller": seller,
            "note": note, "source": "Atelier"}


def problems(inv):
    out = list(seller_problems(inv.get("seller") or {}))
    b = inv.get("buyer") or {}
    if not inv.get("lines"):
        out.append("The invoice has no lines.")
    if inv.get("currency") != "RON" and not inv.get("rate"):
        out.append("No BNR rate for %s yet: try again in a minute." % inv.get("currency"))
    if not b.get("city") or not b.get("street"):
        out.append("The buyer's address is incomplete (street and city are needed).")
    if b.get("country") == "RO" and not county_code(b.get("county")):
        out.append("The buyer's county ('%s') is not recognised." % (b.get("county") or ""))
    if inv.get("total", 0) <= 0 and not inv.get("stornoOf"):
        out.append("The invoice total must be above zero.")
    return out


class Invoices:
    """Issues invoices onto orders, with the numbering kept in the store (d.invoicing.counters)."""

    def __init__(self, store, labels=None, rates=None, clock=time.time, today=None, notifier=None, urlopen=None):
        self.store, self.labels, self.rates, self.clock = store, labels, rates, clock
        self.notifier = notifier
        self._urlopen = urlopen or urllib.request.urlopen
        self.today = today or (lambda: time.strftime("%Y-%m-%d", time.localtime(self.clock())))

    @staticmethod
    def _order(d, oid):
        o = next((x for x in d.get("orders") or [] if str(x.get("id")) == str(oid)), None)
        if o is None:
            raise KeyError("No order %s." % oid)
        return o

    def draft(self, oid, date=None):
        """The invoice the order would get, without a number (nothing is saved)."""
        d = self.store.read()
        o = self._order(d, oid)
        date = date or self.today()
        em = o.get("emag") or {}
        if em.get("id") and self.labels:
            eo = self.labels.read_order(int(em["id"]), em.get("country") or "ro")
            currency, lines, allowance = lines_from_emag(eo)
            buyer = buyer_from_emag(eo, em.get("country") or "ro")
        else:
            currency, lines, allowance = lines_from_order(o)
            buyer = buyer_from_order(o)
        rate = 1.0 if currency == "RON" else (self.rates.rate(currency) if self.rates else None)
        inv = build(seller_from(d), buyer, currency, lines, allowance, date, rate)
        inv["order"] = o.get("id")
        if em.get("id"):
            inv["emag"] = {"id": em["id"], "country": em.get("country") or "ro"}
        return inv

    def preview(self, oid, date=None):
        inv = self.draft(oid, date)
        o = self._order(self.store.read(), oid)
        out = problems(inv)
        if (o.get("invoice") or {}).get("number"):
            out.insert(0, "This order already has invoice %s." % o["invoice"]["number"])
        if str(inv["date"]) < START:
            out.insert(0, "Atelier issues invoices from %s; until then they are made in StartCo." % START)
        if o.get("status") in ("Cancelled", "Returned"):
            out.insert(0, "The order is %s." % o["status"].lower())
        inv["series"] = series_for(inv["date"])
        inv["next"] = number_for(inv["series"], self._counter(self.store.read(), inv["series"]) + 1)
        return {"ok": True, "invoice": inv, "problems": out}

    @staticmethod
    def _counter(d, series):
        return int(((d.get("invoicing") or {}).get("counters") or {}).get(series) or 0)

    def issue(self, oid, date=None, force=False):
        """Number and save the invoice on the order. Refuses on any problem."""
        p = self.preview(oid, date)
        if p["problems"]:
            raise ValueError(" ".join(p["problems"]))
        inv = p["invoice"]
        inv.pop("next", None)
        out = {}

        def fn(d):
            o = self._order(d, oid)
            if (o.get("invoice") or {}).get("number"):
                raise ValueError("This order already has invoice %s." % o["invoice"]["number"])
            counters = d.setdefault("invoicing", {}).setdefault("counters", {})
            seq = self._counter(d, inv["series"]) + 1
            counters[inv["series"]] = seq
            inv.update(seq=seq, number=number_for(inv["series"], seq), issuedAt=int(self.clock()),
                       efactura={"status": "waiting"})
            o["invoice"] = inv
            out["invoice"] = inv
            return True
        self.store.mutate(fn)
        return {"ok": True, "invoice": out["invoice"]}

    def storno(self, oid, date=None):
        """Cancel the order's Atelier invoice with a negative invoice (next number of its year)."""
        date = date or self.today()
        out = {}

        def fn(d):
            o = self._order(d, oid)
            inv = o.get("invoice") or {}
            if not inv.get("number") or inv.get("source") != "Atelier":
                raise ValueError("Only an invoice issued by Atelier can be cancelled here.")
            if inv.get("storno"):
                raise ValueError("Invoice %s is already cancelled by %s." % (inv["number"], inv["storno"]["number"]))
            if str(date) < str(inv.get("date") or ""):
                raise ValueError("The cancellation cannot be dated before the invoice.")
            series = series_for(date)
            seq = self._counter(d, series) + 1
            d.setdefault("invoicing", {}).setdefault("counters", {})[series] = seq
            lines = [dict(l, qty=-l["qty"], amount=r2(-l["amount"])) for l in inv.get("lines") or []]
            st = build(inv.get("seller") or seller_from(d), inv.get("buyer") or {}, inv.get("currency") or "RON",
                       lines, r2(-(inv.get("allowance") or 0)), date, inv.get("rate"), inv.get("note") or VAT_NOTE)
            st.update(series=series, seq=seq, number=number_for(series, seq), issuedAt=int(self.clock()),
                      stornoOf={"number": inv["number"], "date": inv.get("date")}, efactura={"status": "waiting"})
            inv["storno"] = st
            out["storno"] = st
            return True
        self.store.mutate(fn)
        return {"ok": True, "storno": out["storno"]}

    def after_label(self, emag_id, country="ro"):
        """Called after an AWB is made: issue the order's invoice when Settings say so. Never raises."""
        try:
            d = self.store.read()
            if not (((d.get("settings") or {}).get("invoicing") or {}).get("auto")) or self.today() < START:
                return None
            o = next((x for x in d.get("orders") or [] if (x.get("emag") or {}).get("id") == int(emag_id)
                      and ((x.get("emag") or {}).get("country") or "ro") == (country or "ro")), None)
            if o is None or (o.get("invoice") or {}).get("number"):
                return None
            res = self.issue(o["id"])
            log("invoice %s issued for eMAG order %s" % (res["invoice"]["number"], emag_id))
            return res["invoice"]["number"]
        except Exception as e:
            log("no invoice for eMAG order %s: %s" % (emag_id, e))
            if self.notifier:
                try:
                    self.notifier.send("Invoice not issued", "eMAG order %s: %s Issue it from Orders." % (emag_id, e),
                                       "invoice-%s" % emag_id)
                except Exception:
                    pass
            return None

    def validate(self, oid, storno=False):
        """Ask ANAF's public validator whether the e-Factura XML is right (sends the invoice to ANAF)."""
        x = self.xml(oid, storno)["xml"].encode("utf-8")
        req = urllib.request.Request(VALIDATE_URL, data=x, headers={"Content-Type": "text/plain"}, method="POST")
        with self._urlopen(req, timeout=30) as r:
            ans = json.loads(r.read().decode("utf-8", "replace") or "{}")
        msgs = [re.sub(r".*textEroare=", "", m.get("message") or "").split("; expresieValidata=")[0]
                for m in ans.get("Messages") or []]
        return {"ok": True, "valid": ans.get("stare") == "ok", "messages": msgs}

    def xml(self, oid, storno=False):
        o = self._order(self.store.read(), oid)
        inv = o.get("invoice") or {}
        if storno:
            inv = inv.get("storno") or {}
        if not inv.get("number") or inv.get("source", "Atelier") != "Atelier" or not inv.get("lines"):
            raise ValueError("This order has no invoice issued by Atelier.")
        return {"ok": True, "name": inv["number"] + ".xml", "xml": ubl(inv)}


def log(msg):
    print("[invoices] %s" % msg, flush=True)


# ---- UBL 2.1 / CIUS-RO ----

def _a(x):
    return "%.2f" % r2(x)


def _q(x):
    v = float(x)
    return str(int(v)) if v.is_integer() else ("%.3f" % v).rstrip("0")


def _t(tag, value, **attrs):
    at = "".join(' %s="%s"' % (k, escape(str(v), {'"': "&quot;"})) for k, v in attrs.items())
    return "<cbc:%s%s>%s</cbc:%s>" % (tag, at, escape(str(value)), tag)


def _address(p):
    cc = p.get("country") or "RO"
    city = p.get("city") or ""
    sub = ""
    if cc == "RO":
        code = county_code(p.get("county"))
        sub = "RO-" + code if code else ""
        if code == "B":   # CIUS-RO: in Bucharest the city is the sector (SECTOR1 ... SECTOR6)
            m = re.search(r"sector\s*([1-6])", plain(city) + " " + plain(p.get("county")) + " " + plain(p.get("street")))
            city = "SECTOR" + m.group(1) if m else city
    else:
        sub = p.get("county") or ""
    x = "<cac:PostalAddress>" + _t("StreetName", p.get("street") or "-") + _t("CityName", city or "-")
    if p.get("zip"):
        x += _t("PostalZone", p["zip"])
    if sub:
        x += _t("CountrySubentity", sub)
    return x + "<cac:Country>" + _t("IdentificationCode", cc) + "</cac:Country></cac:PostalAddress>"


def _party(p, seller):
    x = "<cac:Party>"
    if p.get("name"):
        x += "<cac:PartyName>" + _t("Name", p["name"]) + "</cac:PartyName>"
    x += _address(p)
    code = re.sub(r"^RO", "", str(p.get("code") or "").upper().replace(" ", ""))
    x += "<cac:PartyLegalEntity>" + _t("RegistrationName", p.get("name") or "-")
    x += _t("CompanyID", code or (p.get("regCom") if seller else "") or NO_CODE)
    x += "</cac:PartyLegalEntity>"
    if seller and p.get("email"):
        x += "<cac:Contact>" + _t("ElectronicMail", p["email"]) + "</cac:Contact>"
    return x + "</cac:Party>"


def _vat_o(reason=True):
    return ("<cac:TaxCategory>" + _t("ID", "O") + (_t("TaxExemptionReasonCode", "VATEX-EU-O") if reason else "") +
            "<cac:TaxScheme>" + _t("ID", "VAT") + "</cac:TaxScheme></cac:TaxCategory>")


def ubl(inv):
    cur = inv.get("currency") or "RON"
    lines = inv.get("lines") or []
    line_total = r2(sum(l["amount"] for l in lines))
    allowance = r2(inv.get("allowance") or 0)
    total = r2(line_total - allowance)
    x = ['<?xml version="1.0" encoding="UTF-8"?>',
         '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
         'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
         'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">',
         _t("CustomizationID", CUSTOMIZATION), _t("ID", inv["number"]), _t("IssueDate", inv["date"]),
         _t("DueDate", inv.get("due") or inv["date"]), _t("InvoiceTypeCode", "380")]
    if inv.get("note"):
        x.append(_t("Note", inv["note"]))
    if inv.get("stornoOf"):
        x.append(_t("Note", "Stornare a facturii %s din %s" % (inv["stornoOf"]["number"], inv["stornoOf"].get("date") or "")))
    x.append(_t("DocumentCurrencyCode", cur))
    if cur != "RON":
        x.append(_t("TaxCurrencyCode", "RON"))
    if inv.get("stornoOf"):
        ref = "<cac:InvoiceDocumentReference>" + _t("ID", inv["stornoOf"]["number"])
        if inv["stornoOf"].get("date"):
            ref += _t("IssueDate", inv["stornoOf"]["date"])
        x.append("<cac:BillingReference>" + ref + "</cac:InvoiceDocumentReference></cac:BillingReference>")
    x.append("<cac:AccountingSupplierParty>" + _party(inv.get("seller") or {}, True) + "</cac:AccountingSupplierParty>")
    x.append("<cac:AccountingCustomerParty>" + _party(inv.get("buyer") or {}, False) + "</cac:AccountingCustomerParty>")
    s = inv.get("seller") or {}
    if s.get("iban"):
        pm = "<cac:PaymentMeans>" + _t("PaymentMeansCode", "42") + "<cac:PayeeFinancialAccount>" + _t("ID", s["iban"].replace(" ", ""))
        if s.get("bank"):
            pm += _t("Name", s["bank"])
        x.append(pm + "</cac:PayeeFinancialAccount></cac:PaymentMeans>")
    if allowance:   # a voucher; on a storno the cancelled voucher becomes a charge
        x.append("<cac:AllowanceCharge>" + _t("ChargeIndicator", "false" if allowance > 0 else "true") +
                 _t("AllowanceChargeReason", "Voucher" if allowance > 0 else "Stornare voucher") +
                 _t("Amount", _a(abs(allowance)), currencyID=cur) + _vat_o(False) + "</cac:AllowanceCharge>")
    x.append("<cac:TaxTotal>" + _t("TaxAmount", "0.00", currencyID=cur) + "<cac:TaxSubtotal>" +
             _t("TaxableAmount", _a(total), currencyID=cur) + _t("TaxAmount", "0.00", currencyID=cur) +
             _vat_o() + "</cac:TaxSubtotal></cac:TaxTotal>")
    if cur != "RON":
        x.append("<cac:TaxTotal>" + _t("TaxAmount", "0.00", currencyID="RON") + "</cac:TaxTotal>")
    lm = "<cac:LegalMonetaryTotal>" + _t("LineExtensionAmount", _a(line_total), currencyID=cur) + \
         _t("TaxExclusiveAmount", _a(total), currencyID=cur) + _t("TaxInclusiveAmount", _a(total), currencyID=cur)
    if allowance > 0:
        lm += _t("AllowanceTotalAmount", _a(allowance), currencyID=cur)
    elif allowance < 0:
        lm += _t("ChargeTotalAmount", _a(-allowance), currencyID=cur)
    x.append(lm + _t("PayableAmount", _a(total), currencyID=cur) + "</cac:LegalMonetaryTotal>")
    for i, l in enumerate(lines, 1):
        x.append("<cac:InvoiceLine>" + _t("ID", i) + _t("InvoicedQuantity", _q(l["qty"]), unitCode="H87") +
                 _t("LineExtensionAmount", _a(l["amount"]), currencyID=cur) +
                 "<cac:Item>" + _t("Name", str(l["name"])[:100]) +
                 "<cac:ClassifiedTaxCategory>" + _t("ID", "O") + "<cac:TaxScheme>" + _t("ID", "VAT") +
                 "</cac:TaxScheme></cac:ClassifiedTaxCategory></cac:Item>" +
                 "<cac:Price>" + _t("PriceAmount", _a(abs(l["price"])), currencyID=cur) + "</cac:Price></cac:InvoiceLine>")
    x.append("</Invoice>")
    return "\n".join(x)
