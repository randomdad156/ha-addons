"""Notifications page: every phone notification kept as a message, plus to-dos that stay open until
the work is done and then close by themselves. Only important messages (a new return, a problem
that needs you) arrive unread and count; shipping updates and the like arrive already read.

To-dos are worked out from the Atelier data on every check, so they need no bookkeeping of their
own: when the condition is gone (the bill was approved, the invoices were collected, the payout
was imported), the to-do is resolved.

- bill:<expense id>     an expense Atelier added by itself (expense.review), waiting for approval
- collect:<payout id>   an eMAG payout imported: record the collection of its orders' invoices
- payout-due:<date>     no eMAG payout imported for a while and delivered orders wait for one
- overdue:<order id>    an eMAG order's invoice not collected OVERDUE_DAYS after it was issued;
                        it closes when the payout that pays the order is imported
- vat:<year>:<which>    turnover near / over the VAT exemption limit, or EU distance sales near /
                        over 10,000 EUR (invoices issued in the year, at their RON value)
- remind:<id>:<date>    a reminder (d.reminders) from `lead` days before its date until marked done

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
WAITING = ("Delivered",)
VAT_LIMIT = 395000.0           # art. 310 Codul fiscal: special exemption regime (OG 22/2025, from 1 Sep 2025)
DISTANCE_LIMIT = 46337.0       # art. 275 (2): 10,000 EUR in lei, EU distance sales to consumers, all EU together
VAT_WARN = 0.8                 # warn from 80 %
DEFAULT_REMINDERS = [          # seeded once, when the data has no reminders yet
    {"id": "d212", "title": "Declarația unică (D212): file it and pay last year's tax, CAS and CASS",
     "month": 5, "day": 25, "repeat": "year", "lead": 30,
     "notes": "On ANAF's SPV. The Taxes page has last year's figures and the registers."},
    {"id": "bnr-eur", "title": "Enter BNR's average EUR rate for last year on the Taxes page",
     "month": 1, "day": 10, "repeat": "year", "lead": 0,
     "notes": "Needed for the expense types capped in EUR (sport, pensions, health ...). "
              "BNR publishes it in the first days of January."},
]      # orders that wait for an eMAG payout
TAG = "atelier-inbox"
# Messages that raise the count on Notifications (the rest - shipping updates, new orders, stock,
# labels made... - are kept on the page but arrive read). Matched on the title, as sent to the phone.
IMPORTANT = ("return request", "order returned",                     # a new return on eMAG
             "Low stock", "Out of stock",                         # stock running out on eMAG
             "Labels waiting for the printer",                    # the printer does not answer
             "sync problem", "ANAF connection", "Label not made", "Check this order's label",
             "Invoice not issued", "not acknowledged", "not found")   # something that needs you


def important(title):
    t = str(title or "").lower()
    return any(k.lower() in t for k in IMPORTANT)


def unread(msgs):
    """Unread messages that count: the important ones only."""
    return sum(1 for m in msgs if not m.get("read") and important(m.get("title")))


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


def invoiced(d, year):
    """(all invoices, EU distance sales) issued in the year, in lei: invoices and stornos by their date."""
    total = abroad = 0.0
    y = str(year)
    for o in d.get("orders") or []:
        inv = o.get("invoice") or {}
        if not inv.get("number"):
            continue
        away = ((o.get("emag") or {}).get("country") or "ro").lower() != "ro"
        for doc, when in ((inv, inv.get("date") or o.get("orderDate")), (inv.get("storno") or {}, None)):
            if doc is not inv:
                when = doc.get("date")
            if not doc.get("number") or not str(when or "").startswith(y):
                continue
            try:
                ron = float(doc.get("ron") or 0)
            except (TypeError, ValueError):
                continue
            total += ron
            if away:
                abroad += ron
    return round(total, 2), round(abroad, 2)


def _lei(v):
    return "{:,.0f}".format(float(v or 0))


def vat_tasks(d, today):
    y = today.year
    total, abroad = invoiced(d, y)
    last_abroad = invoiced(d, y - 1)[1]
    out = []

    def task(which, title, detail):
        out.append({"id": "vat:%d:%s" % (y, which), "kind": "vat", "title": title, "detail": detail,
                    "data": {"year": y, "which": which, "total": total, "abroad": abroad,
                             "lastAbroad": last_abroad, "near": which.endswith("near")}})
    if total >= VAT_LIMIT:
        task("limit", "VAT exemption limit passed: %s lei invoiced in %d" % (_lei(total), y),
             "The limit is %s lei a year (art. 310 Codul fiscal). From the invoice that crossed it you are "
             "no longer exempt: ask ANAF for VAT registration right away and check the steps with an "
             "accountant before the next invoice." % _lei(VAT_LIMIT))
    elif total >= VAT_WARN * VAT_LIMIT:
        task("near", "Turnover at %d%% of the VAT exemption limit" % int(100 * total / VAT_LIMIT),
             "%s lei invoiced in %d of the %s lei a year allowed without VAT (art. 310 Codul fiscal). "
             "Plan the VAT registration with an accountant before you reach it." % (_lei(total), y, _lei(VAT_LIMIT)))
    if abroad >= DISTANCE_LIMIT or last_abroad >= DISTANCE_LIMIT:
        task("eu", "EU distance sales over 10,000 EUR",
             "Sales to consumers in other EU countries (eMAG BG, HU): %s lei in %d, %s lei in %d; the limit "
             "is %s lei (10,000 EUR, all EU countries together, this year or last). Above it the VAT of the "
             "buyer's country applies to those sales (OSS registration with ANAF): check with an accountant "
             "before the next BG or HU sale." % (_lei(abroad), y, _lei(last_abroad), y - 1, _lei(DISTANCE_LIMIT)))
    elif abroad >= VAT_WARN * DISTANCE_LIMIT:
        task("eu-near", "EU distance sales at %d%% of 10,000 EUR" % int(100 * abroad / DISTANCE_LIMIT),
             "Sales to consumers in other EU countries (eMAG BG, HU): %s lei in %d of %s lei (10,000 EUR). "
             "Above it the buyer's country VAT applies to those sales." % (_lei(abroad), y, _lei(DISTANCE_LIMIT)))
    return out


def _shift(day, repeat):
    """The next date of a repeating reminder (a 31st or 29 Feb falls back to the month's last day)."""
    import calendar
    y, m = day.year, day.month
    if repeat == "month":
        m += 1
        if m > 12:
            y, m = y + 1, 1
    else:
        y += 1
    return datetime.date(y, m, min(day.day, calendar.monthrange(y, m)[1]))


def ensure_reminders(d, today):
    """Seed the built-in reminders once (a data file that has none yet)."""
    if "reminders" in d:
        return False
    out = []
    for r in DEFAULT_REMINDERS:
        due = datetime.date(today.year, r["month"], r["day"])
        if due < today:
            due = _shift(due, "year")
        out.append({"id": r["id"], "title": r["title"], "date": due.isoformat(), "repeat": r["repeat"],
                    "lead": r["lead"], "notes": r["notes"], "builtin": True})
    d["reminders"] = out
    return True


def reminder_tasks(d, today):
    out = []
    for r in d.get("reminders") or []:
        due = _day(r.get("date"))
        if not due or r.get("done") or not r.get("id"):
            continue
        try:
            lead = max(0, int(r.get("lead") or 0))
        except (TypeError, ValueError):
            lead = 0
        if today < due - datetime.timedelta(days=lead):
            continue
        left = (due - today).days
        when = "today" if left == 0 else ("in %d day%s" % (left, "" if left == 1 else "s") if left > 0
                                          else "%d day%s ago" % (-left, "" if left == -1 else "s"))
        out.append({"id": "remind:%s:%s" % (r["id"], due.isoformat()), "kind": "remind",
                    "title": r.get("title") or "Reminder",
                    "detail": "Due %s (%s).%s" % (due.isoformat(), when, (" " + r["notes"]) if r.get("notes") else ""),
                    "data": {"reminder": r["id"], "date": due.isoformat(), "repeat": r.get("repeat") or ""}})
    return out


def remind_done(d, rid, today):
    """Mark a reminder done: a repeating one moves to its next date, a one-off one is closed."""
    r = next((x for x in d.get("reminders") or [] if x.get("id") == rid), None)
    if r is None:
        raise KeyError("That reminder is no longer in Atelier.")
    due = _day(r.get("date")) or today
    if r.get("repeat") in ("year", "month"):
        nxt = _shift(due, r["repeat"])
        while nxt <= today:
            nxt = _shift(nxt, r["repeat"])          # long overdue: skip to the next one from today
        r["date"] = nxt.isoformat()
        return r["date"]
    r["done"] = today.isoformat()
    return None


def open_tasks(d, since, today):
    return (bill_tasks(d) + collect_tasks(d, since) + payout_due_tasks(d, today) + overdue_tasks(d, today) +
            vat_tasks(d, today) + reminder_tasks(d, today))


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
                for m in st["messages"]:      # kept from before: only important ones stay unread
                    if not m.get("read") and not important(m.get("title")):
                        m["read"] = True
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
                         "tag": tag, "read": not important(title)})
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
        self.store.mutate(lambda d: ensure_ids(d) | ensure_reminders(d, self.today()))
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
                             ("payout-due", "payout%s to import"), ("overdue", "invoice%s not collected"),
                             ("vat", "VAT limit warning%s"), ("remind", "reminder%s")):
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
                    if t["kind"] not in ("payout-due", "overdue") and not (t["kind"] == "vat" and (t.get("data") or {}).get("near")):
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

    def remind_done(self, rid):
        box = {}

        def fn(d):
            due = next((x.get("date") for x in d.get("reminders") or [] if x.get("id") == rid), None)
            box["task"] = "remind:%s:%s" % (rid, due)
            box["next"] = remind_done(d, rid, self.today())
            return True
        self.store.mutate(fn)
        self._mark(box["task"], "done")
        self.reconcile()
        return {"ok": True, "next": box.get("next")}

    def listing(self, done=30):
        self.reconcile()
        with self._lock:
            tasks = self.state["tasks"]
            open_ = sorted([t for t in tasks if not t.get("resolved")], key=lambda t: -t.get("created", 0))
            closed = sorted([t for t in tasks if t.get("resolved")], key=lambda t: -t["resolved"])[:done]
            msgs = sorted(self.state["messages"], key=lambda m: -m.get("at", 0))
            return {"ok": True, "tasks": open_, "done": closed, "messages": msgs,
                    "unread": unread(msgs), "open": len(open_)}

    def counts(self):
        with self._lock:
            return {"ok": True, "open": sum(1 for t in self.state["tasks"] if not t.get("resolved")),
                    "unread": unread(self.state["messages"])}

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
