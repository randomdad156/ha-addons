"""eMAG payouts: read the account statement ("Fișa de cont") export and mark orders as paid.

eMAG's API has no payout endpoint. In the eMAG portal, Financiar > Plăți > click a payout's total
opens the account statement filtered on that payout; "Descarcă XLS" exports it as .xlsx. Each row
is one document, cleared ("Clearing document") by a payout:

  KD card online, P6 Revolving, KX cash on        money collected for an order (Reference ID =
  delivery, LF RoPay, KM voucher, ...              eMAG order id), negative amount = owed to you
  ZC card refund, RM cash-on-delivery refund, ...   a refund to the customer (Reference ID = order)
  DM Factura / DH Stornare factura                  eMAG's invoices to you (commission C-MKTP-...,
                                                     others), settled by offset in the payout
  ZP Compensare la payout                           the payout itself; its date is the payout date

A group cleared without a ZP row was settled inside eMAG (collections or debts moved between eMAG's
companies, compensations): it counts as settled on its latest document date, and the order gets
`paid.offset = True`. Such a group never replaces a payout that is not itself an offset ("kept"),
so importing statements in any order keeps real payout dates. Clearing document 0 = not cleared yet.

Orders get `paid = {date, payout, amount, country}` (refunds: `paid.refund`), so income can be
counted on the date the money arrived. eMAG's invoices can be added as expenses dated on the
payout (paid by offset). Importing the same file again changes nothing.
"""
import base64
import datetime
import io
import re
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile

M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

# money collected by eMAG for an order: card online, Revolving, cash on delivery, RoPay, card/POS,
# WBS, D2D, voucher settlement (only rows whose Reference ID is an order id count as order money)
COLLECTION = ("KD", "P6", "KX", "LF", "LB", "D3", "D2", "KI", "KK", "KM", "DZ")
# money given back: card, cash on delivery, Revolving (refund / storno), RoPay, WBS, D2D, voucher storno
REFUND = ("ZC", "RM", "P7", "P8", "LM", "LS", "KJ", "KL", "KH")
INVOICE = ("DM", "DH")         # eMAG invoice, storno invoice
PAYOUT = ("ZP",)

# English export headers -> our keys (the Romanian page uses the same export)
HEADERS = {
    "document code": "code", "document type": "type", "document date": "date", "due date": "due",
    "status document": "status", "reference id": "ref", "order id": "order",
    "clearing document": "clearing", "clearing document year": "clearing_year",
    "document amount": "amount", "credit": "credit", "debit": "debit",
    "document currency": "currency", "marketplace platform": "platform", "company code": "company",
    "sap document id": "sap",
}


class PayoutError(Exception):
    pass


# ---------- xlsx ----------
def _col(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_xlsx(data):
    """First worksheet of an .xlsx file as a list of rows (lists of str/float/None)."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise PayoutError("This is not an .xlsx file. Use Descarcă XLS on the eMAG account statement page.")
    names = set(z.namelist())
    strings = []
    if "xl/sharedStrings.xml" in names:
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(M + "si"):
            strings.append("".join(t.text or "" for t in si.iter(M + "t")))
    sheet = "xl/worksheets/sheet1.xml"
    if sheet not in names:
        sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheets:
            raise PayoutError("The file has no worksheet.")
        sheet = sheets[0]
    rows = []
    for row in ET.fromstring(z.read(sheet)).iter(M + "row"):
        out = []
        for c in row.findall(M + "c"):
            i = _col(c.get("r") or "A")
            while len(out) < i:
                out.append(None)
            t, v = c.get("t"), c.find(M + "v")
            if t == "s" and v is not None:
                val = strings[int(v.text)]
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(M + "t"))
            elif v is None or v.text is None:
                val = None
            elif t in ("str", "b", "e"):
                val = v.text
            else:
                try:
                    val = float(v.text)
                except ValueError:
                    val = v.text
            out.append(val)
        rows.append(out)
    return rows


# ---------- values ----------
def _text(v):
    """Ids as text: 500012345.0 -> '500012345'."""
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else repr(v)
    s = str(v).strip()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".")[0]
    if re.fullmatch(r"\d+(\.\d+)?[eE]\+?\d+", s):
        s = str(int(float(s)))
    return s


def _num(v):
    if v is None or v == "":
        return 0.0
    if isinstance(v, float):
        return v
    s = str(v).strip().replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _date(v):
    """YYYY-MM-DD from '2026-12-07', '07.12.2026' or an Excel serial number."""
    if v is None or v == "":
        return ""
    if isinstance(v, float) or re.fullmatch(r"\d{5}(\.\d+)?", str(v).strip()):
        return (datetime.date(1899, 12, 30) + datetime.timedelta(days=int(float(v)))).isoformat()
    s = str(v).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return "%s-%s-%s" % m.groups()
    m = re.match(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", s)
    if m:
        return "%s-%02d-%02d" % (m.group(3), int(m.group(2)), int(m.group(1)))
    return ""


def _country(rec):
    p = str(rec.get("platform") or "")
    m = re.search(r"eMAG\s+(RO|HU|BG)", p, re.I)
    if m:
        return m.group(1).lower()
    c = str(rec.get("company") or "")[:2].lower()
    return c if c in ("ro", "hu", "bg") else "ro"


def _code(rec):
    c = str(rec.get("code") or "").strip().upper()
    if not c:
        m = re.search(r"\(([A-Z0-9]{2})\)\s*$", str(rec.get("type") or ""))
        c = m.group(1) if m else ""
    return c


def records(rows):
    """Statement rows as dicts keyed by HEADERS; skips the balance lines."""
    head = None
    for i, r in enumerate(rows):
        names = [str(x or "").strip().lower() for x in r]
        if "clearing document" in names and ("reference id" in names or "document code" in names):
            head, start = names, i + 1
            break
    if head is None:
        raise PayoutError("This does not look like an eMAG account statement export (no Clearing document / "
                          "Reference ID columns).")
    out = []
    for r in rows[start:]:
        rec = {}
        for j, name in enumerate(head):
            key = HEADERS.get(name)
            if key and j < len(r):
                rec[key] = r[j]
        if not _code(rec):
            continue        # "Initial balance" / "Actual balance" lines
        out.append(rec)
    return out


def payout_id(rec):
    doc = _text(rec.get("clearing"))
    if not doc or not doc.strip("0"):
        return ""      # not cleared yet
    year = _text(rec.get("clearing_year"))
    return "%s-%s" % (year, doc) if year else doc


def parse(data):
    """Group the statement by payout. Returns {"payouts": [...], "open": n} (open = not paid yet)."""
    recs = records(read_xlsx(data))
    payouts, order, open_rows = {}, [], 0
    for rec in recs:
        pid = payout_id(rec)
        if not pid:
            open_rows += 1
            continue
        if pid not in payouts:
            payouts[pid] = {"id": pid, "country": _country(rec), "date": "", "total": 0.0, "currency": "",
                            "offset": True, "last": "",
                            "collections": [], "refunds": [], "invoices": [], "other": []}
            order.append(pid)
        p = payouts[pid]
        code, amount = _code(rec), _num(rec.get("amount"))
        if not p["currency"] and rec.get("currency"):
            p["currency"] = str(rec["currency"])
        row = {"code": code, "type": str(rec.get("type") or code), "ref": _text(rec.get("ref")),
               "date": _date(rec.get("date")), "amount": round(-amount, 2)}
        p["last"] = max(p["last"], row["date"])
        order_ref = row["ref"].isdigit()
        if code in PAYOUT:
            p["date"] = max(p["date"], row["date"])
            p["total"] = round(p["total"] + amount, 2)
            p["offset"] = False
        elif code in COLLECTION and order_ref:
            p["collections"].append(row)
        elif code in REFUND and order_ref:
            row["amount"] = round(amount, 2)          # money given back
            p["refunds"].append(row)
        elif code in INVOICE and row["ref"]:
            row["amount"] = round(amount, 2)          # what eMAG charged you (storno: negative)
            p["invoices"].append(row)
        else:
            row["amount"] = round(amount, 2)
            p["other"].append(row)
    for pid in order:
        p = payouts[pid]
        if p["offset"]:
            # cleared inside eMAG (debts/collections moved between eMAG companies, compensations): no bank
            # payout of its own; the money counts as settled on the latest document date of the group
            p["date"] = p["last"]
        del p["last"]
    if not order and not open_rows:
        raise PayoutError("The file has no statement rows.")
    return {"payouts": [payouts[k] for k in order], "open": open_rows}


# ---------- matching against Atelier's data ----------
def _orders_by_emag(d):
    idx = {}
    for o in d.get("orders") or []:
        em = o.get("emag") or {}
        if em.get("id"):
            idx[((em.get("country") or "ro"), str(em["id"]))] = o
    return idx


def _expense_match(d, number, amount, date):
    """'exists' when an expense names this invoice, 'maybe' when one has the same amount within 20 days."""
    for e in d.get("expenses") or []:
        if e.get("emagInvoice") == number or (number and number in (str(e.get("item") or "") +
                                                                   " " + str(e.get("notes") or ""))):
            return "exists"
    try:
        day = datetime.date.fromisoformat(date)
    except ValueError:
        day = None
    for e in d.get("expenses") or []:
        if abs(float(e.get("cost") or 0) - amount) < 0.005 and day:
            try:
                if abs((datetime.date.fromisoformat(str(e.get("date"))[:10]) - day).days) <= 20:
                    return "maybe"
            except ValueError:
                pass
    return "new"


def preview(parsed, d, dates=None):
    """What an import would do. dates: {payout id: YYYY-MM-DD} for payouts without a ZP row."""
    dates = dates or {}
    idx = _orders_by_emag(d)
    imported = {p.get("id") for p in d.get("payouts") or []}
    out = []
    for p in parsed["payouts"]:
        day = p["date"] or _date(dates.get(p["id"]))
        rows = []
        for kind in ("collections", "refunds"):
            for r in p[kind]:
                o = idx.get((p["country"], r["ref"]))
                paid = (o or {}).get("paid") or {}
                if not o:
                    state = "missing"
                elif kind == "collections":
                    if paid.get("payout") == p["id"]:
                        state = "already"
                    elif not paid.get("payout"):
                        state = "new"
                    elif p.get("offset") and not paid.get("offset"):
                        # settled inside eMAG, but the order already has a real payout
                        # (bank payout or a collection entered elsewhere): keep that one
                        state = "kept"
                    else:
                        state = "moved"
                else:
                    state = "already" if (paid.get("refund") or {}).get("payout") == p["id"] else "new"
                rows.append(dict(r, kind=kind[:-1], state=state, order=(o or {}).get("id"),
                                 label=", ".join(str(i.get("product") or "") for i in (o or {}).get("items") or [])))
        inv = [dict(r, state=_expense_match(d, r["ref"], r["amount"], day or r["date"])) for r in p["invoices"]]
        out.append({"id": p["id"], "country": p["country"], "date": day, "needsDate": not p["date"],
                    "offset": p.get("offset", False),
                    "total": p["total"], "currency": p["currency"], "imported": p["id"] in imported,
                    "orders": rows, "invoices": inv, "other": p["other"]})
    return {"ok": True, "payouts": out, "open": parsed["open"]}


INVOICE_KIND = {"C": "commission"}


def _invoice_item(r):
    kind = INVOICE_KIND.get(r["ref"][:1].upper(), "invoice")
    return "eMAG %s %s%s" % (kind, r["ref"], " (storno)" if r["code"] == "DH" else "")


def apply(parsed, d, dates=None, expenses=None, now=None):
    """Mark orders paid and add the chosen eMAG invoices as expenses. Mutates d; returns a summary."""
    pv = preview(parsed, d, dates)
    want = set(expenses or [])
    idx = {o.get("id"): o for o in d.get("orders") or []}
    d.setdefault("expenses", [])
    d.setdefault("payouts", [])
    marked = refunds = added = 0
    touched = set()    # (order id, payout) set in this run: more rows for one order add up
    for p in pv["payouts"]:
        if not p["date"]:
            raise PayoutError("Set the payout date for %s first." % p["id"])
        for r in p["orders"]:
            o = idx.get(r["order"])
            if not o or r["state"] in ("already", "kept"):
                continue
            key = (r["kind"], r["order"], p["id"])
            paid = dict(o.get("paid") or {})
            if r["kind"] == "collection":
                if key in touched:
                    paid["amount"] = round(paid.get("amount", 0) + r["amount"], 2)
                else:
                    paid.update({"date": p["date"], "payout": p["id"], "amount": r["amount"],
                                 "country": p["country"]})
                    paid.pop("source", None)
                    if p.get("offset"):
                        paid["offset"] = True
                    else:
                        paid.pop("offset", None)
                    marked += 1
            else:
                ref = paid.get("refund") if key in touched else None
                paid["refund"] = {"date": p["date"], "payout": p["id"],
                                  "amount": round((ref or {}).get("amount", 0) + r["amount"], 2)}
                if not ref:
                    refunds += 1
            touched.add(key)
            o["paid"] = paid
        for r in p["invoices"]:
            if r["ref"] not in want or r["state"] == "exists":
                continue
            d["expenses"].append({
                "date": p["date"], "item": _invoice_item(r), "category": "eMAG fees", "cost": r["amount"],
                "notes": "Paid by offset in eMAG payout %s (invoice date %s)." % (p["id"], r["date"]),
                "emagInvoice": r["ref"], "id": uuid.uuid4().hex[:12], "review": True})
            added += 1
        rec = next((x for x in d["payouts"] if x.get("id") == p["id"]), None)
        if rec is None:
            rec = {"id": p["id"]}
            d["payouts"].append(rec)
        rec.update({"country": p["country"], "date": p["date"], "total": p["total"],
                    "offset": bool(p.get("offset")),
                    "orders": sum(1 for r in p["orders"] if r["kind"] == "collection"),
                    "imported": int(now if now is not None else time.time())})
    return {"ok": True, "marked": marked, "refunds": refunds, "expenses": added,
            "payouts": [p["id"] for p in pv["payouts"]]}


def decode(body):
    data = body.get("file")
    if not data:
        raise PayoutError("No file was sent.")
    try:
        return base64.b64decode(str(data).split(",")[-1])
    except Exception:
        raise PayoutError("The file could not be read.")


class Payouts:
    """The two server actions, on top of the shared data store."""

    def __init__(self, store):
        self.store = store

    def preview(self, body):
        return preview(parse(decode(body)), self.store.read() or {}, body.get("dates"))

    def apply(self, body):
        parsed = parse(decode(body))
        box = {}

        def fn(d):
            box["res"] = apply(parsed, d, body.get("dates"), body.get("expenses"))
            return True
        if not self.store.mutate(fn):
            raise PayoutError("Atelier has no data yet.")
        return box["res"]
