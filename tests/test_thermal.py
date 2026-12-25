import math
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT)]

from telemetry.control import PROFILES, Profile
from telemetry.demo import TRUE, simulate
from thermal.fit import FitError, fit_run, lag, system_power_is_heat
from thermal.network import Ladder, foster_to_ladder, newton_cooling, rk4
from thermal.stack import Stack, compare_materials, h_from_fit, solve_stack


class Solver(unittest.TestCase):
    def test_req11_newton_cooling(self):
        net, temps = Ladder([4.0], [50.0], 20.0), [90.0]
        for t in range(1, 1001):
            temps = net.step(temps, [0.0], 1.0)
            self.assertAlmostEqual(temps[0], newton_cooling(t, 90, 20, 4, 50), places=3)

    def test_req11_step_heating(self):
        net, temps = Ladder([4.0], [50.0], 20.0), [20.0]
        for t in range(1, 1001):
            temps = net.step(temps, [10.0], 1.0)
            self.assertAlmostEqual(temps[0], newton_cooling(t, 20, 20, 4, 50, 10), places=3)

    def test_req11_error_falls_with_fourth_power_of_step(self):
        err = [abs(rk4(lambda t, y: -(y - 20) / 10, 90, 20, n) - newton_cooling(20, 90, 20, 1, 10)) for n in (8, 16, 32)]
        for coarse, fine in zip(err, err[1:]):
            self.assertAlmostEqual(math.log2(coarse / fine), 4, delta=0.3)

    def test_req11_two_nodes_match_exact_solution(self):
        r1, t1, r2, t2 = 3.0, 20.0, 1.5, 900.0
        r, c = foster_to_ladder(r1, t1, r2, t2)
        net, temps = Ladder(r, c, 20.0), [20.0, 20.0]
        for t in range(1, 2001):
            temps = net.step(temps, [10.0, 0.0], 1.0)
            exact = 20 + 10 * (r1 * (1 - math.exp(-t / t1)) + r2 * (1 - math.exp(-t / t2)))
            self.assertAlmostEqual(temps[0], exact, places=3)

    def test_req12_energy_balance(self):
        net, temps, lost, h = Ladder([3, 1.6], [12, 560], 20.0), [20.0, 20.0], 0.0, 0.1
        for _ in range(20000):
            before = net.flow(temps)[-1]
            temps = net.step(temps, [10.0, 2.0], h)
            lost += h * (before + net.flow(temps)[-1]) / 2
        stored = sum(c * (t - 20) for c, t in zip(net.c, temps))
        self.assertAlmostEqual((stored + lost) / (12 * 20000 * h), 1.0, places=5)

    def test_req12_steady_state_and_large_steps(self):
        net = Ladder([3, 1.6], [12, 560], 20.0)
        self.assertEqual([round(x, 6) for x in net.steady([10, 2])], [69.2, 39.2])
        temps = [20.0, 20.0]
        for _ in range(50):
            temps = net.step(temps, [10, 2], 500.0)  # far above the stability limit
        self.assertAlmostEqual(temps[0], 69.2, places=4)


class FitTests(unittest.TestCase):
    def check(self, rows, tol, ambient=None, true=TRUE):
        f, _, _ = fit_run(rows, ambient)
        lad = f.ladder()
        self.assertAlmostEqual(f.r_total / sum(true["r"]), 1, delta=tol)
        self.assertAlmostEqual(lad["r_chip_case"] / true["r"][0], 1, delta=tol)
        self.assertAlmostEqual(lad["c_chip"] / true["c"][0], 1, delta=2 * tol)
        self.assertAlmostEqual(lad["c_case"] / true["c"][1], 1, delta=3 * tol)
        return f

    def test_req13_recovers_known_values_while_throttling(self):
        rows = simulate(PROFILES["baseline"])
        self.assertLess(min(r["soc_w"] for r in rows if r["phase"] == "heat"), 11)
        f = self.check(rows, 0.05)
        self.assertAlmostEqual(f.ambient, 21, delta=1.0)
        self.assertTrue(f.case_resolved)
        self.assertLess(f.rmse, 0.35)       # the noise alone is 0.25
        self.assertLess(f.cooling_rmse, 1.0)
        self.assertEqual(f.case_input, "system_w")

    def test_req13_known_room_temperature(self):
        self.assertEqual(self.check(simulate(PROFILES["baseline"]), 0.05, ambient=21.0).ambient, 21.0)

    def test_req13_lag_is_exact(self):
        t = [float(i) for i in range(200)]
        x = lag(t, [0.0] + [10.0] * 199, 30.0, 0.0)
        self.assertAlmostEqual(x[-1], 10 * (1 - math.exp(-199 / 30)), places=9)

    def test_req14_short_run_is_not_trusted(self):
        f, _, _ = fit_run(simulate(PROFILES["quick"]))
        self.assertFalse(f.case_resolved)
        self.assertAlmostEqual(f.r_chip / 3.0, 1, delta=0.1)  # the fast part is still good

    def test_req14_error_bars_cover_the_truth(self):
        hits = 0
        for seed in range(6):
            f, _, _ = fit_run(simulate(PROFILES["baseline"], seed=seed, limit_c=200))
            hits += abs(f.r_total - 4.6) < 3 * f.se["r_total"] + 0.03 * 4.6
        self.assertGreaterEqual(hits, 5)

    def test_req14_spreader_is_not_mistaken_for_the_case(self):
        # Three stages, like a real Air: chip, spreader, and a heavy case that needs an hour.
        net, rows = Ladder([2.0, 1.0, 1.2], [2.7, 50.0, 900.0], 22.0), []
        temps = net.steady([0.8, 0, 3.0])
        for t in range(480):
            soc = 16.0 if 60 <= t < 240 else 0.8
            temps = net.step(temps, [soc, 0, 3.0], 1.0)
            rows.append({"t_s": t + 1.0, "phase": "idle" if t < 60 else "heat" if t < 240 else "cool",
                         "soc_w": soc, "system_w": soc + 3, "die_c": temps[0]})
        self.assertFalse(fit_run(rows)[0].case_resolved)

    def test_req14_charging_is_not_treated_as_heat(self):
        rows = simulate(PROFILES["baseline"])
        charging = [{**r, "system_w": r["system_w"] + 21} for r in rows]
        self.assertTrue(system_power_is_heat(rows))
        self.assertFalse(system_power_is_heat(charging))
        f, _, _ = fit_run(charging)
        self.assertEqual(f.case_input, "soc_w")
        self.assertAlmostEqual(f.r_total / 4.6, 1, delta=0.05)

    def test_req14_useless_data_is_refused(self):
        with self.assertRaises(FitError):
            fit_run(simulate(Profile(20, 0, 60)))
        rows = [{**r, "die_c": None} for r in simulate(PROFILES["smoke"])]
        with self.assertRaises(FitError):
            fit_run(rows)


class StackTests(unittest.TestCase):
    def test_req15_heat_out_equals_heat_in(self):
        s = Stack()
        r = solve_stack(s, 8.0, 20.0, 3.0)
        area = s.case_w_mm * s.case_d_mm * 1e-6
        self.assertAlmostEqual((r.case_mean_c - 20) * s.h * area, 11.0, delta=0.02)

    def test_req15_perfect_spreading_limit(self):
        s = Stack(case_k=1e6, sp_k=1e6, contact_h=1e7)
        r = solve_stack(s, 10.0, 20.0, tol=1e-7)
        self.assertAlmostEqual(r.case_max_c, 20 + 10 / (s.h * s.case_w_mm * s.case_d_mm * 1e-6), delta=0.1)
        self.assertAlmostEqual(r.die_c - r.case_max_c, 10 * r.r_die_stack, delta=0.1)

    def test_req15_die_and_tim_by_hand(self):
        # 0.7 mm / 110 + 0.05 mm / 5, over 158.76 mm2
        self.assertAlmostEqual(solve_stack(Stack(), 1, 0).r_die_stack, 0.10307, places=4)

    def test_req15_grid_independence(self):
        a, b = (solve_stack(Stack(), 10, 20, cell_mm=c) for c in (4.2, 2.1))
        self.assertAlmostEqual((a.die_c - 20) / (b.die_c - 20), 1, delta=0.03)

    def test_req16_fit_sets_convection(self):
        s = replace(Stack(), h=h_from_fit(1.6))
        r = solve_stack(s, 10, 20)
        self.assertAlmostEqual((r.case_mean_c - 20) / 10, 1.6, delta=0.01)

    def test_req16_material_order(self):
        m = {x["name"]: x["die_c"] for x in compare_materials(Stack(), 10, 20)}
        self.assertLess(m["Liquid metal as TIM"], m["Standard paste, graphite spreader"])
        self.assertLess(m["Standard paste, graphite spreader"], m["Copper spreader, 0.1 mm"])
        self.assertLess(m["Copper spreader, 0.1 mm"], m["No spreader (bare case)"])


if __name__ == "__main__":
    unittest.main()
