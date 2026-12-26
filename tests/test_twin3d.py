import json
import math
import subprocess
import sys
import time
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT)]

from telemetry.control import PROFILES
from telemetry.demo import TRUE, simulate
from thermal.network import newton_cooling
from thermal.stack import Stack, solve_stack
from thermal.twin3d import (TIMS, Calibration, Layer, Material, build_mac, calibrate, graded, make_problem,
                            reduce_model, run_transient, solve_steady, view_model)


def slab(k=1.0, t_mm=20.0, cells=40, h=50.0, rho=2000.0, cp=1000.0):
    m = Material("slab", k, k, rho, cp, 0)
    return make_problem([Layer("slab", m, (0, 50), (0, 50), t_mm, cells)], [0, 25, 50], [0, 25, 50], h)


class Solver3D(unittest.TestCase):
    def test_req20_steady_heat_out_equals_heat_in(self):
        for tim in TIMS:
            r = solve_steady(build_mac(tim), 8.0, 3.0)
            self.assertAlmostEqual(r.lost_w, 11.0, places=6)

    def test_req20_transient_energy_balance(self):
        steps = [(1.0, 10.0, 3.0)] * 200 + [(1.0, 0.0, 3.0)] * 200
        rows, _ = run_transient(build_mac(), steps)
        put_in = sum(dt * (a + b) for dt, a, b in steps)
        self.assertAlmostEqual((sum(r[1] for r in rows) + rows[-1][2]) / put_in, 1.0, places=7)

    def test_req21_lumped_cooling_matches_newton(self):
        p = slab(k=500, t_mm=2, cells=2, h=10)       # Biot number 4e-5: one temperature throughout
        tau = 2000 * 1000 * 0.002 / 10
        rows, _ = run_transient(p, [(5.0, 0, 0)] * 200, start=60.0)
        for i in (0, 50, 199):
            self.assertAlmostEqual(rows[i][0], newton_cooling(5.0 * (i + 1), 60, 0, tau, 1), delta=0.01)

    def test_req21_thick_slab_matches_exact_series(self):
        # Biot number 1: inside and outside differ. Exact answer is the Fourier series.
        k, length, h, a = 1.0, 0.02, 50.0, 1.0 / (2000 * 1000)
        roots = []
        for n in range(30):
            lo, hi = n * math.pi + 1e-9, n * math.pi + math.pi / 2 - 1e-9
            for _ in range(80):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if mid * math.tan(mid) < h * length / k else (lo, mid)
            roots.append(lo)
        steps = 100
        rows, _ = run_transient(slab(k, 20, 40, h), [(2.0, 0, 0)] * steps, start=50.0)
        t = 2.0 * steps
        exact = 50 * sum(4 * math.sin(z) / (2 * z + math.sin(2 * z)) * math.sin(z) / z * math.exp(-z * z * a * t / length ** 2)
                         for z in roots)
        self.assertAlmostEqual(rows[-1][0], exact, delta=0.02)

    def test_req21_steady_1d_layers_match_hand_calculation(self):
        mats = [Material("a", 160, 160, 1, 1), Material("b", 1500, 10, 1, 1), Material("c", 5, 5, 1, 1), Material("d", 110, 110, 1, 1, 0)]
        t = [1.0, 0.1, 0.05, 0.7]
        full = (0, 20)
        layers = [Layer(m.name, m, full, full, d, 4, 1e-4 if i == 0 else 0) for i, (m, d) in enumerate(zip(mats, t))]
        r = solve_steady(make_problem(layers, [0, 10, 20], [0, 10, 20], 100.0), 2.0)
        flux = 2.0 / 0.02 ** 2
        exact = flux * (1 / 100 + 1e-3 / 160 + 1e-4 + 1e-4 / 10 + 5e-5 / 5 + 7e-4 / (3 * 110))  # source spread through d
        self.assertAlmostEqual(r.chip / exact, 1.0, delta=0.001)

    def test_req21_time_steps_are_second_order(self):
        def end(n):
            return run_transient(slab(), [(200 / n, 0, 0)] * n, start=50.0)[0][-1][0]
        ref = end(1600)
        e = [abs(end(n) - ref) for n in (25, 50, 100)]
        for a, b in zip(e, e[1:]):
            self.assertGreater(math.log2(a / b), 1.6)

    def test_req22_graphite_direction_matters(self):
        p = build_mac()
        g = p.layers[1].material

        def chip(**k):
            return solve_steady(replace(p, layers=[p.layers[0], replace(p.layers[1], material=replace(g, **k)), *p.layers[2:]]), 8).chip
        base = chip()
        self.assertGreater(chip(kxy=10) - base, 5)       # losing the in-plane path is costly
        self.assertGreater(base - chip(kz=1500), 0.05)   # a better through-plane path helps a little
        self.assertLess(base - chip(kz=1500), 3)

    def test_req22_grid_independence(self):
        a, b = (solve_steady(build_mac(refine=r), 8).chip for r in (1, 2))
        self.assertAlmostEqual(a / b, 1.0, delta=0.02)

    def test_req22_agrees_with_the_separate_2d_solver(self):
        s = Stack()
        r3, r2 = solve_steady(build_mac(), 8.0, 3.0), solve_stack(s, 8.0, 0.0, 3.0, cell_mm=2.1)
        self.assertAlmostEqual(r3.chip / r2.die_c, 1.0, delta=0.03)
        self.assertAlmostEqual(r3.case_max / r2.case_max_c, 1.0, delta=0.03)
        self.assertAlmostEqual(r3.case_mean / r2.case_mean_c, 1.0, delta=0.005)

    def test_req32_every_air_solves_and_agrees_with_the_2d_solver(self):
        from thermal.stack import AIRS, compare_materials
        for model, air in AIRS.items():
            with self.subTest(model):
                s = air.stack
                r3, r2 = solve_steady(build_mac(stack=s), 8.0, 3.0), solve_stack(s, 8.0, 0.0, 3.0, cell_mm=s.die_mm / 6)
                self.assertAlmostEqual(r3.lost_w, 11.0, delta=0.01)      # all the heat gets out
                self.assertAlmostEqual(r3.chip / r2.die_c, 1.0, delta=0.05)
                self.assertAlmostEqual(r3.case_mean / r2.case_mean_c, 1.0, delta=0.005)
                self.assertGreater(r3.chip, r3.case_max)
        names = [m["name"] for m in compare_materials(AIRS["MacBookAir10,1"].stack, 8, 20)]
        self.assertEqual(names[0], "Standard paste, aluminium plate")    # the M1 has no graphite

    def test_req23_tim_ranking(self):
        r = {k: solve_steady(build_mac(k), 8).chip for k in TIMS}
        self.assertLess(r["liquid"], r["graphene"])
        self.assertLess(r["graphene"], r["paste"])
        # By hand: resistance saved is the change in t/k over the die area.
        saved = 8 * (0.05e-3 / 5 - 0.03e-3 / 40) / 0.0126 ** 2
        self.assertAlmostEqual(r["paste"] - r["liquid"], saved, delta=0.02)

    def test_req24_browser_model_matches_full_solver(self):
        p = build_mac()
        m = reduce_model(p)
        # The browser steps each mode exactly. The full solver is second order, so its own error
        # after a power switch must shrink with the step: 0.02 s steps are a fair judge.
        steps = [(0.02, 12.0 if i % 300 < 170 else 1.0, 3.0) for i in range(900)]
        full, _ = run_transient(p, steps)
        worst = max(abs(a - b[0]) for a, b in zip(m.simulate(steps), full))
        self.assertLess(worst, 0.01)
        a_end = [(8 * u + 3 * v) / r for r, (u, v) in zip(m.rate, m.drive)]
        rise = solve_steady(p, 8, 3).rise
        keep = [t for t, c in zip(rise, p.cells()) if c >= 0]
        err = max(abs(sum(a * s[i] for a, s in zip(a_end, m.shape)) - t) for i, t in enumerate(keep))
        self.assertLess(err, 0.001)

    def test_req25_calibrated_twin_follows_a_run(self):
        from telemetry.checkup import fit_dict
        from thermal.fit import fit_run
        rows = simulate(PROFILES["baseline"])
        fit, _, _ = fit_run(rows)
        cal = calibrate(fit_dict(fit))
        self.assertGreater(cal.package_r, 0)
        p = build_mac(cal=cal)
        self.assertAlmostEqual(solve_steady(p, 1).chip, sum(TRUE["r"]), delta=0.15)
        warm = [(20000.0, rows[0]["soc_w"], 3.0)]  # settled before the test starts
        sim = reduce_model(p).simulate(warm + [(1.0, r["soc_w"], r["system_w"] - r["soc_w"]) for r in rows])[1:]
        rms = math.sqrt(sum((fit.ambient + s - r["die_c"]) ** 2 for s, r in zip(sim, rows)) / len(rows))
        self.assertLess(rms, 1.0)

    def test_req27_both_sizes_and_the_air_gap(self):
        from thermal import stack
        from thermal.twin3d import gap_stack
        big = solve_steady(build_mac(), 8)
        gap = solve_steady(build_mac(stack=gap_stack()), 8)
        self.assertGreater(gap.chip - big.chip, 20)            # an air gap costs far more than any paste
        self.assertAlmostEqual(gap.case_mean, big.case_mean, places=4)  # same heat, same average case
        try:
            stack.use_mac("Mac17,3")
            small = solve_steady(build_mac(), 8)
        finally:
            stack.use_mac(stack.DEFAULT)
        self.assertGreater(small.case_mean, big.case_mean)     # less area to cool with

    def test_req25_short_run_is_not_used_for_calibration(self):
        from telemetry.checkup import fit_dict
        from thermal.fit import fit_run
        self.assertIsNone(calibrate(fit_dict(fit_run(simulate(PROFILES["quick"]))[0])))

    def test_req24_view_data_is_complete(self):
        v = view_model()
        self.assertEqual(set(v["tims"]), set(TIMS))
        self.assertEqual([la["name"] for la in v["layers"]],
                         ["Aluminium case", "Graphite spreader", "Standard paste", "Silicon die"])

    def follow_live(self, room_guess, system=True):
        """Run the page's own live code (macOS includes a JavaScript engine) on a Mac with known chip power."""
        page = (ROOT / "ui" / "twin.html").read_text(encoding="utf-8")
        code = page[page.index("const goal ="):page.index("/* ---------- end live")]
        m = reduce_model(build_mac())
        tim = {"rate": m.rate, "drive": m.drive, "chip": m.chip}
        script = """
        const clamp = (v, a, b) => Math.min(b, Math.max(a, v)), mix = (a, b, f) => a + (b - a) * f;
        %s
        const t = %s, L = { room: %f, a: null }, out = [];
        let a = settled(t, 1, 4);
        for (let s = 0; s < 1500; s++) {
          const u = s < 300 ? 1 : s < 900 ? 12 : 2; a = step(t, a, 1, u, 4);
          const die = 21 + chipRise(t, a);
          follow(t, L, die, %s, 1); out.push([s, u, L.watts, L.room + chipRise(t, L.a) - die, L.room]);
        }
        JSON.stringify(out)""" % (code, json.dumps(tim), room_guess, "u + 4" if system else "null")
        done = subprocess.run(["osascript", "-l", "JavaScript", "-"], input=script, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_req30_live_view_finds_the_chip_power_from_temperature(self):
        for s, true, found, error, _ in self.follow_live(21):
            self.assertLess(abs(error), 0.3)                   # the drawn chip sits on the sensor reading
            if s % 300 > 60 and s % 900 > 60:                  # a minute after each change of load
                self.assertAlmostEqual(found, true, delta=0.5)

    def test_req30_live_view_survives_bad_inputs(self):
        for rows in (self.follow_live(25), self.follow_live(17), self.follow_live(21, system=False)):
            self.assertTrue(all(math.isfinite(v) for r in rows for v in r))
            self.assertLess(max(abs(r[3]) for r in rows[300:]), 2.5)
            self.assertAlmostEqual(rows[890][2], 12, delta=2.5)


if __name__ == "__main__":
    t = time.time()
    unittest.main()
