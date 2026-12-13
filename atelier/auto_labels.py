"""Automatic shipping labels: a new eMAG order gets its AWB made and printed without a click.

Off unless Settings > Shipping labels > "Make labels automatically for new orders" is on. Making
a label books a real courier, so an order gets one only when everything is certain; otherwise
Atelier leaves it to you and says why (notification), and the 📦 button works as before:

- only orders that arrive while the option is on (never older ones);
- only inside working hours (and, with "Only while my computer is on", with the computer on):
  outside them the order waits and gets its label when they start;
- the order must still be New / In progress on eMAG, without a label (also none made in the eMAG
  portal), with nothing missing for the courier (the same checks as the label dialog);
- the weight comes from the products: every product needs its weights, else it is left to you;
- cash on delivery only with "Also for cash on delivery" on (amount = products + shipping -
  vouchers, as the label dialog suggests);
- if eMAG does not allow locker drop-off for the order, the label is made at once with courier
  pickup from your pickup address instead (and the notification says so);
- one attempt per order. If Atelier stopped in the middle of one, it does not try again (the
  courier may be booked) and asks you to check the order instead. Only "eMAG not reachable"
  answers are retried, up to 3 times.

Waiting orders are kept in /data/auto-labels.json.
"""
import json
import os
import threading
import time

from emag_awb import estimate_cod, no_locker_dropoff, parcel_weight, preview
from emag_sync import LABEL, EmagError, awb_refs, log

RETRIES = 3
KEEP_DAYS = 5          # an order still waiting after this is left to you


def settings(data):
    s = ((data or {}).get("settings") or {}).get("shipping") or {}
    return bool(s.get("autoLabel")), bool(s.get("autoLabelCod"))


def transient(err):
    m = str(err)
    return ("Could not reach eMAG" in m or "rate limit" in m or "HTTP 5" in m
            or "non-JSON answer" in m)


class AutoLabels:
    def __init__(self, path, labels, store, gate, notifier, clock=time.time):
        self.path = path
        self.labels = labels
        self.store = store
        self.gate = gate
        self.notifier = notifier
        self.clock = clock
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self.pending = self._load()

    # ---------- storage ----------
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.pending, f)
        os.replace(tmp, self.path)

    def _notify(self, title, msg, oid):
        try:
            self.notifier.send(title, msg, "auto-label-%s" % oid)
        except Exception as e:      # never let a notification problem stop labels
            log("auto label notification failed: %r" % e)

    # ---------- intake ----------
    def new_order(self, order_id, country="ro"):
        """Called by the eMAG sync for each new order it imports."""
        on, _ = settings(self.store.read())
        if not on:
            return False
        key = "%s:%s" % (country, order_id)
        with self._lock:
            if key in self.pending:
                return False
            self.pending[key] = {"order_id": str(order_id), "country": country, "at": self.clock(), "tries": 0}
            self._save()
        log("auto label: %s order %s waits for its label" % (LABEL.get(country, country), order_id))
        self._wake.set()
        return True

    def summary(self):
        with self._lock:
            return sorted(self.pending.values(), key=lambda p: p["at"])

    # ---------- work ----------
    def run_once(self):
        """Make the labels that can be made now. Returns the number of AWBs created."""
        data = self.store.read() or {}
        on, with_cod = settings(data)
        with self._lock:
            if not self.pending:
                return 0
            if not on:                                   # switched off: forget what was waiting
                self.pending = {}
                self._save()
                return 0
        if self.gate is not None and not self.gate.open():
            return 0
        made = 0
        for item in self.summary():
            made += self._one(item, with_cod)
        return made

    def _drop(self, item):
        with self._lock:
            self.pending.pop("%s:%s" % (item["country"], item["order_id"]), None)
            self._save()

    def _leave(self, item, why):
        """Not made automatically: tell why, the 📦 button still works."""
        oid, country = item["order_id"], item["country"]
        log("auto label: %s order %s left to you: %s" % (LABEL.get(country, country), oid, why))
        self._notify("Label not made automatically", "%s order #%s: %s Make it from Orders (📦)." % (
            LABEL.get(country, "eMAG"), oid, why), oid)
        self._drop(item)

    def _one(self, item, with_cod):
        oid, country = item["order_id"], item["country"]
        if item.get("started"):
            # Atelier stopped while making this label: the courier may be booked already
            log("auto label: %s order %s was interrupted, not trying again" % (LABEL.get(country, country), oid))
            self._notify("Check this order's label", "%s order #%s: Atelier was interrupted while making its "
                         "label. Check the order on eMAG before making one from Orders (📦)." % (
                             LABEL.get(country, "eMAG"), oid), oid)
            self._drop(item)
            return 0
        if self.clock() - item["at"] > KEEP_DAYS * 86400:
            self._leave(item, "it waited more than %d days for working hours." % KEEP_DAYS)
            return 0
        try:
            plan = self.check(oid, country, with_cod)
        except EmagError as e:
            return self._failed(item, e)
        if isinstance(plan, str):
            if plan:
                self._leave(item, plan)
            else:
                self._drop(item)                           # already has a label: nothing to say
            return 0
        with self._lock:                                   # mark before booking the courier
            item["started"] = True
            self.pending["%s:%s" % (country, oid)] = item
            self._save()
        pickup = False
        try:
            try:
                res = self.labels.create(int(oid), plan["weight"], 1, plan["cod"], True, country, False)
            except EmagError as e:
                if not no_locker_dropoff(e):
                    raise
                # eMAG refused the AWB (nothing booked): this order cannot be dropped off at a locker,
                # so have the courier pick it up from the pickup address
                log("auto label: %s order %s cannot be dropped off at a locker, asking for courier pickup" % (
                    LABEL.get(country, country), oid))
                res = self.labels.create(int(oid), plan["weight"], 1, plan["cod"], True, country, False,
                                         dropoff=False)
                pickup = True
        except EmagError as e:
            with self._lock:
                item.pop("started", None)
                self._save()
            return self._failed(item, e)
        self._drop(item)
        awb = (res.get("awb") or {}).get("number") or (res.get("awb") or {}).get("emag_id")
        printed = ("printed" if res.get("printed") else
                   "waiting to print (%s)" % res.get("reason") if res.get("queued") else
                   "not printed: %s - use Reprint" % (res.get("print_error") or "unknown problem"))
        if (res.get("invoice") or {}).get("text"):
            printed += "; " + res["invoice"]["text"]
        if pickup:
            printed += ". eMAG does not allow locker drop-off for this order, so the courier picks it up " \
                       "from your pickup address"

        log("auto label: %s order %s -> AWB %s, %s" % (LABEL.get(country, country), oid, awb, printed))
        self._notify("Label made for #%s" % oid, "%s order #%s: AWB %s, %s kg%s, %s." % (
            LABEL.get(country, "eMAG"), oid, awb, plan["weight"],
            ", cash on delivery %.2f" % plan["cod"] if plan["cod"] else "", printed), oid)
        return 1

    def _failed(self, item, err):
        if transient(err) and item.get("tries", 0) + 1 < RETRIES:
            with self._lock:
                item["tries"] = item.get("tries", 0) + 1
                self.pending["%s:%s" % (item["country"], item["order_id"])] = item
                self._save()
            log("auto label: %s order %s will be tried again: %s" % (
                LABEL.get(item["country"], item["country"]), item["order_id"], err))
            return 0
        self._leave(item, "making it failed: %s." % err)
        return 0

    def check(self, oid, country, with_cod):
        """{"weight", "cod"} when the label can be made without you; otherwise the reason as text
        ("" when the order already has a label, so there is nothing to tell)."""
        labels = self.labels
        if labels._existing(oid, country):
            return ""
        order = labels.read_order(oid, country)
        status = int(order.get("status") or 0)
        if status not in (1, 2):
            return "" if status == 3 else "it is no longer New / In progress on eMAG."
        if awb_refs(order):
            return ""                                      # label made in the eMAG portal
        shipping = labels._shipping(country)
        p = preview(order, shipping, country)
        if p["problems"]:
            return " ".join(p["problems"])
        data = self.store.read() or {}
        mine = labels._find(data, oid, country)
        if not mine:
            return "the order is not in Atelier."
        w = parcel_weight(data, mine)
        if not w:
            return "its products are not linked to Atelier products, so the weight is unknown."
        if w.get("missing"):
            return "weights are missing (%s)." % ", ".join(w["missing"])
        cod = 0.0
        if order.get("payment_mode_id") == 1:
            if not with_cod:
                return "it is cash on delivery - check the amount."
            cod = estimate_cod(order)[0]
            if cod <= 0:
                return "it is cash on delivery but the amount could not be worked out."
        return {"weight": w["kg"], "cod": cod}

    def wake(self):
        self._wake.set()

    def loop(self, every=60):
        while True:
            self._wake.wait(every)
            self._wake.clear()
            try:
                self.run_once()
            except Exception as e:      # keep the thread alive
                log("auto label error: %r" % e)
