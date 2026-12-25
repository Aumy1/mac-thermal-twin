"""Simulated runs for the demo and the tests. Always marked as simulated."""
from __future__ import annotations

import datetime as dt
import random

from thermal.network import Ladder

from .control import PROFILES, Profile
from .storage import Store

TRUE = {"r": [3.0, 1.6], "c": [12.0, 560.0], "ambient": 21.0}


def simulate(profile: Profile, load_w: float = 11.0, idle_w: float = 0.6, other_w: float = 3.0,
             limit_c: float = 60.0, noise: float = 0.25, seed: int = 1, true: dict = TRUE,
             ambient_drift: float = 0.0) -> list:
    """A two-node Mac that cuts power to stay under limit_c, sampled once a second."""
    rng = random.Random(seed)
    net = Ladder(true["r"], true["c"], true["ambient"])
    temps, soc, rows = net.steady([idle_w, other_w]), idle_w, []
    heat_end = profile.idle_s + profile.heat_s
    for t in range(int(profile.total_s)):
        phase = "idle" if t < profile.idle_s else "heat" if t < heat_end else "cool"
        if phase == "heat":
            soc = load_w if t == profile.idle_s else min(load_w, max(2.0, soc + 0.05 * (limit_c - temps[0])))
        else:
            soc = idle_w
        net.ambient = true["ambient"] + ambient_drift * t / profile.total_s
        temps = net.step(temps, [soc, other_w], 1.0)
        die = temps[0] + rng.gauss(0, noise)
        mhz = 3200 * (soc / load_w) ** 0.45 if phase == "heat" else 1100
        rows.append({"t_s": float(t + 1), "phase": phase, "soc_w": soc, "cpu_w": soc, "gpu_w": 0.0,
                     "ane_w": 0.0, "system_w": soc + other_w, "die_c": die, "hotspot_c": die + 4,
                     "battery_c": 22 + 0.5 * (temps[1] - 21), "n_die": 12, "window_s": 1.0,
                     "p_mhz": mhz, "e_mhz": 2000.0 if phase == "heat" else 1000.0,
                     "thermal_pressure": "Heavy" if phase == "heat" and soc < 0.8 * load_w else "Nominal"})
    return rows


def fill(store: Store) -> None:
    better = {"r": [2.4, 1.6], "c": [12.0, 560.0], "ambient": 21.0}
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    for i, (label, true) in enumerate((("Simulated: before", TRUE), ("Simulated: after new pads", better))):
        p = PROFILES["baseline"]
        cfg = {"simulated": True, "profile": vars(p), "load": {"kind": "cpu", "threads": 4, "duty": 1.0},
               "machine": {"model": "Simulated Mac", "chip": "none"}}
        rid = store.start_run(label, (now + dt.timedelta(hours=i)).isoformat(), None, cfg)
        utc = now.isoformat()
        for seq, row in enumerate(simulate(p, seed=i + 1, true=true)):
            store.add_sample(rid, seq, {**row, "utc": utc}, ())
        store.finish_run(rid, "complete", "simulated")
