"""Notifications page: every phone notification kept as a message (unread until read), plus to-dos
that stay open until the work is done and then close by themselves.

To-dos are worked out from the Atelier data on every check, so they need no bookkeeping of their
own: when the condition is gone (the bill was approved, the invoices were collected, the payout
was imported), the to-do is resolved.

- bill:<expense id>     an expense Atelier added by itself (expense.review), waiting for approval
- collect:<payout id>   an eMAG payout imported: record the collection of its orders' invoices
- payout-due:<date>     no eMAG payout imported for a while and delivered orders wait for one
- overdue:<order id>    an eMAG order's invoice not collected OVERDUE_DAYS after it was issued;
                        it closes when the payout that pays the order is imported

The file (/data/inbox.json) is separate from the Atelier data, so messages never clash with edits.
"""
import datetime
import json
import os
import threading
import time
import uuid

from emag_sync import log

MAX_MESSAGES = 300
KEEP_DONE_DAYS = 60
PAYOUT_GAP_DAYS = 16          # eMAG pays out about twice a month
OVERDUE_DAYS = 30              # an invoice not collected by then gets a to-do
WAITING = ("Delivered",)      # orders that wait for an eMAG payout
TAG = "atelier-inbox"


def new_id():
    return uuid.uuid4().hex[:12]


def _day(v):
    try:
        return datetime.date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None


def _money(v):
    return "%.2f" % float(v or 0)


# ---------- the to-dos, from the data ----------

def nothing_to_collect(o):
    """An invoice of 0 lei (a voucher paid it all): no money comes for it, no payout pays it."""
    inv = o.get("invoice") or {}
    try:
        return bool(inv.get("number")) and inv.get("ron") not in (None, "") and abs(float(inv["ron"])) < 0.005
    except (TypeError, ValueError):
        return False


def bill_tasks(d):
    out = []
    for e in d.get("expenses") or []:
        if not e.get("review") or not e.get("id"):
            continue
        doc = e.get("emagInvoice") or e.get("docNumber") or e.get("startcoDoc") or ""
        out.append({"id": "bill:%s" % e["id"], "kind": "bill",
                    "title": "Approve the bill: %s" % (e.get("item") or doc or "expense"),
                    "detail": "%s lei, %s%s. It counts on the Taxes page once you approve it." % (
                        _money(e.get("cost")), e.get("date") or "", (", document " + doc) if doc else ""),
                    "data": {"expense": e["id"], "date": e.get("date"), "item": e.get("item"),
                             "cost": e.get("cost"), "doc": doc, "category": e.get("category")}})
    return out


def collect_tasks(d, since):
    """One per eMAG payout imported since the notifications page started: its orders' invoices
    are collected once you record the collection."""
    out = []
    by_payout = {}
    for o in d.get("orders") or []:
        pid = (o.get("paid") or {}).get("payout")
        if pid:
            by_payout.setdefault(pid, []).append(o)
    for p in d.get("payouts") or []:
        if (p.get("imported") or 0) < since or p.get("offset"):
            continue
        orders = by_payout.get(p.get("id"), [])
        todo, no_inv = [], []
        for o in orders:
            inv = o.get("invoice") or {}
            if not inv.get("number"):
                no_inv.append(o)
            elif not inv.get("collected"):
                todo.append(o)
        if not todo:
            continue
        total = sum(float((o.get("invoice") or {}).get("ron") or 0) for o in todo)
        out.append({"id": "collect:%s" % p["id"], "kind": "collect",
                    "title": "Record the collection of eMAG payout %s" % p["id"],
                    "detail": "Paid out %s: %d invoice%s, %s lei.%s" % (
                        p.get("date") or "", len(todo), "" if len(todo) == 1 else "s", _money(total),
                        (" %d order%s in it %s no invoice yet." % (len(no_inv), "" if len(no_inv) == 1 else "s",
                                                                    "has" if len(no_inv) == 1 else "have"))
                        if no_inv else ""),
                    "data": {"payout": p["id"], "date": p.get("date"), "total": p.get("total"),
                             "country": p.get("country"),
                             "invoices": [{"order": o.get("id"), "number": o["invoice"]["number"],
                                           "ron": o["invoice"].get("ron"), "who": o.get("pointOfContact") or ""}
                                          for o in todo],
                             "noInvoice": [o.get("id") for o in no_inv]}})
    return out


def payout_due_tasks(d, today):
    dates = [_day(p.get("date")) for p in d.get("payouts") or [] if not p.get("offset")]
    dates = [x for x in dates if x]
    if not dates:
        return []
    last = max(dates)
    if (today - last).days < PAYOUT_GAP_DAYS:
        return []
    waiting = [o for o in d.get("orders") or []
               if o.get("emag") and o.get("status") in WAITING and not (o.get("paid") or {}).get("date")
               and not nothing_to_collect(o)]
    if not waiting:
        return []
    return [{"id": "payout-due:%s" % last.isoformat(), "kind": "payout-due",
             "title": "Import the latest eMAG payout",
             "detail": "The last payout imported is from %s and %d delivered eMAG order%s %s for one. "
                       "Download the statement from the eMAG portal (Financiar > Plăți) and import it in "
                       "Orders > Import eMAG payout." % (last.isoformat(), len(waiting),
                                                         "" if len(waiting) == 1 else "s",
                                                         "waits" if len(waiting) == 1 else "wait"),
             "data": {"last": last.isoformat(), "waiting": len(waiting)}}]


def overdue_tasks(d, today):
    """One per eMAG order whose invoice is still not collected OVERDUE_DAYS after it was issued.
    Cleared by the data: the payout import that pays the order (order.paid), the collection being
    recorded (invoice.collected), a storno, or the order being cancelled."""
    out = []
    for o in d.get("orders") or []:
        inv = o.get("invoice") or {}
        if not o.get("emag") or not inv.get("number") or inv.get("collected") or inv.get("storno"):
            continue
        if (o.get("paid") or {}).get("date") or o.get("status") == "Cancelled" or nothing_to_collect(o):
            continue
        issued = _day(inv.get("date") or o.get("orderDate"))
        if not issued:
            continue
        days = (today - issued).days
        if days <= OVERDUE_DAYS:
            continue
        who = o.get("pointOfContact") or ""
        returned = o.get("status") == "Returned"
        out.append({"id": "overdue:%s" % o.get("id"), "kind": "overdue",
                    "title": "Invoice %s not collected after %d days" % (inv["number"], days),
                    "detail": "Issued %s%s, %s lei, eMAG order %s. %s" % (
                        issued.isoformat(), " to " + who if who else "", _money(inv.get("ron")),
                        (o.get("emag") or {}).get("id") or "",
                        "The order was returned: cancel the invoice with a storno." if returned else
                        "No eMAG payout paid it yet. Check the order in the eMAG portal, then import "
                        "the payout that pays it (Orders > Import eMAG payout): this to-do closes by itself."),
                    "data": {"order": o.get("id"), "number": inv["number"], "date": issued.isoformat(),
                             "ron": inv.get("ron"), "who": who, "days": days, "returned": returned}})
    return out


def open_tasks(d, since, today):
    return bill_tasks(d) + collect_tasks(d, since) + payout_due_tasks(d, today) + overdue_tasks(d, today)


# ---------- actions that resolve to-dos (they change the Atelier data) ----------

def approve(d, expense_id, ok=True, now=None):
    now = int(now if now is not None else time.time())
    for e in d.get("expenses") or []:
        if e.get("id") == expense_id:
            if not e.get("review"):
                return False
            e.pop("review", None)
            if ok:
                e["approved"] = now
            else:
                e["rejected"] = now
                e["nonDeductible"] = True
            return True
    raise KeyError("That expense is no longer in Atelier.")


def collect(d, payout_id, now=None):
    """Mark the invoices of a payout's orders collected on the payout date. Returns how many."""
    now = int(now if now is not None else time.time())
    p = next((x for x in d.get("payouts") or [] if x.get("id") == payout_id), None)
    if p is None:
        raise KeyError("Payout %s is not in Atelier." % payout_id)
    n = 0
    for o in d.get("orders") or []:
        inv = o.get("invoice") or {}
        if (o.get("paid") or {}).get("payout") == payout_id and inv.get("number") and not inv.get("collected"):
            inv["collected"] = {"date": p.get("date"), "payout": payout_id, "at": now}
            n += 1
    return n


def ensure_ids(d):
    """Expenses waiting for approval need an id the to-do can point at."""
    changed = False
    for e in d.get("expenses") or []:
        if e.get("review") and not e.get("id"):
            e["id"] = new_id()
            changed = True
    return changed


# ---------- the page's store ----------

class Inbox:
    def __init__(self, path, store, notifier=None, clock=time.time, today=None):
        self.path = path
        self.store = store
        self.notifier = notifier            # the phone, for new to-dos (not recorded as messages)
        self.clock = clock
        self.today = today or (lambda: datetime.date.fromtimestamp(self.clock()))
        self._lock = threading.RLock()
        self.state = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st, dict):
                st.setdefault("messages", [])
                st.setdefault("tasks", [])
                st.setdefault("since", int(self.clock()))
                return st
        except Exception:
            pass
        return {"since": int(self.clock()), "messages": [], "tasks": []}

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.path)

    # messages
    def add_message(self, title, message, tag=None):
        with self._lock:
            msgs = self.state["messages"]
            if tag:   # a newer message with the same tag replaces the older one (as on the phone)
                msgs[:] = [m for m in msgs if m.get("tag") != tag]
            msgs.append({"id": new_id(), "at": int(self.clock()), "title": str(title), "message": str(message),
                         "tag": tag, "read": False})
            del msgs[:-MAX_MESSAGES]
            self._save()

    def read(self, ids=None, all_=False):
        with self._lock:
            n = 0
            for m in self.state["messages"]:
                if not m.get("read") and (all_ or m.get("id") in (ids or [])):
                    m["read"] = True
                    n += 1
            if n:
                self._save()
            return {"ok": True, "read": n}

    def delete(self, ids):
        with self._lock:
            before = len(self.state["messages"])
            self.state["messages"] = [m for m in self.state["messages"] if m.get("id") not in (ids or [])]
            self._save()
            return {"ok": True, "deleted": before - len(self.state["messages"])}

    # to-dos
    def reconcile(self):
        """Open the new to-dos, refresh the open ones, resolve those whose work is done."""
        self.store.mutate(ensure_ids)
        d = self.store.read() or {}
        now = int(self.clock())
        with self._lock:
            want = {t["id"]: t for t in open_tasks(d, self.state["since"], self.today())}
            have = {t["id"]: t for t in self.state["tasks"]}
            new = []
            for tid, t in want.items():
                cur = have.get(tid)
                if cur is None:
                    cur = dict(t, created=now, resolved=None)
                    self.state["tasks"].append(cur)
                    new.append(cur)
                elif cur.get("resolved") and cur.get("how") != "dismissed":
                    cur.update(t, resolved=None, how=None)   # it came back (e.g. a new invoice in the payout)
                elif not cur.get("resolved"):
                    cur.update(t)
            for tid, cur in have.items():
                if tid not in want and not cur.get("resolved"):
                    cur["resolved"] = now
                    cur["how"] = cur.get("pending") or "done"
                cur.pop("pending", None)
            limit = now - KEEP_DONE_DAYS * 86400
            self.state["tasks"] = [t for t in self.state["tasks"] if not t.get("resolved") or t["resolved"] >= limit]
            self._save()
        if new:
            self._push(new)
        return new

    def _push(self, new):
        if not self.notifier:
            return
        kinds = {}
        for t in new:
            kinds[t["kind"]] = kinds.get(t["kind"], 0) + 1
        if len(new) == 1:
            title, msg = "Atelier: to do", new[0]["title"] + ". " + new[0]["detail"]
        else:
            parts = []
            for k, label in (("bill", "bill%s to approve"), ("collect", "collection%s to record"),
                             ("payout-due", "payout%s to import"), ("overdue", "invoice%s not collected")):
                if kinds.get(k):
                    parts.append("%d %s" % (kinds[k], label % ("" if kinds[k] == 1 else "s")))
            title, msg = "Atelier: %d to do" % len(new), ", ".join(parts) + ". See Notifications in Atelier."
        try:
            self.notifier.send(title, msg, TAG)
        except Exception as e:
            log("inbox notification failed: %s" % e)

    def dismiss(self, task_id):
        with self._lock:
            for t in self.state["tasks"]:
                if t["id"] == task_id and not t.get("resolved"):
                    if t["kind"] not in ("payout-due", "overdue"):
                        raise ValueError("This one closes by itself once it is done.")
                    t["resolved"] = int(self.clock())
                    t["how"] = "dismissed"
                    self._save()
                    return {"ok": True}
        return {"ok": True}

    def _mark(self, task_id, how):
        with self._lock:
            for t in self.state["tasks"]:
                if t["id"] == task_id:
                    t["pending"] = how

    def approve(self, expense_id, ok=True):
        box = {}

        def fn(d):
            box["changed"] = approve(d, expense_id, ok, self.clock())
            return box["changed"]
        self.store.mutate(fn)
        self._mark("bill:%s" % expense_id, "approved" if ok else "rejected")
        self.reconcile()
        return {"ok": True, "changed": bool(box.get("changed"))}

    def collect(self, payout_id):
        box = {}

        def fn(d):
            box["n"] = collect(d, payout_id, self.clock())
            return box["n"] > 0
        self.store.mutate(fn)
        self._mark("collect:%s" % payout_id, "collected")
        self.reconcile()
        return {"ok": True, "collected": box.get("n", 0)}

    def listing(self, done=30):
        self.reconcile()
        with self._lock:
            tasks = self.state["tasks"]
            open_ = sorted([t for t in tasks if not t.get("resolved")], key=lambda t: -t.get("created", 0))
            closed = sorted([t for t in tasks if t.get("resolved")], key=lambda t: -t["resolved"])[:done]
            msgs = sorted(self.state["messages"], key=lambda m: -m.get("at", 0))
            return {"ok": True, "tasks": open_, "done": closed, "messages": msgs,
                    "unread": sum(1 for m in msgs if not m.get("read")), "open": len(open_)}

    def counts(self):
        with self._lock:
            return {"ok": True, "open": sum(1 for t in self.state["tasks"] if not t.get("resolved")),
                    "unread": sum(1 for m in self.state["messages"] if not m.get("read"))}

    def loop(self, every=120):
        while True:
            try:
                self.reconcile()
            except Exception as e:     # keep the thread alive
                log("inbox check failed: %r" % e)
            time.sleep(every)


class Recorder:
    """Wraps the notifier: every notification is also kept on the Notifications page."""

    def __init__(self, notifier, inbox):
        self.notifier = notifier
        self.inbox = inbox

    def send(self, title, message, tag=None):
        try:
            self.inbox.add_message(title, message, tag)
        except Exception as e:
            log("inbox message not kept: %s" % e)
        return self.notifier.send(title, message, tag)

    def __getattr__(self, name):          # held, loop, flush... of the wrapped notifier
        return getattr(self.notifier, name)
