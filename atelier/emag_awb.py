"""eMAG shipping labels (AWB): preview, create, download as A6 PDF and print.

Creating an AWB books a real courier, so the app always shows a preview first
(courier, parcels, weight, cash-on-delivery amount) and only creates it on an
explicit confirm. Reprinting an existing AWB never creates a new one.
"""
import time

from emag_sync import EmagError, gross_price, log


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
    return {
        "name": first(c, "company") if c.get("legal_entity") == 1 and c.get("company") else name,
        "contact": name,
        "phone1": first(c, "shipping_phone", "phone_1", "billing_phone"),
        "legal_entity": 1 if c.get("legal_entity") == 1 else 0,
        "locality_id": int(_f(first(c, "shipping_locality_id", "billing_locality_id"), 0)),
        "street": street,
        "zipcode": first(c, "shipping_postal_code", "billing_postal_code"),
    }


def sender(shipping):
    s = {
        "name": shipping.get("senderName") or "",
        "contact": shipping.get("senderName") or "",
        "phone1": shipping.get("senderPhone") or "",
        "locality_id": int(_f(shipping.get("senderLocalityId"), 0)),
        "street": shipping.get("senderStreet") or "",
    }
    if shipping.get("addressId"):
        s["address_id"] = str(shipping["addressId"])
    return s


def preview(order, shipping):
    cod, parts = estimate_cod(order)
    details = order.get("details") or {}
    r = receiver(order)
    c = order.get("customer") or {}
    problems = []
    if not shipping.get("addressId") and not (shipping.get("senderLocalityId") and shipping.get("senderStreet")):
        problems.append("Pick your pickup address in Settings > Shipping labels.")
    if not shipping.get("senderName") or not shipping.get("senderPhone"):
        problems.append("Fill in the sender name and phone in Settings > Shipping labels.")
    if not r["locality_id"] or not r["street"]:
        problems.append("eMAG did not send the customer's delivery address on this order.")
    if order.get("status") in (0, 5):
        problems.append("This order is cancelled or returned on eMAG.")
    return {
        "order_id": order.get("id"),
        "status": order.get("status"),
        "payment": {1: "cash on delivery", 2: "bank transfer", 3: "card"}.get(order.get("payment_mode_id"), ""),
        "cod": cod,
        "cod_parts": parts,
        "city": first(c, "shipping_city", "billing_city"),
        "locker": details.get("locker_name") or details.get("locker_id") or "",
        "items": [{"name": l.get("name"), "quantity": int(l.get("quantity") or 1)} for l in active_lines(order)],
        "courier_locked": bool(order.get("enforced_vendor_courier_accounts")),
        "problems": problems,
    }


def build_payload(order, shipping, weight, parcels, cod):
    details = order.get("details") or {}
    payload = {
        "order_id": int(order["id"]),
        "sender": sender(shipping),
        "receiver": receiver(order),
        "is_oversize": 0,
        "envelope_number": 0,
        "parcel_number": max(1, int(parcels or 1)),
        "weight": round(max(0.1, _f(weight, 0.5)), 2),
        "cod": round(max(0.0, _f(cod)), 2),
        "currency": shipping.get("currency") or "RON",
        "observation": shipping.get("observation") or "",
    }
    if details.get("locker_id"):
        payload["locker_id"] = str(details["locker_id"])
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
    def __init__(self, sync, store, printer_send, render_pdf):
        self.sync = sync
        self.client = sync.client
        self.store = store
        self.printer_send = printer_send  # bytes -> None, raises on failure
        self.render_pdf = render_pdf      # pdf bytes -> TSPL bytes

    def _shipping(self):
        d = self.store.read() or {}
        return ((d.get("settings") or {}).get("shipping")) or {}

    def read_order(self, order_id):
        res = self.client.call("/order/read", {"id": int(order_id)}) or []
        if isinstance(res, dict):
            res = [res]
        if not res:
            raise EmagError("eMAG has no order #%s on this account." % order_id)
        return res[0]

    def preview(self, order_id):
        order = self.read_order(order_id)
        p = preview(order, self._shipping())
        p["existing"] = self._existing(order_id)
        return p

    def _existing(self, order_id):
        d = self.store.read() or {}
        for o in d.get("orders") or []:
            em = o.get("emag") or {}
            if str(em.get("id")) == str(order_id) and em.get("awb"):
                return em["awb"]
        return None

    def create(self, order_id, weight, parcels, cod, do_print=True):
        existing = self._existing(order_id)
        if existing:
            raise EmagError("Order #%s already has AWB %s - use Reprint." % (
                order_id, existing.get("number") or existing.get("emag_id")))
        order = self.read_order(order_id)
        shipping = self._shipping()
        problems = preview(order, shipping)["problems"]
        if problems:
            raise EmagError(" ".join(problems))
        payload = build_payload(order, shipping, weight, parcels, cod)
        res = self.client.call("/awb/save", {"data": [payload]})
        ids = find_awb_ids(res)
        if "emag_id" not in ids and ids.get("reservation_id"):
            ids.update(find_awb_ids(self.client.call("/awb/read", {"reservation_id": ids["reservation_id"]})))
        if "emag_id" not in ids:
            raise EmagError("eMAG created the AWB but did not return its id; check the order in the eMAG "
                            "portal before trying again.")
        awb = {"emag_id": ids["emag_id"], "number": ids.get("awb_number") or "",
               "reservation_id": ids.get("reservation_id"), "created": int(time.time())}
        log("AWB created for order %s: %s" % (order_id, awb))
        self._remember(order_id, awb)
        out = {"ok": True, "awb": awb, "printed": False}
        if do_print:
            out.update(self._print(awb))
        return out

    def reprint(self, order_id):
        existing = self._existing(order_id)
        if not existing:
            raise EmagError("Order #%s has no AWB created from Atelier yet." % order_id)
        out = {"ok": True, "awb": existing, "printed": False}
        out.update(self._print(existing))
        return out

    def _remember(self, order_id, awb):
        def fn(d):
            for o in d.get("orders") or []:
                em = o.get("emag") or {}
                if str(em.get("id")) == str(order_id):
                    em["awb"] = awb
                    o["emag"] = em
                    return True
            return False
        self.store.mutate(fn)
        rec = self.sync.state["orders"].setdefault(str(order_id), {"status": 3, "seen": time.time()})
        ref = {"emag_id": awb["emag_id"]}
        rec.setdefault("awb", [])
        if ref not in rec["awb"]:
            rec["awb"].append(ref)
        self.sync._save_state()

    def _print(self, awb):
        try:
            pdf = self.client.get_raw("/awb/read_pdf", {"emag_id": awb["emag_id"], "awb_format": "A6"})
            if not pdf.startswith(b"%PDF"):
                raise EmagError("eMAG did not return a PDF for AWB %s." % awb["emag_id"])
            self.printer_send(self.render_pdf(pdf))
            return {"printed": True}
        except Exception as e:  # the AWB exists either way; report the print problem
            return {"printed": False, "print_error": str(e)}
