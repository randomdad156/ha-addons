"""StartCo invoicing: the invoice for an eMAG order, issued when its shipping label is made,
then attached to the eMAG order.

API: https://api.cloud.startco.ro/developer/docs (header `Authorization: <API key>`).
Choices (2026-12-08): not a VAT payer, so every line is at 0% VAT; each country invoices in its
eMAG currency (RON / EUR / HUF); one invoice per order, never two: an attempt that got no answer
is never repeated by itself.
"""
import json
import re
import threading
import time
import urllib.error
import urllib.request

from emag_sync import CURRENCY, LABEL, EmagError, connection, gross_price, log, order_charges

BASE = "https://api.cloud.startco.ro"
VAT = 0                          # not a VAT payer
NO_ID = "0000000000000"          # individuals without a CNP on the order
UM = "BUC"
PING_MINUTES = 5
DEFAULTS = {"auto": False, "series": "", "upload": True, "language": "ro"}


class StartcoError(EmagError):
    """answered=True: StartCo answered with an error, so nothing was created."""

    def __init__(self, msg, answered=False):
        EmagError.__init__(self, msg)
        self.answered = answered


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def settings(data):
    out = dict(DEFAULTS)
    out.update(((data or {}).get("settings") or {}).get("invoicing") or {})
    return out


def _error_text(code, body):
    try:
        j = json.loads(body)
    except Exception:
        return "HTTP %s" % code
    if not isinstance(j, dict):
        return "HTTP %s" % code
    msg = j.get("message") or j.get("error") or "HTTP %s" % code
    if isinstance(msg, list):
        msg = "; ".join(str(m) for m in msg)
    details = j.get("errors")
    if details:
        msg = "%s (%s)" % (msg, json.dumps(details, ensure_ascii=False)[:300])
    if j.get("code"):
        msg = "%s [%s]" % (msg, j["code"])
    return msg


class Client:
    def __init__(self, key, urlopen=None, clock=time.time):
        self.key = (key or "").strip()
        self._urlopen = urlopen or urllib.request.urlopen
        self.clock = clock
        self.state = {"last_run": None, "last_ok": None, "last_error": None}

    def configured(self):
        return bool(self.key)

    def call(self, method, path, body=None):
        if not self.key:
            raise StartcoError("StartCo is not set up: add the API key in Settings > Apps > Atelier > "
                               "Configuration (startco_api_key).", answered=True)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method, headers={
            "Authorization": self.key, "Accept": "application/json", "Content-Type": "application/json"})
        self.state["last_run"] = self.clock()
        try:
            with self._urlopen(req, timeout=40) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            text = _error_text(e.code, e.read().decode("utf-8", "replace"))
            if e.code in (401, 403):
                self._down("StartCo refused the API key (%s)" % text)
            elif e.code >= 500:
                self._down("StartCo error (%s)" % text)
            else:
                self._up()          # reached and answered: the connection works
            raise StartcoError("StartCo: %s" % text, answered=e.code < 500)
        except Exception as e:      # no answer: we do not know what happened on their side
            self._down("could not reach StartCo: %s" % e)
            raise StartcoError("Could not reach StartCo: %s" % e)
        self._up()
        try:
            return json.loads(raw) if raw.strip() else {}
        except ValueError:
            raise StartcoError("StartCo answered something that is not JSON on %s" % path, answered=True)

    def _up(self):
        self.state["last_ok"] = self.clock()
        self.state["last_error"] = None

    def _down(self, msg):
        if msg != self.state.get("last_error"):
            log("StartCo: %s" % msg)
        self.state["last_error"] = msg

    def connection(self):
        if not self.key:
            return {"state": "off", "detail": "StartCo is not set up"}
        return connection([dict(self.state, label="StartCo")], self.clock(), PING_MINUTES)

    def series(self):
        res = self.call("GET", "/developer/series") or []
        return [s for s in res if isinstance(s, dict) and s.get("type") == "invoice"]

    def loop(self):
        while True:
            try:
                self.call("GET", "/developer/series")
            except StartcoError:
                pass
            time.sleep(PING_MINUTES * 60)


# ---------- the invoice ----------
def buyer(order, country):
    c = order.get("customer") or {}
    land = str(c.get("billing_country") or c.get("shipping_country") or country).strip().upper()[:2] or "RO"
    company = c.get("legal_entity") == 1 and str(c.get("code") or "").strip()
    name = str(c.get("billing_name") or c.get("name") or c.get("shipping_contact") or "").strip()
    out = {
        "type": "business" if company else "personal",
        "identifier": str(c.get("code")).strip() if company else NO_ID,
        "name": str(c.get("company") or name).strip() if company else name,
        "address": str(c.get("billing_street") or c.get("shipping_street") or "").strip(),
        "city": str(c.get("billing_city") or c.get("shipping_city") or "").strip(),
        "state": str(c.get("billing_suburb") or c.get("shipping_suburb") or "").strip(),
        "country": land,
        "saveToDb": False,
    }
    if company and c.get("registration_number"):
        out["number"] = str(c["registration_number"]).strip()
    for src, dst in (("email", "email"), ("billing_phone", "phone")):
        if c.get(src):
            out[dst] = str(c[src]).strip()
    return {k: v for k, v in out.items() if v not in ("", None)}


def lines(order):
    """What the buyer pays, line by line: products, shipping, vouchers (with eMAG's VAT included,
    since we charge no VAT ourselves). The total equals the cash-on-delivery amount."""
    out = []
    for line in order.get("products") or []:
        try:
            if int(line.get("status", 1)) == 0:
                continue
        except (TypeError, ValueError):
            pass
        qty = int(line.get("quantity") or 0)
        if qty <= 0:
            continue
        out.append({"name": str(line.get("name") or line.get("part_number") or "Produs")[:250],
                    "price": round(gross_price(line), 2), "qty": qty})
    shipping, vouchers = order_charges(order)
    if shipping:
        out.append({"name": "Transport", "price": round(shipping, 2), "qty": 1})
    if vouchers:
        out.append({"name": "Voucher eMAG", "price": round(vouchers, 2), "qty": 1})
    for p in out:
        p.update({"um": UM, "risky": False, "tva": VAT, "includeTva": False})
    return out


def build_invoice(order, country, cfg, today):
    """The POST /developer/invoice body for an eMAG order."""
    products = lines(order)
    if not products:
        raise StartcoError("eMAG order #%s has no products to invoice." % order.get("id"), answered=True)
    return {
        "series": cfg["series"],
        "currency": CURRENCY.get(country, "RON"),
        "dateEmitted": today,
        "dateDue": today,
        "language": cfg.get("language") or "ro",
        "orderReference": "%s %s" % (LABEL.get(country, "eMAG"), order.get("id")),
        "client": buyer(order, country),
        "products": products,
    }


class Invoices:
    """Issues and attaches invoices; remembers them on the Atelier order (emag.invoice)."""

    def __init__(self, client, store, labels, notifier=None, today=None, clock=time.time):
        self.client = client
        self.store = store
        self.labels = labels            # emag_awb.Labels: eMAG clients, orders
        self.notifier = notifier
        self.today = today or (lambda: time.strftime("%Y-%m-%d"))
        self.clock = clock
        self._lock = threading.Lock()

    def _notify(self, title, msg, tag):
        if self.notifier:
            try:
                self.notifier.send(title, msg, tag)
            except Exception as e:
                log("notification failed: %s" % e)

    def status(self):
        return {"ok": True, "configured": self.client.configured(), "connection": self.client.connection(),
                "settings": settings(self.store.read())}

    def _invoice(self, order_id, country):
        o = self.labels._find(self.store.read() or {}, order_id, country)
        if o is None:
            raise StartcoError("Order #%s is not in Atelier: import it first, then issue the invoice." % order_id,
                               answered=True)
        return dict((o.get("emag") or {}).get("invoice") or {})

    def _set(self, order_id, country, fn):
        def mut(d):
            o = self.labels._find(d, order_id, country)
            if o is None:
                return False
            inv = (o.get("emag") or {}).get("invoice") or {}
            new = fn(dict(inv))
            if new is None:
                o["emag"].pop("invoice", None)
            else:
                o["emag"]["invoice"] = new
            return True
        self.store.mutate(mut)

    def issue(self, order_id, country="ro", emag_order=None, force=False):
        country = (country or "ro").lower()
        with self._lock:
            cfg = settings(self.store.read())
            if not cfg.get("series"):
                raise StartcoError("Choose the invoice series in Settings > Invoices (StartCo).", answered=True)
            inv = self._invoice(order_id, country)
            if inv.get("id"):
                raise StartcoError("Order #%s already has invoice %s %s." % (
                    order_id, inv.get("series"), inv.get("number")), answered=True)
            if inv.get("started") and not force:
                raise StartcoError(
                    "Atelier asked StartCo for this order's invoice on %s and got no answer, so it may "
                    "exist already. Check StartCo; if there is none, issue it again." % time.strftime(
                        "%d.%m %H:%M", time.localtime(inv["started"])), answered=True)
            order = emag_order or self.labels.read_order(order_id, country)
            body = build_invoice(order, country, cfg, self.today())
            self._set(order_id, country, lambda i: {"started": int(self.clock())})
            try:
                res = self.client.call("POST", "/developer/invoice", body)
            except StartcoError as e:
                if e.answered:          # refused: nothing was created
                    self._set(order_id, country, lambda i: None)
                log("invoice refused for %s order %s: %s" % (LABEL.get(country, country), order_id, e))
                raise
            if not isinstance(res, dict) or not res.get("id"):
                raise StartcoError("StartCo did not return the invoice; check StartCo before issuing again.")
            rec = {"id": res["id"], "series": res.get("series") or cfg["series"], "number": res.get("number"),
                   "total": res.get("total"), "currency": res.get("currency") or body["currency"],
                   "shareUrl": res.get("shareUrl") or "", "issued": int(self.clock())}
            self._set(order_id, country, lambda i: rec)
            log("invoice %s %s issued for %s order %s" % (rec["series"], rec["number"],
                                                         LABEL.get(country, country), order_id))
        out = {"ok": True, "invoice": rec}
        if cfg.get("upload", True):
            try:
                out.update(self.upload(order_id, country))
            except EmagError as e:
                out["upload_error"] = str(e)
        return out

    def upload(self, order_id, country="ro"):
        """Attach the invoice PDF to the eMAG order (eMAG downloads it from StartCo's link)."""
        country = (country or "ro").lower()
        inv = self._invoice(order_id, country)
        if not inv.get("id"):
            raise StartcoError("Order #%s has no invoice from Atelier yet." % order_id, answered=True)
        fresh = self.client.call("GET", "/developer/invoice/%s" % inv["id"]) or {}
        url = fresh.get("downloadUrl")
        if not url:
            raise StartcoError("StartCo gave no PDF link for invoice %s %s." % (inv.get("series"), inv.get("number")))
        self.labels.client(country).call("/order/attachments/save", {"data": [{
            "order_id": int(order_id), "name": "Factura %s %s" % (inv.get("series"), inv.get("number")),
            "url": url, "type": 1, "force_download": 1}]})
        self._set(order_id, country, lambda i: dict(i, uploaded=int(self.clock())))
        log("invoice %s %s attached to %s order %s" % (inv.get("series"), inv.get("number"),
                                                      LABEL.get(country, country), order_id))
        return {"uploaded": True}

    def for_label(self, order_id, country, emag_order):
        """Called right after an AWB is made. Never raises: the label is made either way.
        Returns {"text": ...} for the label message, or None when invoicing is off."""
        cfg = settings(self.store.read())
        if not (cfg.get("auto") and self.client.configured()):
            return None
        try:
            res = self.issue(order_id, country, emag_order)
        except EmagError as e:
            self._notify("Invoice not issued", "%s order #%s: %s" % (LABEL.get(country, "eMAG"), order_id, e),
                         "invoice-%s" % order_id)
            return {"ok": False, "text": "invoice not issued: %s" % e}
        inv = res["invoice"]
        text = "invoice %s %s" % (inv["series"], inv["number"])
        if res.get("upload_error"):
            text += " (not attached to eMAG: %s)" % res["upload_error"]
            self._notify("Invoice not attached to eMAG", "%s order #%s: invoice %s %s was issued but not attached "
                         "to the eMAG order: %s" % (LABEL.get(country, "eMAG"), order_id, inv["series"],
                                                    inv["number"], res["upload_error"]), "invoice-%s" % order_id)
        elif res.get("uploaded"):
            text += ", attached to eMAG"
        return {"ok": True, "text": text, "invoice": inv}


# ---------- expenses: which ones are declared (in StartCo) ----------

def doc_key(v):
    return re.sub(r"[\s]+", "", str(v or "")).upper()


def expense_number(e):
    """The document number an Atelier expense is known by: eMAG's invoice number or the one typed in."""
    return doc_key(e.get("emagInvoice") or e.get("docNumber"))


class Expenses:
    """Links Atelier expenses to the documents in StartCo (GET /developer/expense, read only).

    An expense counts as declared (and on the Taxes page) only when it is linked (expense.startcoDoc).
    - an expense with a document number (eMAG invoice number, or typed in) is linked when StartCo has
      a document with that number;
    - a linked expense whose number StartCo no longer lists is marked startcoMissing (not counted),
      but only when every StartCo document of that year has its number (an unread document has none
      yet, so it might be that one).
    Nothing is ever sent to StartCo.
    """
    YEARS_BACK = 1

    def __init__(self, client, store, clock=time.time):
        self.client = client
        self.store = store
        self.clock = clock
        self.last = None
        self._lock = threading.Lock()

    def _docs(self, year):
        res = self.client.call("GET", "/developer/expense?fromDate=%d-01-01&toDate=%d-12-31" % (year, year)) or []
        return [r for r in res if isinstance(r, dict)]

    def link(self, dry=False):
        with self._lock:
            this = int(time.strftime("%Y", time.localtime(self.clock())))
            years = list(range(this - self.YEARS_BACK, this + 1))
            known, complete = {}, {}
            for y in years:
                docs = self._docs(y)
                complete[y] = all(doc_key(r.get("number")) for r in docs)
                for r in docs:
                    k = doc_key(r.get("number"))
                    if k:
                        known[k] = r
            out = {"linked": [], "missing": [], "back": [], "years": years,
                   "unread": [y for y in years if not complete[y]]}

            def fn(d):
                changed = False
                for e in d.get("expenses") or []:
                    try:
                        y = int(str(e.get("date") or "")[:4])
                    except ValueError:
                        continue
                    if y not in years:
                        continue
                    num = expense_number(e) or doc_key(e.get("startcoDoc"))
                    label = "%s %s (%s)" % (e.get("date") or "", e.get("item") or "", num or "no number")
                    if num and num in known:
                        if doc_key(e.get("startcoDoc")) != num:
                            out["linked"].append(label)
                            if not dry:
                                e["startcoDoc"] = known[num].get("number")
                                changed = True
                        if e.get("startcoMissing"):
                            out["back"].append(label)
                            if not dry:
                                e.pop("startcoMissing", None)
                                changed = True
                    elif e.get("startcoDoc") and complete[y] and not e.get("startcoMissing"):
                        out["missing"].append(label)
                        if not dry:
                            e["startcoMissing"] = True
                            changed = True
                return changed

            if dry:
                fn(json.loads(json.dumps(self.store.read() or {})))
            else:
                self.store.mutate(fn)
            out.update(ok=True, dry=dry, documents=len(known), at=int(self.clock()))
            if not dry:
                self.last = out
                if out["linked"] or out["missing"] or out["back"]:
                    log("expenses: %d linked to StartCo, %d no longer in StartCo, %d back" % (
                        len(out["linked"]), len(out["missing"]), len(out["back"])))
            return out

    def loop(self, first_wait=600, every=3600):
        time.sleep(first_wait)
        while True:
            try:
                self.link()
            except StartcoError as e:
                log("expenses not checked in StartCo: %s" % e)
            except Exception as e:     # keep the thread alive
                log("expenses check failed: %r" % e)
            time.sleep(every)
