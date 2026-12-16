"""The print queue (labels wait while the computer is off) and working hours that follow the computer."""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import hours  # noqa: E402
import print_queue  # noqa: E402
from label_printer import PrinterError  # noqa: E402


class MemStore:
    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def send(self, title, message, tag=None):
        self.sent.append((title, message, tag))
        return True


class Printer:
    def __init__(self):
        self.on = True
        self.printed = []
        self.error = None

    def send(self, data):
        if self.error:
            raise self.error
        if not self.on:
            raise PrinterError("computer not reachable", retry=True)
        self.printed.append(data)
        return len(data)


class Gate:
    def __init__(self):
        self.is_open = True

    def open(self, cfg=None):
        return self.is_open


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "print-queue.json")
        self.p = Printer()
        self.gate = Gate()
        self.notes = FakeNotifier()
        self.now = [1000.0]
        self.q = self.make()

    def make(self):
        return print_queue.PrintQueue(self.path, self.p.send, lambda: self.p.on, self.gate, self.notes,
                                      clock=lambda: self.now[0])

    def test_prints_right_away_when_it_can(self):
        self.assertEqual(self.q.submit(b"A", "AWB 1"), {"printed": True, "bytes": 1})
        self.assertEqual(self.p.printed, [b"A"])
        self.assertEqual(self.q.items, [])

    def test_waits_while_the_computer_is_off_then_prints_in_order(self):
        self.p.on = False
        r = self.q.submit(b"A", "AWB 1")
        self.assertTrue(r["queued"])
        self.assertEqual(r["reason"], "printer not reachable")
        self.p.on = True
        # a newer label must not jump the queue
        self.assertTrue(self.q.submit(b"B", "AWB 2")["queued"])
        self.assertEqual(self.q.flush(), 2)
        self.assertEqual(self.p.printed, [b"A", b"B"])
        self.assertEqual(self.notes.sent[0][0], "Atelier: printed 2 waiting label(s)")
        self.assertIn("AWB 1", self.notes.sent[0][1])

    def test_alerts_once_when_labels_are_stuck(self):
        self.p.on = False
        self.q.submit(b"A", "AWB 1")
        self.q.flush()                                   # starts the clock
        self.now[0] += 29 * 60
        self.q.flush()
        self.assertEqual(self.notes.sent, [])
        self.now[0] += 2 * 60
        self.q.flush()
        self.assertEqual([n[0] for n in self.notes.sent], [print_queue.STUCK_TITLE])
        self.assertIn("1 label waiting for 31 minutes", self.notes.sent[0][1])
        self.now[0] += 60 * 60
        self.q.flush()
        self.assertEqual(len(self.notes.sent), 1)        # only once
        self.p.on = True
        self.q.flush()
        self.assertEqual(self.notes.sent[-1][0], "Atelier: printed 1 waiting label(s)")
        # stuck again later: a new alert
        self.p.on = False
        self.q.submit(b"B", "AWB 2")
        self.q.flush()
        self.now[0] += 31 * 60
        self.q.flush()
        self.assertEqual([n[0] for n in self.notes.sent].count(print_queue.STUCK_TITLE), 2)

    def test_send_errors_count_as_stuck(self):
        self.p.on = False
        self.q.submit(b"A", "AWB 1")
        self.p.on = True
        self.p.error = PrinterError("not reachable over Bluetooth", retry=True)
        self.q.flush()
        self.now[0] += 31 * 60
        self.q.flush()
        self.assertEqual([n[0] for n in self.notes.sent], [print_queue.STUCK_TITLE])

    def test_no_alert_for_labels_held_by_working_hours(self):
        self.gate.is_open = False
        self.assertTrue(self.q.submit(b"A", "AWB 1")["queued"])
        self.p.on = False
        self.q.flush()
        self.now[0] += 5 * 3600
        self.q.flush()
        self.assertEqual(self.notes.sent, [])

    def test_survives_a_restart(self):
        self.p.on = False
        self.q.submit(b"A", "AWB 1")
        q2 = self.make()
        self.assertEqual([i["what"] for i in q2.summary()], ["AWB 1"])
        self.p.on = True
        self.assertEqual(q2.flush(), 1)
        self.assertEqual(self.make().items, [])

    def test_relay_reachable_but_printer_off(self):
        self.p.error = PrinterError("COM3 not reachable", retry=True)
        self.assertTrue(self.q.submit(b"A", "AWB 1")["queued"])
        self.assertEqual(self.q.flush(), 0)            # still failing: stays
        self.assertEqual(len(self.q.items), 1)
        self.p.error = None
        self.assertEqual(self.q.flush(), 1)

    def test_wrong_key_is_not_queued(self):
        self.p.error = PrinterError("refused the key")
        with self.assertRaises(PrinterError):
            self.q.submit(b"A", "AWB 1")
        self.assertEqual(self.q.items, [])

    def test_outside_hours_waits_unless_forced(self):
        self.gate.is_open = False
        self.assertEqual(self.q.submit(b"A", "auto")["reason"], "outside working hours")
        self.assertEqual(self.q.flush(), 0)            # computer on, but closed
        self.assertTrue(self.q.submit(b"B", "forced", force=True)["queued"])   # behind the first one
        self.assertEqual(self.q.flush(ignore_hours=True), 2)
        self.assertEqual(self.p.printed, [b"A", b"B"])

    def test_forced_label_alone_prints_outside_hours(self):
        self.gate.is_open = False
        self.assertTrue(self.q.submit(b"A", "forced", force=True)["printed"])

    def test_clear_and_old_labels(self):
        self.p.on = False
        self.q.submit(b"A", "AWB 1")
        self.q.submit(b"B", "AWB 2")
        first = self.q.summary()[0]["id"]
        self.assertEqual(self.q.clear(first), 1)
        self.assertEqual([i["what"] for i in self.q.summary()], ["AWB 2"])
        self.now[0] += 15 * 86400                       # two weeks later: dropped
        self.q.flush()
        self.assertEqual(self.q.items, [])
        self.q.submit(b"C", "AWB 3")
        self.assertEqual(self.q.clear(), 1)


class ComputerHoursTests(unittest.TestCase):
    def setUp(self):
        self.store = MemStore({"settings": {"workHours": {"enabled": False, "followComputer": True}}})
        self.state = [True]
        self.presence = hours.Presence(lambda: self.state[0])
        self.presence.poll()
        self.gate = hours.Gate(self.store, presence=self.presence)

    def test_open_only_while_the_computer_is_on(self):
        self.assertTrue(self.gate.open())
        self.state[0] = False
        self.presence.poll()
        self.assertFalse(self.gate.open())
        with self.assertRaises(PermissionError) as e:
            self.gate.require("No AWB is made")
        self.assertIn("your computer is off", str(e.exception))
        self.gate.require("No AWB is made", force=True)  # explicit choice still allowed

    def test_ignored_when_off_or_without_relay(self):
        self.store.data["settings"]["workHours"]["followComputer"] = False
        self.state[0] = False
        self.presence.poll()
        self.assertTrue(self.gate.open())
        self.store.data["settings"]["workHours"]["followComputer"] = True
        self.assertTrue(hours.Gate(self.store, presence=None).open())   # USB printer: nothing to follow

    def test_schedule_and_computer_both_count(self):
        wh = self.store.data["settings"]["workHours"]
        wh.update({"enabled": True, "weekdays": {"from": "00:00", "to": "00:01"}})
        self.assertFalse(self.gate.open())             # computer on, but outside the schedule
        self.assertIn("while your computer is on", hours.describe(hours.config(self.store.data)))

    def test_notifications_held_while_off(self):
        inner = FakeNotifier()
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        q = hours.QuietNotifier(inner, self.gate, os.path.join(tmp, "held.json"))
        self.state[0] = False
        self.presence.poll()
        q.send("New eMAG order #1", "1x Lamp", "emag-order-1")
        self.assertEqual(inner.sent, [])
        self.state[0] = True
        self.presence.poll()
        self.assertEqual(q.flush(), 1)
        self.assertEqual(inner.sent[0][0], "New eMAG order #1")

    def test_presence_reports_changes(self):
        seen = []
        p = hours.Presence(lambda: self.state[0], on_change=seen.append)
        p.poll()                                       # first look, on: reported (flushes the queue)
        self.state[0] = False
        p.poll()
        p.poll()                                       # no change: not reported again
        self.state[0] = True
        p.poll()
        self.assertEqual(seen, [True, False, True])



class RecheckTests(unittest.TestCase):
    """After a print the printer is asked again for a while: dropping off then means the label may be lost."""

    def setUp(self):
        self.p = Printer()
        self.notes = FakeNotifier()
        self.now = [1000.0]
        self.ready = [True]
        self.q = print_queue.PrintQueue(None, self.p.send, lambda: self.p.on, Gate(), self.notes,
                                        clock=lambda: self.now[0], printer_ready=lambda: self.ready[0])

    def test_printer_staying_on_says_nothing(self):
        self.q.submit(b"A", "AWB 1")
        for _ in range(6):
            self.now[0] += 30
            self.assertEqual(self.q.recheck(), [])
        self.assertEqual(self.q.watching, [])
        self.assertEqual(self.notes.sent, [])

    def test_drop_right_after_a_print_warns_once(self):
        self.q.submit(b"A", "AWB 4EMG1")
        self.now[0] += 30
        self.assertEqual(self.q.recheck(), [])
        self.now[0] += 45
        self.ready[0] = False
        self.assertEqual(self.q.recheck(), ["AWB 4EMG1"])
        self.assertEqual(len(self.notes.sent), 1)
        title, msg, tag = self.notes.sent[0]
        self.assertEqual(title, print_queue.RECHECK_TITLE)
        self.assertIn("AWB 4EMG1", msg)
        self.assertIn("Reprint", msg)
        self.now[0] += 30
        self.assertEqual(self.q.recheck(), [])
        self.assertEqual(len(self.notes.sent), 1)

    def test_drop_after_the_window_is_not_blamed_on_the_label(self):
        self.q.submit(b"A", "AWB 1")
        self.now[0] += print_queue.RECHECK_S + 1
        self.q.recheck()
        self.ready[0] = False
        self.now[0] += 30
        self.assertEqual(self.q.recheck(), [])
        self.assertEqual(self.notes.sent, [])

    def test_unknown_status_keeps_watching(self):
        self.ready[0] = None
        self.q.submit(b"A", "AWB 1")
        self.now[0] += 30
        self.assertEqual(self.q.recheck(), [])
        self.assertEqual(len(self.q.watching), 1)

    def test_labels_from_the_queue_are_watched_too(self):
        self.p.on = False
        self.q.submit(b"A", "AWB 1")
        self.q.submit(b"B", "AWB 2")
        self.p.on = True
        self.q.flush()
        self.ready[0] = False
        self.now[0] += 60
        self.assertEqual(self.q.recheck(), ["AWB 1", "AWB 2"])
        self.assertIn("they were", self.notes.sent[-1][1])

    def test_without_a_status_source_nothing_is_watched(self):
        q = print_queue.PrintQueue(None, self.p.send, lambda: True, Gate(), self.notes)
        q.submit(b"A", "AWB 1")
        self.assertEqual(q.watching, [])
        self.assertEqual(q.recheck(), [])


if __name__ == "__main__":
    unittest.main()
