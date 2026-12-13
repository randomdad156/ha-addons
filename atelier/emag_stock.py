"""Product stock, kept by eMAG and shown in Atelier.

eMAG is the stock: its listings in RO, BG and HU share one stock, every eMAG order lowers it there,
so Atelier never counts anything itself (no second number to drift). Atelier:

- reads the stock of the eMAG RO listings linked to each product (the product's eMAG part
  number) after every sync and keeps it on the product (product.emagStock);
- sends a stock you type in Atelier to eMAG, then reads it back;
- puts the pieces back on eMAG when an eMAG order is cancelled before it was shipped
  (eMAG does not do that by itself); an order cancelled after shipping is left alone, the
  parcel is still on its way back;
- warns once (notification) when a product drops to the low-stock limit
  (Settings > Low stock for products, default 3), and again, separately, when it is out of stock.

Orders from other channels (Local, OLX, ...) do not touch the eMAG stock.
While vacation mode is on nothing is sent (the listings are held at 0).
"""
import json
import os
import threading
import time

from emag_sync import (EmagError, line_keys, log, match_product, norm_key, offer_stock, pn_keys,
                       stock_total)

DEFAULT_LOW = 3
MAX_PAGES = 20


def low_limit(data):
    try:
        v = ((data or {}).get("settings") or {}).get("productLowStock")
        return DEFAULT_LOW if v in (None, "") else max(0, int(v))
    except (TypeError, ValueError):
        return DEFAULT_LOW


def offer_keys(of):
    return [k for k in (norm_key(of.get(x)) for x in ("part_number", "id", "part_number_key")) if k]


def product_offers(product, offers, products):
    """The eMAG listings that belong to this Atelier product (by its codes, never by name)."""
    out = []
    for of in offers:
        line = {"product_id": of.get("id"), "part_number": of.get("part_number"),
                "part_number_key": of.get("part_number_key")}
        if match_product(products, line) is product:
            out.append(of)
    return out


class Stock:
    def __init__(self, sync, store, notifier, state_path, clock=time.time):
        self.sync = sync            # the RO sync: its listings carry the shared stock
        self.store = store
        self.notifier = notifier
        self.state_path = state_path
        self.clock = clock
        self._lock = threading.Lock()
        self.state = self._load()

    # ---------- state ----------
    def _load(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        st.setdefault("low", [])          # products already warned about (low stock)
        st.setdefault("out", [])          # products already warned about (out of stock)
        st.setdefault("restocked", [])    # cancelled orders already put back
        return st

    def _save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def _notify(self, title, msg, tag):
        try:
            self.notifier.send(title, msg, tag)
        except Exception as e:      # never let a notification stop the stock
            log("stock notification failed: %r" % e)

    def _vacation(self):
        return bool(self.sync.state.get("vacation"))

    def _offers(self):
        return self.sync.client.read_all("/product_offer/read", per_page=100, max_pages=MAX_PAGES)

    # ---------- read ----------
    def refresh(self, offers=None):
        """Read the eMAG stock and keep it on the linked products. Returns {product name: stock}."""
        with self._lock:
            offers = self._offers() if offers is None else offers
            now = int(self.clock())
            seen = {}

            def fn(d):
                products = d.get("products") or []
                changed = False
                for p in products:
                    if not pn_keys(p) and not p.get("code"):
                        continue
                    mine = product_offers(p, offers, products)
                    if not mine:
                        if p.get("emagStock"):
                            p.pop("emagStock", None)
                            changed = True
                        continue
                    value = sum(stock_total(offer_stock(of)) for of in mine)
                    rec = {"value": value, "offers": [{"id": of.get("id"), "name": of.get("name") or "",
                                                       "value": stock_total(offer_stock(of))} for of in mine]}
                    old = p.get("emagStock") or {}
                    if {k: old.get(k) for k in rec} != rec:
                        rec["at"] = now
                        p["emagStock"] = rec
                        changed = True
                    seen[p.get("name") or p.get("code")] = value
                return changed

            self.store.mutate(fn)
            self._warn_low(seen)
            return seen

    def _warn_low(self, seen):
        """Low stock: one notification when a product drops to the limit. Out of stock: its own
        notification when it reaches 0, even if it was already low. Each warns again only after the
        stock went back up (above the limit / above 0)."""
        limit = low_limit(self.store.read())
        low, out = self.state["low"], self.state.setdefault("out", [])
        changed, new_low, new_out = False, [], []
        for name, value in seen.items():
            if value <= 0 and name not in out:
                out.append(name)
                new_out.append(name)
                changed = True
            elif value > 0 and name in out:
                out.remove(name)
                changed = True
            if value <= limit and name not in low:
                low.append(name)
                if value > 0:
                    new_low.append((name, value))
                changed = True
            elif value > limit and name in low:
                low.remove(name)
                changed = True
        if len(new_out) == 1:
            self._notify("Out of stock: %s" % new_out[0], "%s has 0 pieces on eMAG: nobody can order it until "
                         "you add stock." % new_out[0], "stock-out-" + new_out[0])
        elif new_out:   # several at once (e.g. the first read): one notification
            self._notify("Out of stock: %d products" % len(new_out), "0 pieces on eMAG: %s. Nobody can order "
                         "them until you add stock." % ", ".join(new_out), "stock-out")
        if len(new_low) == 1:
            name, value = new_low[0]
            self._notify("Low stock: %s" % name, "%s left on eMAG (low-stock limit %s)." % (value, limit),
                         "stock-low-" + name)
        elif new_low:
            self._notify("Low stock: %d products" % len(new_low), "On eMAG: %s (low-stock limit %s)." % (
                ", ".join("%s %s" % nv for nv in new_low), limit), "stock-low")
        if changed:
            self._save()

    # ---------- write ----------
    def _save_offer(self, of, value):
        stock = offer_stock(of) or [{"warehouse_id": 1, "value": 0}]
        if len(stock) > 1:
            raise EmagError("This listing has stock in several eMAG warehouses; change it in the eMAG portal.")
        self.sync.client.call("/offer/save", {"data": [
            {"id": int(of["id"]), "stock": [{"warehouse_id": stock[0]["warehouse_id"], "value": int(value)}]}]})

    def set(self, product_name, value):
        """Send a stock typed in Atelier to the product's eMAG listing, then read it back."""
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise EmagError("The stock must be a whole number.")
        if value < 0:
            raise EmagError("The stock cannot be negative.")
        if self._vacation():
            raise EmagError("Vacation mode is on: your listings are held at 0. End it first.")
        data = self.store.read() or {}
        products = data.get("products") or []
        p = next((x for x in products if x.get("name") == product_name), None)
        if p is None:
            raise EmagError("No product named %s." % product_name)
        offers = self._offers()
        mine = product_offers(p, offers, products)
        if not mine:
            raise EmagError("%s is not linked to an eMAG listing (set its eMAG part number)." % product_name)
        if len(mine) > 1:
            raise EmagError("%s is linked to %d eMAG listings; change their stock in the eMAG portal." % (
                product_name, len(mine)))
        old = stock_total(offer_stock(mine[0]))
        self._save_offer(mine[0], value)
        log("stock: %s %s -> %s on eMAG" % (product_name, old, value))
        after = self.refresh()
        return {"ok": True, "product": product_name, "old": old, "value": after.get(product_name, value)}

    # ---------- cancelled orders ----------
    def restock(self, order, oid, country):
        """An eMAG order cancelled before it was shipped: put its pieces back on eMAG (once)."""
        key = "%s:%s" % (country, oid)
        if key in self.state["restocked"] or self._vacation():
            return []
        lines = [l for l in order.get("products") or [] if isinstance(l, dict)]
        if not lines:
            return []
        with self._lock:
            offers = self._offers()
        products = (self.store.read() or {}).get("products") or []
        put_back = []
        for line in lines:
            try:
                qty = int(line.get("quantity") or 0)
            except (TypeError, ValueError):
                qty = 0
            if qty <= 0:
                continue
            p = match_product(products, line)
            mine = product_offers(p, offers, products) if p else []
            keys = set(line_keys(line))
            of = next((x for x in mine if keys & set(offer_keys(x))), None) or (mine[0] if len(mine) == 1 else None)
            if of is None:
                log("stock: cancelled %s order %s - %s is not linked to one eMAG listing, not put back" % (
                    country, oid, line.get("name") or line.get("part_number")))
                continue
            now_value = stock_total(offer_stock(of))
            self._save_offer(of, now_value + qty)
            of["stock"] = [dict(s, value=now_value + qty) for s in (offer_stock(of) or [{"warehouse_id": 1}])][:1]
            put_back.append("%sx %s (%s -> %s)" % (qty, p.get("name"), now_value, now_value + qty))
        self.state["restocked"].append(key)
        del self.state["restocked"][:-300]
        self._save()
        if put_back:
            log("stock: cancelled %s order %s put back: %s" % (country, oid, "; ".join(put_back)))
            self._notify("Stock put back", "Order #%s was cancelled before shipping: %s on eMAG." % (
                oid, "; ".join(put_back)), "stock-cancel-" + str(oid))
            self.refresh()
        return put_back
