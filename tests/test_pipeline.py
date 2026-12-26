"""REQ-09: the full recorder, run against fake programs in a few seconds."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import fakes
from telemetry.control import Limits, Profile
from telemetry.runner import Config, Load, TelemetryError, run_test
from telemetry.storage import Store

DT = 0.05


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.flag = self.dir / "load_on"
        self.store = Store(self.dir / "t.sqlite")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_fake(self, sensor_life=None, power_life=None, stress_s=60, **limits):
        flag = self.flag

        def fake(role, dt, life=None):
            cmd = [sys.executable, str(ROOT / "tests/fakes.py"), role, str(flag), str(dt)]
            return cmd + ([str(life)] if life else [])

        class FakeLoad(Load):
            def commands(self, seconds):
                return [fake("stress", stress_s)]

        class FakeConfig(Config):
            def power_cmd(self):
                return fake("power", DT, power_life)

            def sensor_cmd(self):
                return fake("sensors", DT, sensor_life)

        cfg = FakeConfig(Profile(1, 3, 3), load=FakeLoad(), limits=Limits(**limits),
                         interval_s=DT, ambient_c=fakes.AMBIENT)
        rid = run_test(cfg, self.store, say=lambda _: None)
        return rid, self.store.samples(rid), {e["event"]: e["detail"] for e in self.store.events(rid)}

    def test_req09_full_cycle(self):
        rid, rows, _ = self.run_fake()
        phases = [r["phase"] for r in rows]
        self.assertEqual(sorted(set(phases), key=phases.index), ["idle", "heat", "cool"])
        self.assertEqual(self.store.run(rid)["status"], "complete")
        times = [r["t_s"] for r in rows]
        self.assertEqual(times, sorted(times))
        heat = [r for r in rows if r["phase"] == "heat"]
        # 3 s is 3.75 time constants, so the die ends near ambient + R * P = 70 C.
        self.assertAlmostEqual(heat[-1]["die_c"], 70, delta=3)
        self.assertAlmostEqual(heat[-1]["soc_w"], fakes.LOAD_W)
        self.assertLess(rows[-1]["die_c"], 27)
        self.assertFalse(self.flag.exists())

    def test_req09_safety_trip_turns_load_off(self):
        rid, rows, ev = self.run_fake(hotspot_c=50, hotspot_hold_s=0.2)
        self.assertIn("hotspot", ev["safety_trip"])
        # Counted in samples, not degrees: a busy test machine can pause, and the pretend chip heats meanwhile.
        over = [r for r in rows if r["phase"] == "heat" and r["hotspot_c"] is not None and r["hotspot_c"] >= 50]
        self.assertLessEqual(len(over), 12)                    # 0.2 s is 4 samples; without the cutoff there would be about 45
        self.assertEqual(rows[-1]["phase"], "cool")
        self.assertFalse(self.flag.exists())

    def test_req09_sensor_loss_turns_load_off(self):
        _, rows, ev = self.run_fake(sensor_life=2, max_blind_s=0.3)
        self.assertIn("no die temperature", ev["safety_trip"])
        self.assertIsNone(rows[-1]["die_c"])  # stale values are not repeated
        self.assertFalse(self.flag.exists())

    def test_req09_power_loss_fails_but_keeps_data(self):
        with self.assertRaises(TelemetryError):
            self.run_fake(power_life=2)
        self.assertEqual(self.store.run()["status"], "failed")
        self.assertGreater(len(self.store.samples(self.store.run()["id"])), 10)
        self.assertFalse(self.flag.exists())

    def test_req09_load_crash_is_noticed(self):
        _, _, ev = self.run_fake(stress_s=0.5)
        self.assertIn("load generator", ev["safety_trip"])


if __name__ == "__main__":
    unittest.main()
