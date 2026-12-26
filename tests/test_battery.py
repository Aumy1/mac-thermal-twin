"""REQ-31: battery health, cycles and use per day."""
import sys
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT)]

from telemetry import battery
from telemetry.app import Session
from telemetry.storage import Store

NOW = {"cycles": 89, "rated": 1000, "health": 99}
LOG = """2026-12-19 09:00:00 -0500 Assertions  \tSummary- [System: PrevIdle] Using Batt(Charge: 80)
2026-12-19 12:00:00 -0500 Sleep  \tEntering Sleep state due to 'Idle Sleep':TCPKeepAlive=active Using BATT (Charge:70%) 5 secs
2026-12-19 13:00:00 -0500 Assertions  \tSummary- [System: PrevIdle] Using AC(Charge: 68)
2026-12-19 14:00:00 -0500 Assertions  \tSummary- [System: PrevIdle] Using AC(Charge:          )
2026-12-19 18:00:00 -0500 Assertions  \tSummary- [System: PrevIdle] Using AC(Charge: 100)
2026-12-19 19:00:00 -0500 Assertions  \tSummary- [System: PrevIdle] Using AC(Charge: 99)
a line about something else, Charge: 5
2026-12-21 08:00:00 -0500 Wake  \tWake from Deep Idle Using Batt (Charge:90%)
""".splitlines()


def days(*used, start=1, cycles=None):
    return [{"day": f"2026-12-{start + i:02d}", "used": u, "cycles": cycles, "health": None} for i, u in enumerate(used)]


class Battery(unittest.TestCase):
    def test_req31_use_per_day_counts_only_discharge(self):
        # 80 to 68 on battery is 12. Charging and the 1% drift on mains do not count. The 20th was all asleep.
        self.assertEqual(battery.daily_use(LOG), {"2026-12-19": 12, "2026-12-20": 0, "2026-12-21": 9})
        self.assertEqual(battery.daily_use([]), {})

    def test_req31_averages_leave_out_partial_days(self):
        s = battery.summary(NOW, days(5, 40, 20, 0, 90), date(2026, 7, 5), date(2026, 12, 5))
        self.assertAlmostEqual(s["used_per_day"], 20)
        self.assertEqual(s["used_days"], 3)
        self.assertAlmostEqual(s["cycles_per_day"], 89 / 153)
        self.assertAlmostEqual(s["years_left"], 911 / (89 / 153) / 365.25)

    def test_req31_own_count_replaces_the_setup_date_after_a_month(self):
        s = battery.summary(NOW, days(5, start=1, cycles=59), date(2026, 7, 5), date(2026, 12, 31))
        self.assertEqual((s["basis"], s["since"], s["cycles_per_day"]), ("tracked", "2026-12-01", 1.0))

    def test_req31_new_mac_has_no_made_up_averages(self):
        s = battery.summary({**NOW, "cycles": 0}, days(10), date(2026, 12, 1), date(2026, 12, 1))
        self.assertEqual([s[k] for k in ("cycles_per_day", "used_per_day", "years_left")], [None] * 3)

    def test_req31_history_is_kept_and_never_read_during_a_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, busy = Path(tmp) / "t.sqlite", threading.Event()
            t = battery.BatteryTracker(lambda: Store(db), busy.is_set)
            with mock.patch.object(battery, "read_battery", lambda: {**NOW}), \
                    mock.patch.object(battery, "read_daily_use", side_effect=[{"2026-12-01": 50, "2026-12-02": 9}, {"2026-12-01": 3, "2026-12-02": 30}]) as log:
                busy.set()
                t.refresh()
                log.assert_not_called()
                busy.clear()
                t.refresh()
                t.refresh(every_s=600)
                self.assertEqual(log.call_count, 1)
                t.refresh()
                saved = {d["day"]: d["used"] for d in t.report()["days"]}
            self.assertEqual((saved["2026-12-01"], saved["2026-12-02"]), (50, 30))  # macOS had dropped part of the 1st

    def test_req31_macs_without_a_battery_say_so(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(battery, "_output", return_value=b""):
            self.assertIsNone(battery.read_battery())
            session = Session(Path(tmp) / "t.sqlite", {})
            self.assertEqual(session.battery.report(), {"present": False})


if __name__ == "__main__":
    unittest.main()
