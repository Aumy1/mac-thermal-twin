"""Quick check of a finished run. The model fit is in thermal/fit.py."""
from __future__ import annotations

from typing import Optional, Sequence


def mean(rows: Sequence, key: str) -> Optional[float]:
    v = [r[key] for r in rows if r[key] is not None]
    return sum(v) / len(v) if v else None


def slope_per_min(rows: Sequence, key: str) -> Optional[float]:
    """Least-squares slope in units per minute."""
    pts = [(r["t_s"] / 60.0, r[key]) for r in rows if r[key] is not None]
    if len(pts) < 3:
        return None
    mx = sum(x for x, _ in pts) / len(pts)
    my = sum(y for _, y in pts) / len(pts)
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    return sum((x - mx) * (y - my) for x, y in pts) / sxx if sxx else None


def summarize(rows: Sequence, ambient_c: Optional[float], tail_s: float = 60.0,
              slope_s: float = 300.0, steady_c_per_min: float = 0.1) -> dict:
    idle = [r for r in rows if r["phase"] == "idle"]
    heat = [r for r in rows if r["phase"] == "heat"]
    out = {"samples": len(rows), "steady": False}
    for name, part in (("idle", idle), ("heat", heat)):
        if part:
            end = [r for r in part if r["t_s"] >= part[-1]["t_s"] - tail_s]
            out[name] = {k: mean(end, k) for k in
                         ("soc_w", "system_w", "die_c", "hotspot_c", "battery_c", "p_mhz")}
    if heat:
        out["pressure_seen"] = sorted({r["thermal_pressure"] for r in heat if r["thermal_pressure"]})
        if heat[-1]["t_s"] - heat[0]["t_s"] >= slope_s:
            last = [r for r in heat if r["t_s"] >= heat[-1]["t_s"] - slope_s]
            out["die_slope_c_per_min"] = s = slope_per_min(last, "die_c")
            out["steady"] = s is not None and abs(s) < steady_c_per_min
        h = out["heat"]
        if ambient_c is not None and h["die_c"] is not None and h["soc_w"]:
            out["apparent_r_c_per_w"] = (h["die_c"] - ambient_c) / h["soc_w"]
    return out
