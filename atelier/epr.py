"""Monthly reminder for the AFM packaging declaration (EPR, Fondul pentru mediu).

The figures live in the Atelier app (Packaging page, data.epr); this only reminds. Once the first
reporting month is set (epr.startMonth, "YYYY-MM"), every month from it on needs a declaration
by the 25th of the next month, also when nothing is owed. Until the month is marked filed in
Atelier (epr.filed["YYYY-MM"]), a notification goes out on the 18th, the 23rd and the 25th, and
once more after the 25th if it is still not filed. Months before the last one that are still not
filed are listed in the reminder too. The December declaration also carries the yearly
packaging contribution.

Which reminders were sent is kept in a small state file, so a restart does not repeat them.
"""
import json
import os
import threading
import time

STAGES = ((18, "18"), (23, "23"), (25, "25"), (26, "late"))
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")
AFM_URL = "https://online.afm.ro"      # eTAX, where the declaration is filed


def log(msg):
    print("[epr] " + msg, flush=True)


def month_key(y, m):
    return "%04d-%02d" % (y, m)


def prev_month(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def label(key):
    y, m = key.split("-")
    return "%s %s" % (MONTHS[int(m) - 1], y)


def stage_for(day):
    """The reminder stage of a day of the month, or None before the 18th."""
    out = None
    for d, name in STAGES:
        if day >= d:
            out = name
    return out


def open_months(epr, y, m):
    """Months from startMonth up to the one before (y, m) that are not marked filed, oldest first."""
    start = str((epr or {}).get("startMonth") or "")
    if len(start) != 7:
        return []
    filed = (epr or {}).get("filed") or {}
    last = month_key(*prev_month(y, m))
    out = []
    try:
        cy, cm = int(start[:4]), int(start[5:])
    except ValueError:
        return []
    while month_key(cy, cm) <= last:
        k = month_key(cy, cm)
        if k not in filed:
            out.append(k)
        cy, cm = (cy + 1, 1) if cm == 12 else (cy, cm + 1)
    return out


def due_label(key):
    """The due date of a month's declaration: the 25th of the next month."""
    y, m = int(key[:4]), int(key[5:])
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return "25 %s %d" % (MONTHS[nm - 1], ny)


def message(key, older, stage):
    due = due_label(key)
    if stage == "late":
        text = "The AFM declaration for %s was due on %s and is not marked filed." % (label(key), due)
    else:
        text = "AFM declaration for %s is due by %s." % (label(key), due)
    if key.endswith("-12"):
        text += " This one also carries the yearly packaging contribution."
    if older:
        text += " Also not marked filed: " + ", ".join(label(k) for k in older) + "."
    text += " File it on %s (eTAX, signed with your certificate). Figures: Atelier > Packaging. " \
            "Mark it filed there once sent." % AFM_URL
    return text


class Reminder:
    def __init__(self, store, notifier, state_path, now=time.localtime):
        self.store = store
        self.notifier = notifier
        self.state_path = state_path
        self.now = now
        self._lock = threading.Lock()
        self.state = self._load()

    def _load(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        if not isinstance(st.get("sent"), dict):
            st["sent"] = {}
        return st

    def _save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def check(self):
        """Send the reminder that is due now, if any. Returns its text (or None)."""
        with self._lock:
            data = self.store.read()
            epr = (data or {}).get("epr") if isinstance(data, dict) else None
            t = self.now()
            y, m, day = t.tm_year, t.tm_mon, t.tm_mday
            months = open_months(epr, y, m)
            stage = stage_for(day)
            if not months or not stage:
                return None
            key = months[-1]
            if key != month_key(*prev_month(y, m)):
                stage = "late"          # only older months are open: they are all past their due date
            sent = self.state["sent"].setdefault(key, [])
            if stage in sent:
                return None
            text = message(key, months[:-1], stage)
            self.notifier.send("Atelier: AFM packaging declaration", text, tag="atelier-epr")
            sent.append(stage)
            # keep the file small: only the last 24 months
            for k in sorted(self.state["sent"])[:-24]:
                del self.state["sent"][k]
            self._save()
            log("reminder %s (%s)" % (key, stage))
            return text

    def loop(self, every=3600):
        while True:
            try:
                self.check()
            except Exception as e:      # never let the reminder thread die
                log("check failed: %s" % e)
            time.sleep(every)
