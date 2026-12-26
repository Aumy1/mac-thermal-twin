import csv
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from fakes import plist
from telemetry.analysis import slope_per_min, summarize
from telemetry.control import PROFILES, Limits, Profile, SafetyMonitor, Schedule
from telemetry.powermetrics import StreamSplitter, parse_plist
from telemetry.sensors import DieAggregator, SensorFrame
from telemetry.storage import Store


class Powermetrics(unittest.TestCase):
    def test_req01_units(self):
        s = parse_plist(plist(12.5, "Heavy"))
        self.assertAlmostEqual(s.soc_w, 12.5)
        self.assertEqual((s.e_mhz, s.p_mhz, s.gpu_mhz), (1000.0, 3200.0, 444.0))
        self.assertAlmostEqual(s.cpu_active, 0.75)
        self.assertAlmostEqual(s.gpu_active, 0.1)
        self.assertEqual(s.thermal_pressure, "Heavy")

    def test_req01_energy_fallback(self):
        import plistlib
        root = plistlib.loads(plist(window_s=0.5))
        root["processor"] = {"cpu_energy": 2000, "gpu_energy": 500, "ane_energy": 0}
        s = parse_plist(plistlib.dumps(root))
        self.assertAlmostEqual(s.cpu_w, 4.0)  # 2 J in 0.5 s
        self.assertAlmostEqual(s.soc_w, 5.0)

    def test_req01_unfamiliar_cluster_names(self):
        s = parse_plist(plist(clusters=[{"name": "E-Cluster", "freq_hz": 1e9},
                                        {"name": "S0-Cluster", "freq_hz": 4.4e9}]))
        self.assertEqual((s.e_mhz, s.p_mhz), (1000.0, 4400.0))

    def test_req02_stream_in_any_chunk_size(self):
        stream = b"\0".join(plist(w) for w in (1, 2, 3)) + b"\0"
        for size in (1, 7, 1000, len(stream)):
            sp, got = StreamSplitter(), []
            for i in range(0, len(stream), size):
                got += sp.feed(stream[i:i + size])
            self.assertEqual([parse_plist(g).soc_w for g in got], [1, 2, 3])

    def test_req02_bad_plist_is_an_error(self):
        for bad in (b"junk</plist>", b"", plist()[:200] + b"</plist>"):
            with self.assertRaises(ValueError):
                parse_plist(bad)


class Sensors(unittest.TestCase):
    def test_req03_mean_and_hotspot(self):
        t = DieAggregator()(SensorFrame(hid={"gas gauge battery": 30.0, "PMU tdie1": 99.0},
                                        smc={"Tp01": 50, "Te01": 40, "Tg01": 60, "Ts0P": 28}))
        self.assertEqual((t.die_c, t.hotspot_c, t.cpu_c, t.gpu_c, t.battery_c, t.n_die),
                         (50, 60, 45, 60, 30.0, 3))

    def test_req03_every_m_series_chip_is_read(self):
        """Core and GPU sensor names per chip, as listed by the open-source monitor Stats."""
        chips = {"M1": ("Tp09 Tp0T Tp01 Tp05 Tp0D Tp0H", "Tg05 Tg0D Tg0L Tg0T"),
                 "M2": ("Tp1h Tp1t Tp1p Tp1l Tp01 Tp05 Tp09 Tp0D", "Tg0f Tg0j"),
                 "M3": ("Te05 Te0L Te0P Te0S Tf04 Tf09 Tf0A Tf0B Tf44 Tf49", "Tf14 Tf18 Tf19 Tf1A Tf24 Tf28"),
                 "M4": ("Te05 Te0S Te09 Te0H Tp01 Tp05 Tp09 Tp0D", "Tg0G Tg0H Tg0K Tg0L"),
                 "M5": ("Tp00 Tp04 Tp0C Tp0G Tp0O Tp0R", "Tg0U Tg0X Tg0d Tg0g")}
        for chip, (cpu, gpu) in chips.items():
            with self.subTest(chip):
                smc = {**{k: 80.0 for k in cpu.split()}, **{k: 60.0 for k in gpu.split()}, "TB1T": 30.0}
                t = DieAggregator()(SensorFrame(smc=smc))
                self.assertEqual((t.cpu_c, t.gpu_c, t.n_die), (80, 60, len(smc) - 1))
        old = DieAggregator()(SensorFrame(hid={"pACC MTR Temp Sensor1": 80, "eACC MTR Temp Sensor0": 70,
                                               "GPU MTR Temp Sensor1": 60}))   # M1 on older macOS
        self.assertEqual((old.cpu_c, old.gpu_c, old.hotspot_c), (75, 60, 80))

    def test_req03_m3_hottest_core_reaches_the_safety_check(self):
        self.assertEqual(DieAggregator()(SensorFrame(smc={"Te05": 60, "Tf04": 104})).hotspot_c, 104)

    def test_req32_every_air_has_its_own_model(self):
        from thermal import stack
        small, big = ("MacBookAir10,1", "Mac14,2", "Mac15,12", "Mac16,12", "Mac17,3"), ("Mac14,15", "Mac15,13", "Mac16,13", "Mac17,4")
        self.assertEqual(set(stack.AIRS), set(small + big))
        for models, inches, width in ((small, 13, 304.1), (big, 15, 340.4)):
            for m in models:
                a = stack.AIRS[m]
                self.assertEqual((a.inches, a.stack.case_w_mm), (inches, width), m)
                self.assertAlmostEqual(a.stack.die_mm ** 2 / a.die_mm2, 1, delta=0.01, msg=m)   # drawn and solved at its size
        self.assertEqual(stack.AIRS["MacBookAir10,1"].stack.case_d_mm, 212.4)
        try:
            self.assertEqual(stack.use_mac("Mac14,2"), "Mac14,2")
            self.assertEqual(stack.mac().case_d_mm, 215.0)
            self.assertEqual(stack.use_mac("Mac99,1"), stack.DEFAULT)   # not an Air we know
        finally:
            stack.use_mac(stack.DEFAULT)

    def test_req03_source_never_changes_midrun(self):
        a = DieAggregator()
        a(SensorFrame(smc={"Tp01": 50}))
        self.assertIsNone(a(SensorFrame(hid={"PMU tdie1": 60})).die_c)

    def test_req03_fallback_and_exclude(self):
        self.assertEqual(DieAggregator()(SensorFrame(hid={"PMU tdie1": 60})).die_c, 60)
        self.assertEqual(DieAggregator(exclude=["Tp02"])(SensorFrame(smc={"Tp01": 50, "Tp02": 9})).die_c, 50)


class Control(unittest.TestCase):
    def test_req05_schedule(self):
        s = Schedule(Profile(10, 20, 30))
        self.assertEqual([s.phase(t) for t in (0, 9.9, 10, 29.9, 30, 59.9, 60)],
                         ["idle", "idle", "heat", "heat", "cool", "cool", "done"])

    def test_req06_trip_keeps_full_cooling(self):
        s = Schedule(Profile(10, 20, 30))
        s.trip(15)
        self.assertEqual([s.phase(t) for t in (14, 15, 44, 45)], ["heat", "cool", "cool", "done"])

    def test_req06_safety_rules(self):
        lim = Limits(hotspot_c=100, hotspot_hold_s=5, battery_c=42, max_blind_s=3)
        m = SafetyMonitor(lim)
        self.assertIsNone(m.check(0, 101, 30, "Nominal"))
        self.assertIsNone(m.check(4, 99, 30, "Heavy"))    # a dip resets the timer
        self.assertIsNone(m.check(5, 101, 30, "Heavy"))
        self.assertIn("hotspot", m.check(10, 101, 30, "Heavy"))
        self.assertIn("battery", SafetyMonitor(lim).check(0, 50, 42, "Nominal"))
        self.assertIn("pressure", SafetyMonitor(lim).check(0, 50, 30, "Trapping"))
        m = SafetyMonitor(lim)
        self.assertIsNone(m.check(0, None, None, None))
        self.assertIn("no die temperature", m.check(3.5, None, None, None))


class Storage(unittest.TestCase):
    def test_req07_sqlite_and_csv_agree(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(Path(d) / "t.sqlite")
            rid = st.start_run("x", "now", 21.0, {"a": 1})
            for i in range(3):
                st.add_sample(rid, i, {"t_s": i, "utc": "u", "phase": "idle", "soc_w": i * 1.5},
                              [("smc", "Tp01", 40.0 + i)])
            st.finish_run(rid, "complete", "smc")
            a, b = st.export_csv(rid, Path(d))
            with open(a) as f:
                self.assertEqual([float(r["soc_w"]) for r in csv.DictReader(f)], [0, 1.5, 3.0])
            with open(b) as f:
                self.assertEqual([float(r["celsius"]) for r in csv.DictReader(f)], [40, 41, 42])
            self.assertEqual(st.run()["status"], "complete")
            st.close()


class Stress(unittest.TestCase):
    BIN = ROOT / "bin" / "cpu_stress"

    def test_req08_stops_at_deadline_and_reports(self):
        t = time.monotonic()
        out = subprocess.run([str(self.BIN), "--seconds", "0.5", "--threads", "1"],
                             capture_output=True, text=True, timeout=10)
        self.assertLess(time.monotonic() - t, 3)
        self.assertGreater(json.loads(out.stdout)["gflops"], 0)

    def test_req08_stops_on_signal(self):
        p = subprocess.Popen([str(self.BIN), "--seconds", "60", "--threads", "1"], stdout=subprocess.PIPE)
        time.sleep(0.3)
        p.terminate()
        p.communicate(timeout=3)

    def test_req08_stops_when_parent_dies(self):
        code = ("import subprocess,sys,time;"
                f"p=subprocess.Popen([{str(self.BIN)!r},'--seconds','60','--threads','1'],"
                "stdout=subprocess.DEVNULL);print(p.pid,flush=True);time.sleep(60)")
        parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        child = int(parent.stdout.readline())
        time.sleep(0.3)
        parent.kill()
        parent.communicate()
        for _ in range(40):
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(child)],
                                   capture_output=True, text=True).stdout.strip()
            if not state or state.startswith("Z"):
                return
            time.sleep(0.1)
        os.kill(child, signal.SIGKILL)
        self.fail("cpu_stress outlived its parent")

    def test_req08_rejects_bad_arguments(self):
        for bad in (["--seconds", "0"], ["--seconds", "1", "--duty", "2"], [], ["--seconds"]):
            self.assertEqual(subprocess.run([str(self.BIN), *bad], capture_output=True).returncode, 2)


class Analysis(unittest.TestCase):
    @staticmethod
    def rows(temp):
        return [{"t_s": t, "phase": "idle" if t < 60 else "heat", "soc_w": 1 if t < 60 else 10,
                 "system_w": None, "die_c": temp(t), "hotspot_c": None, "battery_c": None,
                 "p_mhz": None, "thermal_pressure": "Nominal"} for t in range(0, 460)]

    def test_req10_slope_and_steady_flag(self):
        ramp = self.rows(lambda t: 20 + t / 60)
        self.assertAlmostEqual(slope_per_min(ramp, "die_c"), 1.0)
        self.assertFalse(summarize(ramp, 20)["steady"])
        flat = summarize(self.rows(lambda t: 70.0), 20)
        self.assertTrue(flat["steady"])
        self.assertAlmostEqual(flat["apparent_r_c_per_w"], 5.0)


class Traceability(unittest.TestCase):
    def test_every_requirement_has_a_test(self):
        reqs = set(re.findall(r"REQ-(\d\d)", (ROOT / "docs/requirements.md").read_text()))
        code = "".join(p.read_text() for p in (ROOT / "tests").glob("test_*"))
        tested = set(re.findall(r"def test_req(\d\d)_|REQ-(?=(\d\d))", code))
        self.assertEqual(reqs, {a or b for a, b in tested})


if __name__ == "__main__":
    unittest.main()
