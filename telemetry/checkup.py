"""Turn a recorded run into a plain-language report, and compare two runs."""
from __future__ import annotations

import json
import math
from dataclasses import asdict, replace
from typing import List, Optional, Sequence

from thermal.fit import Fit, FitError, fit_run, system_power_is_heat
from thermal.twin3d import calibrate, view_model
from thermal.stack import compare_materials, h_from_fit, mac, solve_stack

from .analysis import mean, summarize
from .storage import Store

SERIES = ("t_s", "die_c", "hotspot_c", "battery_c", "soc_w", "system_w", "p_mhz", "e_mhz", "gpu_mhz")
REPEATABILITY = 0.05  # assumed run-to-run spread; measure yours by running the same test twice


def throttling(rows: Sequence, key: str) -> Optional[dict]:
    """How much of its early speed the chip still had at the end of heating."""
    heat = [r for r in rows if r["phase"] == "heat" and r[key] is not None][2:]  # skip the switch-on
    if len(heat) < 30:
        return None
    w = 10
    roll = [(heat[i]["t_s"], sum(r[key] for r in heat[i - w:i]) / w) for i in range(w, len(heat) + 1)
            if i < len(heat)]
    start = heat[0]["t_s"]
    peak = max(v for t, v in roll if t <= start + 60)
    if peak <= 0:
        return None
    end = mean([r for r in heat if r["t_s"] > heat[-1]["t_s"] - 60], key)
    low = [t for t, v in roll if v < 0.95 * peak]
    return {"peak": peak, "end": end, "held": end / peak,
            "slowed_after_s": low[0] - start if low and end < 0.95 * peak else None}


def verdict(status: str, trips: List[str], thr: Optional[dict]) -> dict:
    if status == "aborted":
        return {"level": "warning", "title": "Test stopped early", "text": "The results below cover only part of a test."}
    if status in ("failed", "running"):
        return {"level": "warning", "title": "Test did not finish", "text": "Run it again for a full result."}
    if trips:
        return {"level": "serious", "title": "Safety limit reached", "text": trips[0] + ". The load was turned off."}
    if thr is None:
        return {"level": "warning", "title": "Test too short", "text": "There was not enough heating data."}
    pct = f"{100 * min(1.0, thr['held']):.0f}%"
    after = thr["slowed_after_s"]
    when = "" if after is None else f" It began to slow after {after / 60:.1f} min." if after >= 60 \
        else f" It began to slow after {after:.0f} s."
    if thr["held"] >= 0.95:
        return {"level": "good", "title": "Held its speed", "text": f"It ended at {pct} of its early speed."}
    title = "Slowed down a little" if thr["held"] >= 0.8 else "Slowed down a lot"
    return {"level": "warning" if thr["held"] >= 0.8 else "serious", "title": title,
            "text": f"It ended at {pct} of its early speed.{when} Some slowing is by design in a Mac with no fan."}


def fit_dict(f: Fit) -> dict:
    d = asdict(f)
    d["r_total"] = f.r_total
    d["ladder"] = f.ladder()
    d["se"] = {k: (v if math.isfinite(v) else None) for k, v in f.se.items()}
    d["cooling_rmse"] = f.cooling_rmse
    return d


def twin(fit: Fit, soc_w: float, case_w: float, materials: bool = True) -> dict:
    """Layered-stack prediction at the power from the end of heating, once everything has settled."""
    base = mac()
    if fit.case_resolved:
        base = replace(base, h=h_from_fit(fit.r_case))
    other = max(0.0, case_w - soc_w)
    r = solve_stack(base, soc_w, fit.ambient, other)
    return {"power_w": soc_w, "other_w": other, "ambient_c": fit.ambient, "h": base.h,
            "h_from_fit": fit.case_resolved, "die_c": r.die_c, "case_max_c": r.case_max_c,
            "case_mean_c": r.case_mean_c,
            "fit_die_c": fit.ambient + fit.r_chip * soc_w + fit.r_case * case_w,
            "map": [[round(v, 2) for v in row] for row in r.case_map], "stack": asdict(base),
            "materials": compare_materials(base, soc_w, fit.ambient, other) if materials else []}


def build_report(store: Store, run_id: int, materials: bool = True) -> dict:
    run = store.run(run_id)
    rows, config = store.samples(run["id"]), json.loads(run["config_json"])
    kind = config.get("load", {}).get("kind", "cpu")
    speed_key = "gpu_mhz" if kind == "gpu" else "p_mhz"
    thr = throttling(rows, speed_key)
    events = [dict(e) for e in store.events(run["id"])]
    trips = [e["detail"] for e in events if e["event"] == "safety_trip"]
    out = {"id": run["id"], "label": run["label"], "started_utc": run["started_utc"],
           "status": run["status"], "simulated": bool(config.get("simulated")),
           "machine": config.get("machine", {}), "load": config.get("load", {}),
           "profile": config.get("profile", {}), "speed_key": speed_key, "throttling": thr,
           "verdict": verdict(run["status"], trips, thr), "summary": summarize(rows, run["ambient_c"]),
           "system_power_used": system_power_is_heat(rows), "fit": None, "fit_error": None, "twin": None}
    model = {}
    try:
        fit, series, curve = fit_run(rows, run["ambient_c"])
        model = dict(zip(series.t, curve))
        out["fit"] = fit_dict(fit)
        end = [r for r in rows if r["phase"] == "heat"]
        end = [r for r in end if r["t_s"] > end[-1]["t_s"] - 60]
        soc = mean(end, "soc_w")
        out["twin"] = twin(fit, soc, mean(end, "system_w") if fit.case_input == "system_w" else soc, materials)
    except FitError as exc:
        out["fit_error"] = str(exc)
    stride = max(1, len(rows) // 700)
    pts = rows[::stride]
    out["series"] = {k: [None if r[k] is None else round(r[k], 3) for r in pts] for k in SERIES}
    out["series"]["model_c"] = [round(model[r["t_s"]], 3) if r["t_s"] in model else None for r in pts]
    out["phases"], last = [], None
    for r in rows:
        if r["phase"] != last:
            last = r["phase"]
            out["phases"].append({"phase": last, "from": r["t_s"], "to": r["t_s"]})
        out["phases"][-1]["to"] = r["t_s"]
    return out


def twin_run(store: Store, run_id: int, report: dict, assumed: dict) -> dict:
    """A recording and, if the run was long enough, a 3D model tuned to it."""
    rows = [r for r in store.samples(run_id) if r["soc_w"] is not None and r["die_c"] is not None]
    if len(rows) < 2:
        raise LookupError("this test has too little data for the 3D view")
    has_system = system_power_is_heat(rows)
    other = [max(0.0, (r["system_w"] or 0.0) - r["soc_w"]) if has_system else 0.0 for r in rows]
    cal = calibrate(report["fit"])
    if report["fit"] and report["fit"]["case_resolved"]:
        room = report["fit"]["ambient"]
    else:  # no reliable estimate: choose the room that makes the first readings agree
        t, idle = assumed["tims"]["paste"], [i for i, r in enumerate(rows) if r["phase"] == "idle"][:30] or [0]
        u, v, die = (sum(x[i] for i in idle) / len(idle) for x in ([r["soc_w"] for r in rows], other, [r["die_c"] for r in rows]))
        room = die - sum(c * (a * u + b * v) / k for c, (a, b), k in zip(t["chip"], t["drive"], t["rate"]))
    return {"fitted": view_model(cal) if cal else None,
            "run": {"t": [r["t_s"] for r in rows], "phase": [r["phase"] for r in rows], "room": room,
                    "soc": [round(r["soc_w"], 3) for r in rows], "other": [round(v, 3) for v in other],
                    "die": [round(r["die_c"], 2) for r in rows], "simulated": report["simulated"]}}


def compare(a: dict, b: dict) -> dict:
    """Did cooling change from run a (before) to run b (after)?"""
    notes = []
    if a["load"] != b["load"] or a["profile"] != b["profile"]:
        notes.append("The two tests used different settings, so treat this with care.")
    if a["machine"].get("model") != b["machine"].get("model"):
        notes.append("These runs are from different Mac models.")
    if a["status"] != "complete" or b["status"] != "complete":
        notes.append("At least one test did not finish normally.")
    if a["simulated"] or b["simulated"]:
        notes.append("At least one run is simulated.")
    fa, fb = a["fit"], b["fit"]
    if not fa or not fb:
        return {"verdict": "Cannot compare", "level": "warning", "rows": [], "notes": notes + ["A run has no usable model fit."]}
    if fa["case_input"] != fb["case_input"]:
        notes.append("One run lacks whole-machine power, so the case values are not equivalent.")
    whole = fa["case_resolved"] and fb["case_resolved"] and fa["case_input"] == fb["case_input"]
    key, name = ("r_total", "chip to room") if whole else ("r_chip", "chip to case")
    if not whole:
        notes.append("Only the chip-to-case part can be compared. For the whole path, run the baseline or steady test twice.")
    change = fb[key] - fa[key]
    se = [f["se"][key] if f["se"][key] is not None else math.inf for f in (fa, fb)]
    margin = max(2 * math.hypot(*se), REPEATABILITY * fa[key])
    if abs(change) <= margin:
        text, level = "No clear change in cooling", "neutral"
    elif change < 0:
        text, level = "Cooling got better", "good"
    else:
        text, level = "Cooling got worse", "serious"

    def row(label, unit, places, get):
        va, vb = get(a), get(b)
        return None if va is None or vb is None else \
            {"label": label, "unit": unit, "places": places, "before": va, "after": vb, "change": vb - va}
    rows = [row(f"Thermal resistance, {name}", "°C/W", 2, lambda r: r["fit"][key]),
            row("Speed held", "%", 0, lambda r: r["throttling"] and 100 * r["throttling"]["held"]),
            row("SoC power at the end", "W", 1, lambda r: r["summary"].get("heat", {}).get("soc_w")),
            row("Chip temperature at the end", "°C", 1, lambda r: r["summary"].get("heat", {}).get("die_c"))]
    return {"verdict": text, "level": level, "metric": name, "change": change, "margin": margin,
            "percent": 100 * change / fa[key], "rows": [r for r in rows if r], "notes": notes}
