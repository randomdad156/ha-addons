"""Labels that could not print yet (the computer with the print relay is off, or it is outside
working hours) wait here, saved in /data, and print in order once they can.

    submit(data, what, force) -> {"printed": True, "bytes": n}
                               | {"queued": True, "waiting": n, "reason": "..."}
A label is queued instead of printed when:
  - other labels are already waiting (keeps the order),
  - the printer is not reachable (computer off / asleep / printer off), or
  - it is outside working hours and the label was not explicitly forced.
A print error that waiting cannot fix (e.g. a wrong relay key) is raised as before.
If labels that could print (working hours, or forced) stay stuck because the printer does not
answer for STUCK_ALERT_MIN minutes, one notification says so; it repeats only after the queue has
emptied (the "printed N waiting labels" notice says it is back).
"""
import base64
import json
import os
import threading
import time
import uuid

from label_printer import PrinterError

MAX_WAITING = 100
KEEP_DAYS = 14             # a label nobody printed in two weeks is dropped
STUCK_ALERT_MIN = 30       # warn when labels that could print have waited this long for the printer
STUCK_TITLE = "Labels waiting for the printer"


def log(msg):
    print("[print-queue] " + msg, flush=True)


class PrintQueue:
    def __init__(self, path, send, reachable, gate=None, notifier=None, clock=time.time):
        self.path = path
        self.send = send              # bytes -> int, raises PrinterError
        self.reachable = reachable    # () -> bool
        self.gate = gate              # hours.Gate or None
        self.notifier = notifier
        self.clock = clock
        self.stuck_since = None       # when labels that could print started waiting for the printer
        self.stuck_alerted = False
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self.items = self._load()

    # ---------- storage ----------
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                items = json.load(f)
            return items if isinstance(items, list) else []
        except Exception:
            return []

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.items, f)
        os.replace(tmp, self.path)

    # ---------- state ----------
    def _gate_open(self):
        return self.gate is None or self.gate.open()

    def summary(self):
        with self._lock:
            return [{"id": i["id"], "what": i["what"], "at": i["at"], "force": i.get("force", False)}
                    for i in self.items]

    def clear(self, item_id=None):
        with self._lock:
            before = len(self.items)
            self.items = [i for i in self.items if item_id and i["id"] != item_id]
            self._save()
            return before - len(self.items)

    # ---------- printing ----------
    def _enqueue(self, data, what, force, reason):
        self.items.append({"id": uuid.uuid4().hex[:12], "what": what, "at": self.clock(), "force": bool(force),
                           "data": base64.b64encode(bytes(data)).decode()})
        dropped = self.items[:-MAX_WAITING]
        self.items = self.items[-MAX_WAITING:]
        self._save()
        for d in dropped:
            log("queue full: dropped %s" % d["what"])
        log("waiting (%s): %s" % (reason, what))
        return {"queued": True, "waiting": len(self.items), "reason": reason}

    def submit(self, data, what="label", force=False):
        with self._lock:
            if self.items:
                return self._enqueue(data, what, force, "other labels are waiting")
            if not force and not self._gate_open():
                return self._enqueue(data, what, force, "outside working hours")
            if not self.reachable():
                return self._enqueue(data, what, force, "printer not reachable")
            try:
                n = self.send(data)
            except PrinterError as e:
                if getattr(e, "retry", False):
                    return self._enqueue(data, what, force, str(e))
                raise
            return {"printed": True, "bytes": n}

    def flush(self, ignore_hours=False):
        """Print what waits, in order, as far as possible. Returns how many printed.
        ignore_hours: "print now" pressed in the app - working hours do not hold the labels back."""
        printed = []
        with self._lock:
            now = self.clock()
            old = [i for i in self.items if now - float(i.get("at") or now) > KEEP_DAYS * 86400]
            if old:
                self.items = [i for i in self.items if i not in old]
                self._save()
                for i in old:
                    log("dropped after %d days: %s" % (KEEP_DAYS, i["what"]))
            if not self.items:
                self.stuck_since, self.stuck_alerted = None, False
                return 0
            gate_open = ignore_hours or self._gate_open()
            blocked = False           # a label that may print now could not
            if not self.reachable():
                blocked = gate_open or bool(self.items[0].get("force"))
            while self.items and not blocked:
                item = self.items[0]
                if not (gate_open or item.get("force")):
                    break
                try:
                    self.send(base64.b64decode(item["data"]))
                except PrinterError as e:
                    log("still not printing %s: %s" % (item["what"], e))
                    blocked = True
                    break
                printed.append(self.items.pop(0)["what"])
                self._save()
            alert = self._check_stuck(blocked, printed, now)
        if alert and self.notifier:
            try:
                self.notifier.send(*alert)
            except Exception as e:
                log("stuck alert failed: %r" % e)
        if printed:
            log("printed %d waiting label(s)" % len(printed))
            if self.notifier:
                self.notifier.send("Atelier: printed %d waiting label(s)" % len(printed), "\n".join(printed),
                                   "atelier-print-queue")
        return len(printed)

    def _check_stuck(self, blocked, printed, now):
        """Track how long printable labels wait for the printer; returns the alert to send, once."""
        if not self.items:
            self.stuck_since, self.stuck_alerted = None, False
            return None
        if not blocked or printed:
            self.stuck_since = None   # it printed, or the labels only wait for working hours
            return None
        if self.stuck_since is None:
            self.stuck_since = now
            return None
        mins = (now - self.stuck_since) / 60
        if self.stuck_alerted or mins < STUCK_ALERT_MIN:
            return None
        self.stuck_alerted = True
        n = len(self.items)
        log("labels stuck for %d min, alert sent" % mins)
        return (STUCK_TITLE, "%d label%s waiting for %d minutes: the printer does not answer. Check that the "
                "computer with the print relay is on and awake and the printer is on and in Bluetooth range. "
                "They print by themselves once it is back." % (n, "" if n == 1 else "s", mins),
                "atelier-print-stuck")

    def wake(self):
        self._wake.set()

    def loop(self, every=30):
        while True:
            self._wake.wait(every)
            self._wake.clear()
            try:
                self.flush()
            except Exception as e:      # never let the thread die
                log("flush failed: %r" % e)
