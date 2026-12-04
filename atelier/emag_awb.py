"""eMAG shipping labels (AWB): preview, create, download as A6 PDF and print.

Creating an AWB books a real courier, so the app always shows a preview first
(courier, parcels, weight, cash-on-delivery amount) and only creates it on an
explicit confirm. Reprinting an existing AWB never creates a new one.

eMAG RO, BG and HU are separate platforms: an order's label is created through
its own country's API, in that country's currency (RON / EUR / HUF), with the
courier account and pickup address chosen for that country.
"""
import json
import time

from emag_sync import CURRENCY, LABEL, EmagError, MultiSync, advance_status, gross_price, log


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return ""


def active_lines(order):
    out = []
    for line in order.get("products") or []:
        try:
            if int(line.get("status", 1)) == 0:
                continue
        except (TypeError, ValueError):
            pass
        if int(line.get("quantity") or 0) > 0:
            out.append(line)
    return out


def estimate_cod(order):
    """What the courier should collect. Products (with VAT) + shipping + vouchers.
    Only for cash-on-delivery orders; always shown to the user to confirm."""
    if order.get("payment_mode_id") != 1:
        return 0.0, []
    products = sum(gross_price(l) * int(l.get("quantity") or 1) for l in active_lines(order))
    shipping = _f(order.get("shipping_tax"))
    vouchers = 0.0
    for v in order.get("vouchers") or []:
        vouchers += _f(v.get("sale_price")) + _f(v.get("sale_price_vat"))
    parts = [("Products", round(products, 2))]
    if shipping:
        parts.append(("Shipping", round(shipping, 2)))
    if vouchers:
        parts.append(("Vouchers", round(vouchers, 2)))
    return round(max(0.0, products + shipping + vouchers), 2), parts


def receiver(order):
    c = order.get("customer") or {}
    name = first(c, "shipping_contact", "name", "billing_name")
    street = first(c, "shipping_street", "billing_street")
    r = {
        "name": first(c, "company") if c.get("legal_entity") == 1 and c.get("company") else name,
        "contact": name,
        "phone1": first(c, "shipping_phone", "phone_1", "billing_phone"),
        "legal_entity": 1 if c.get("legal_entity") == 1 else 0,
        "locality_id": int(_f(first(c, "shipping_locality_id", "billing_locality_id"), 0)),
        "street": street,
    }
    zipcode = first(c, "shipping_postal_code", "billing_postal_code")
    if zipcode:                    # eMAG: at least 1 character when sent
        r["zipcode"] = zipcode
    return r


def emag_id(v):
    """An eMAG id as eMAG wants it in AWB requests: digits as text ("148717039"), never a number.
    eMAG support (2026-12-04): with order_id as a number /awb/save answers "Order id doesn't exist",
    although its API reference types it as integer. Ids that are not plain numbers are kept as text."""
    s = str(v).strip()
    try:
        return str(int(float(s))) if s.replace(".", "", 1).isdigit() else s
    except ValueError:
        return s


def id_refused(err):
    """eMAG refused the request because of how an id was sent ("Order id doesn't exist")."""
    m = str(err).lower()
    return "id" in m and ("doesn't exist" in m or "does not exist" in m or "not exist" in m
                          or "not found" in m or "invalid" in m)


def quoted_id(v):
    """The order id between apostrophes, '584844540', as eMAG support asked on 2026-12-04
    ("ID-ul de comanda sa fie incadrat intre &#39;&#39;", &#39; being the apostrophe). The plain
    text id was refused with "Order id doesn't exist"."""
    return "'%s'" % emag_id(v).strip("'")


def id_variants(order_id):
    """order_id formats to try, in order: plain text, number, between apostrophes."""
    plain = emag_id(order_id).strip("'")
    out = [plain]
    if plain.isdigit():
        out.append(int(plain))
    out.append(quoted_id(plain))
    return out


# How the AWB is wrapped in the request. eMAG's reference lists the AWB fields as the request
# parameters (one AWB), while its other "save" actions take a list under "data". With the list,
# every order id format was refused with "Order id doesn't exist" (2026-12-05), which is also what
# eMAG answers when it finds no order_id where it looks. So the one-AWB forms are tried first.
ENVELOPES = [
    ("one AWB under data", lambda p: {"data": p}),
    ("one AWB, no data wrapper", lambda p: dict(p)),
    ("a list under data", lambda p: {"data": [p]}),
]


def awb_in(request):
    """The AWB inside a request, whatever the envelope."""
    d = request.get("data", request) if isinstance(request, dict) else request
    return d[0] if isinstance(d, list) else d


def save_attempts(payload):
    """(envelope name, request) pairs to try, in order: each envelope with each order id format."""
    return [(name, wrap(dict(payload, order_id=oid))) for name, wrap in ENVELOPES
            for oid in id_variants(payload["order_id"])]


def describe_id(v):
    if isinstance(v, int):
        return "a number"
    return "text between apostrophes" if str(v).startswith("'") else "text"


def shape(v):
    """Field names and value types of a request, without the values (for the contract test)."""
    if isinstance(v, dict):
        return {k: shape(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [shape(v[0])] if v else []
    return {bool: "bool", int: "int", float: "number", str: "text"}.get(type(v), type(v).__name__)


def sender(shipping):
    s = {
        "name": shipping.get("senderName") or "",
        "contact": shipping.get("senderName") or "",
        "phone1": shipping.get("senderPhone") or "",
        "locality_id": int(_f(shipping.get("senderLocalityId"), 0)),
        "street": shipping.get("senderStreet") or "",
    }
    if shipping.get("senderZip"):
        s["zipcode"] = str(shipping["senderZip"])
    if shipping.get("addressId"):
        s["address_id"] = emag_id(shipping["addressId"])
    return s


def with_pickup_address(shipping, addresses):
    """eMAG requires the sender's locality_id and street even when a pickup address is picked:
    copy them from that address (from /addresses/read) unless they are set by hand."""
    aid = str(shipping.get("addressId") or "")
    if not aid or (shipping.get("senderLocalityId") and shipping.get("senderStreet")):
        return shipping
    for a in addresses or []:
        if str(a.get("address_id")) == aid:
            out = dict(shipping)
            out["senderLocalityId"] = a.get("locality_id") or out.get("senderLocalityId")
            out["senderStreet"] = a.get("address") or out.get("senderStreet")
            if a.get("zipcode") and not out.get("senderZip"):
                out["senderZip"] = a["zipcode"]
            return out
    return shipping


def redacted(payload):
    """The AWB request for the log, without the customer's name, phone and street."""
    p = json.loads(json.dumps(payload))
    r = p.get("receiver") or {}
    for k in ("name", "contact", "phone1", "phone2", "street"):
        if r.get(k):
            r[k] = "<%d chars>" % len(str(r[k]))
    return p


DEFAULT_BOX_G = 200     # box + filling when a product has no packaging weight


def num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def parcel_weight(data, order):
    """Parcel weight for an Atelier order, from its products: printed material + inventory materials
    (e.g. a tea light, by their unit weight) for every item, plus one box (the heaviest packaging of
    the products in it). Returns {"kg", "grams", "parts", "missing"} or None when no product is known."""
    data = data or {}
    products = {p.get("name"): p for p in data.get("products") or []}
    inventory = {i.get("id"): i for i in data.get("inventory") or [] if i.get("id")}
    shipping = (data.get("settings") or {}).get("shipping") or {}
    default_box = num(shipping.get("boxWeight")) or DEFAULT_BOX_G
    material = extras = 0.0
    box = 0.0
    extra_names, missing = {}, []
    known = False
    for it in (order or {}).get("items") or []:
        p = products.get(it.get("product"))
        qty = num(it.get("quantity")) or 1
        if p is None:
            missing.append("%s (not an Atelier product)" % (it.get("product") or "?"))
            continue
        known = True
        material += num(p.get("materialWeight")) * qty
        if not num(p.get("materialWeight")):
            missing.append("%s: material weight" % p.get("name"))
        for m in p.get("materials") or []:
            inv = inventory.get(m.get("invId"))
            if inv is None:
                continue
            n = num(m.get("qty")) * qty
            if not num(inv.get("weight")):
                missing.append("%s: weight per unit" % inv.get("name"))
            extras += num(inv.get("weight")) * n
            extra_names[inv.get("name")] = extra_names.get(inv.get("name"), 0) + n
        box = max(box, num(p.get("packagingWeight")))
    if not known:
        return None
    box_note = "box"
    if not box:
        box, box_note = default_box, "box (default)"
    grams = material + extras + box
    kg = max(0.1, -(-round(grams) // 10) / 100.0)      # round up to 10 g
    parts = ["%g g material" % round(material)]
    if extra_names:
        parts.append("%s %g g" % (" + ".join("%g× %s" % (n, name) for name, n in extra_names.items()), round(extras)))
    parts.append("%s %g g" % (box_note, round(box)))
    return {"kg": round(kg, 2), "grams": round(grams), "parts": parts, "missing": sorted(set(missing))}


def preview(order, shipping, country="ro"):
    cod, parts = estimate_cod(order)
    where = "" if country == "ro" else " for %s" % LABEL.get(country, country)
    details = order.get("details") or {}
    r = receiver(order)
    c = order.get("customer") or {}
    problems = []
    if not shipping.get("addressId") and not (shipping.get("senderLocalityId") and shipping.get("senderStreet")):
        problems.append("Pick your pickup address%s in Settings > Shipping labels." % where)
    if not shipping.get("senderName") or not shipping.get("senderPhone"):
        problems.append("Fill in the sender name and phone in Settings > Shipping labels.")
    if not r["locality_id"] or not r["street"]:
        problems.append("eMAG did not send the customer's delivery address on this order.")
    if order.get("status") in (0, 5):
        problems.append("This order is cancelled or returned on eMAG.")
    elif order.get("status") == 4:
        problems.append("This order is already finalized (shipped) on eMAG, so it already has a label. "
                        "Creating another would book a second courier.")
    return {
        "order_id": order.get("id"),
        "country": country,
        "currency": CURRENCY.get(country, "RON"),
        "status": order.get("status"),
        "payment": {1: "cash on delivery", 2: "bank transfer", 3: "card"}.get(order.get("payment_mode_id"), ""),
        "cod": cod,
        "cod_parts": parts,
        "city": first(c, "shipping_city", "billing_city"),
        "locker": details.get("locker_name") or details.get("locker_id") or "",
        "items": [{"name": l.get("name"), "quantity": int(l.get("quantity") or 1)} for l in active_lines(order)],
        "courier_locked": bool(order.get("enforced_vendor_courier_accounts")),
        "acknowledge": order.get("status") == 1,
        "problems": problems,
    }


def build_payload(order, shipping, weight, parcels, cod, currency="RON"):
    details = order.get("details") or {}
    payload = {
        "order_id": emag_id(order["id"]),     # as text; _save also tries the other formats
        "sender": sender(shipping),
        "receiver": receiver(order),
        "is_oversize": 0,
        "envelope_number": 0,
        "parcel_number": max(1, int(parcels or 1)),
        "weight": round(max(0.1, _f(weight, 0.5)), 2),
        "cod": round(max(0.0, _f(cod)), 2),
        "currency": currency,
        "observation": shipping.get("observation") or "",
    }
    if details.get("locker_id"):          # the customer's easybox / locker (the portal sends it too)
        payload["locker_id"] = emag_id(details["locker_id"])
    enforced = order.get("enforced_vendor_courier_accounts") or []
    acct = shipping.get("courierAccountId")
    if enforced:
        ids = [int(_f(a.get("account_id") if isinstance(a, dict) else a, 0)) for a in enforced]
        acct = acct if acct and int(_f(acct, 0)) in ids else (ids[0] if ids else None)
    if acct:
        payload["courier_account_id"] = int(_f(acct, 0))
    if shipping.get("dropoffLocker"):
        payload["dropoff_locker"] = 1
    return payload


def shipping_for(settings_shipping, country):
    """Shipping settings for one country. Sender name/phone, weight and parcels are shared;
    courier account and pickup address are per eMAG platform (RO keeps the top-level ones)."""
    base = dict(settings_shipping or {})
    per = (base.pop("countries", None) or {}).get(country) or {}
    if country != "ro":
        for k in ("courierAccountId", "addressId", "senderLocalityId", "senderStreet"):
            base.pop(k, None)
    base.update({k: v for k, v in per.items() if v not in (None, "")})
    return base


def find_awb_ids(results):
    """Pull emag_id / awb_number / reservation_id out of an /awb/save or /awb/read answer."""
    found = {}

    def walk(x):
        if isinstance(x, list):
            for i in x:
                walk(i)
        elif isinstance(x, dict):
            if x.get("reservation_id") and "reservation_id" not in found:
                found["reservation_id"] = int(x["reservation_id"])
            awb = x.get("awb")
            if isinstance(awb, (list, dict)):
                walk(awb)
            if x.get("emag_id") and "emag_id" not in found and ("awb_number" in x or "awb_barcode" in x):
                found["emag_id"] = int(x["emag_id"])
                if x.get("awb_number"):
                    found["awb_number"] = str(x["awb_number"])
    walk(results)
    if "emag_id" not in found and isinstance(results, dict) and results.get("emag_id"):
        found["emag_id"] = int(results["emag_id"])
    return found


class Labels:
    def __init__(self, syncs, store, printer_send, render_pdf):
        self.syncs = syncs if isinstance(syncs, MultiSync) else MultiSync(syncs)
        self.store = store
        self.printer_send = printer_send  # bytes -> None, raises on failure
        self.gate = None                  # hours.Gate: no AWB / printing outside working hours
        self.render_pdf = render_pdf      # pdf bytes -> TSPL bytes

    def client(self, country="ro"):
        return self.syncs.get(country).client

    def _shipping(self, country):
        d = self.store.read() or {}
        return shipping_for(((d.get("settings") or {}).get("shipping")) or {}, country)

    def read_order(self, order_id, country="ro"):
        res = self.client(country).call("/order/read", {"id": int(order_id)}) or []
        if isinstance(res, dict):
            res = [res]
        if not res:
            raise EmagError("%s has no order #%s on this account." % (LABEL.get(country, "eMAG"), order_id))
        return res[0]

    def preview(self, order_id, country="ro"):
        country = (country or "ro").lower()
        order = self.read_order(order_id, country)
        p = preview(order, self._shipping(country), country)
        p["existing"] = self._existing(order_id, country)
        data = self.store.read() or {}
        p["weight"] = parcel_weight(data, self._find(data, order_id, country))
        return p

    def _find(self, d, order_id, country):
        for o in d.get("orders") or []:
            em = o.get("emag") or {}
            if str(em.get("id")) == str(order_id) and (em.get("country") or "ro") == country:
                return o
        return None

    def _existing(self, order_id, country="ro"):
        o = self._find(self.store.read() or {}, order_id, country)
        return ((o or {}).get("emag") or {}).get("awb") or None

    def _require_open(self, what, force):
        if self.gate is not None:
            try:
                self.gate.require(what, force)
            except PermissionError as e:
                raise EmagError(str(e))

    def create(self, order_id, weight, parcels, cod, do_print=True, country="ro", force=False):
        country = (country or "ro").lower()
        self._require_open("No AWB is made (it books the courier)", force)
        existing = self._existing(order_id, country)
        if existing:
            raise EmagError("Order #%s already has AWB %s - use Reprint." % (
                order_id, existing.get("number") or existing.get("emag_id")))
        client = self.client(country)
        order = self.read_order(order_id, country)
        shipping = self._shipping(country)
        try:
            shipping = with_pickup_address(shipping, client.call("/addresses/read"))
        except EmagError as e:
            log("could not read the pickup addresses: %s" % e)
        problems = preview(order, shipping, country)["problems"]
        if problems:
            raise EmagError(" ".join(problems))
        if int(order.get("status") or 0) == 1:
            # eMAG issues AWBs only for acknowledged (in progress) orders; for a New one /awb/save
            # answers "Order id doesn't exist". Making the label means you are handling it, so say so.
            client.call("/order/acknowledge/%s" % int(order_id))
            log("acknowledged %s order %s before making its AWB" % (LABEL.get(country, country), order_id))
            self._acknowledged(order_id, country)
        payload = build_payload(order, shipping, weight, parcels, cod, CURRENCY.get(country, "RON"))
        try:
            res = self._save(client, payload, country, order_id)
        except EmagError as e:
            log("AWB refused for %s order %s: %s; request: %s; order: %s" % (
                LABEL.get(country, country), order_id, e, json.dumps(redacted(payload)), json.dumps(
                    {k: order.get(k) for k in ("status", "type", "is_complete", "delivery_mode",
                                               "payment_mode_id", "enforced_vendor_courier_accounts")})))
            raise
        ids = find_awb_ids(res)
        if "emag_id" not in ids and ids.get("reservation_id"):
            ids.update(find_awb_ids(client.call("/awb/read", {"reservation_id": ids["reservation_id"]})))
        if "emag_id" not in ids:
            raise EmagError("eMAG created the AWB but did not return its id; check the order in the eMAG "
                            "portal before trying again.")
        awb = {"emag_id": ids["emag_id"], "number": ids.get("awb_number") or "",
               "reservation_id": ids.get("reservation_id"), "created": int(time.time())}
        log("AWB created for %s order %s: %s" % (LABEL.get(country, country), order_id, awb))
        self._remember(order_id, awb, country)
        out = {"ok": True, "awb": awb, "printed": False}
        if do_print:
            out.update(self._print(awb, country, force))
        return out

    def _save(self, client, payload, country, order_id):
        """/awb/save. While eMAG answers that the order id does not exist, try the next request form
        (see save_attempts: envelope x order id format), each once. A refused request creates
        nothing, so this cannot book a second courier. The log says which form eMAG accepted."""
        attempts = save_attempts(payload)
        refused = []
        for n, (envelope, request) in enumerate(attempts):
            oid = awb_in(request)["order_id"]
            try:
                res = client.call("/awb/save", request)
            except EmagError as e:
                if not id_refused(e):
                    raise
                refused.append("%s, id as %s" % (envelope, describe_id(oid)))
                if n == len(attempts) - 1:
                    raise EmagError("%s - eMAG refused every request form Atelier knows (%s). Send Settings > "
                                    "eMAG sync > Last eMAG calls to eMAG support." % (e, "; ".join(refused)))
                log("eMAG refused the AWB as %s with order id %r (%s); trying the next form" % (envelope, oid, e))
                continue
            log("AWB accepted for %s order %s as %s, order id as %s%s; shape: %s" % (
                LABEL.get(country, country), order_id, envelope, describe_id(oid),
                " (after %d refused forms - tell the developer)" % n if n else "",
                json.dumps(shape(request), sort_keys=True)))
            return res

    def reprint(self, order_id, country="ro", force=False):
        country = (country or "ro").lower()
        self._require_open("Labels are not printed", force)
        existing = self._existing(order_id, country)
        if not existing:
            raise EmagError("Order #%s has no AWB created from Atelier yet." % order_id)
        out = {"ok": True, "awb": existing, "printed": False}
        out.update(self._print(existing, country, force))
        return out

    def _acknowledged(self, order_id, country="ro"):
        sync = self.syncs.get(country)
        rec = sync.state["orders"].setdefault(str(order_id), {"status": 2, "seen": time.time()})
        rec["ack_tried"] = True
        if rec.get("status") == 1:
            rec["status"] = 2
        sync._save_state()

        def fn(d):
            o = self._find(d, order_id, country)
            if o is None:
                return False
            o["emag"]["status"] = max(2, int(o["emag"].get("status") or 0))
            o["status"] = advance_status(o.get("status"), "In Progress")
            return True
        self.store.mutate(fn)

    def _remember(self, order_id, awb, country="ro"):
        def fn(d):
            o = self._find(d, order_id, country)
            if o is None:
                return False
            o["emag"]["awb"] = awb
            o["status"] = advance_status(o.get("status"), "In Progress")   # label made = being prepared
            return True
        self.store.mutate(fn)
        sync = self.syncs.get(country)
        rec = sync.state["orders"].setdefault(str(order_id), {"status": 3, "seen": time.time()})
        ref = {"emag_id": awb["emag_id"]}
        rec.setdefault("awb", [])
        if ref not in rec["awb"]:
            rec["awb"].append(ref)
        sync._save_state()

    def _print(self, awb, country="ro", force=False):
        try:
            pdf = self.client(country).get_raw("/awb/read_pdf", {"emag_id": awb["emag_id"], "awb_format": "A6"})
            if not pdf.startswith(b"%PDF"):
                raise EmagError("eMAG did not return a PDF for AWB %s." % awb["emag_id"])
            res = self.printer_send(self.render_pdf(pdf), "AWB %s" % (awb.get("number") or awb["emag_id"]), force)
            if isinstance(res, dict) and res.get("queued"):
                return {"printed": False, "queued": True, "waiting": res.get("waiting"), "reason": res.get("reason")}
            return {"printed": True}
        except Exception as e:  # the AWB exists either way; report the print problem
            return {"printed": False, "print_error": str(e)}
