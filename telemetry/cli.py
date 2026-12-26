"""Command line: app, demo, doctor, probe, run, report, compare, twin, summary, export."""
from __future__ import annotations

import argparse
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from thermal.stack import AIRS, use_mac

from .analysis import summarize
from .app import Session, report_html, serve, twin_html
from .checkup import build_report, compare
from .control import PROFILES, Limits
from .runner import BIN, ROOT, Config, LineSource, Load, Stress, TelemetryError, run_test
from .demo import fill
from .sensors import DieAggregator
from .storage import Store

DB = ROOT / "data" / "telemetry.sqlite"


def sh(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def machine_info() -> dict:
    batt = sh("pmset", "-g", "batt")
    pct = re.search(r"(\d+)%", batt)
    low = re.search(r"lowpowermode\s+(\d)", sh("pmset", "-g"))
    return {"model": sh("sysctl", "-n", "hw.model"), "chip": sh("sysctl", "-n", "machdep.cpu.brand_string"),
            "cores": os.cpu_count(), "macos": platform.mac_ver()[0],
            "on_ac": "AC Power" in batt, "battery_pct": int(pct.group(1)) if pct else None,
            "low_power_mode": bool(low and low.group(1) == "1")}


def cmd_doctor(_args) -> int:
    ok = True

    def report(good: bool, text: str, required: bool = True) -> None:
        nonlocal ok
        ok &= good or not required
        print(("  ok    " if good else "  FAIL  " if required else "  warn  ") + text)

    info = machine_info()
    print(f"{info['model']}, {info['chip']}, macOS {info['macos']}")
    report(sys.platform == "darwin" and platform.machine() == "arm64", "Apple Silicon Mac")
    report(info["model"] in AIRS, f"MacBook Air this app has a model for: {AIRS[info['model']].name}" if info["model"] in AIRS
           else "not a MacBook Air this app has a model for, so the 3D view shows a 15-inch M5", required=False)
    report(sys.version_info >= (3, 9), f"Python {platform.python_version()} (needs 3.9+)")
    report(Path("/usr/bin/powermetrics").exists(), "powermetrics is installed")
    for name in ("thermal_sensors", "cpu_stress", "gpu_stress", "heat3d"):
        report((BIN / name).exists(), f"bin/{name} is built (run `make`)")
    if (BIN / "thermal_sensors").exists():
        src = LineSource([str(BIN / "thermal_sensors"), "--count", "1"])
        src.ready.wait(10)
        frame, _ = src.latest(60)
        src.stop()
        agg = DieAggregator()
        temps = agg(frame) if frame else None
        good = bool(temps and temps.die_c is not None)
        report(good, f"die temperature {temps.die_c:.1f} C from {temps.n_die} '{agg.source}' sensors"
               if good else "die temperature sensors")
        report(bool(frame and frame.system_w is not None), "system power (PSTR)", required=False)
        report(bool(temps and temps.battery_c is not None), "battery temperature", required=False)
    report(info["on_ac"], "on AC power", required=False)
    report((info["battery_pct"] or 0) >= 80, f"battery at {info['battery_pct']}% (want 80+)", required=False)
    report(not info["low_power_mode"], "Low Power Mode is off", required=False)
    print("Ready." if ok else "Fix the FAIL lines first.")
    return 0 if ok else 1


def cmd_probe(args) -> int:
    """Rank every sensor by how much it responds to a short CPU load."""
    src, stress = LineSource([str(BIN / "thermal_sensors"), "--interval-ms", "500"]), Stress()

    def average(seconds: float) -> dict:
        acc: dict = {}
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            time.sleep(0.5)
            frame, _ = src.latest(3)
            for s, n, c in (frame.items() if frame else ()):
                acc.setdefault((s, n), []).append(c)
        return {k: sum(v) / len(v) for k, v in acc.items()}

    try:
        if not src.ready.wait(10):
            raise TelemetryError("thermal_sensors gave no data")
        print("Measuring idle for 10 s...")
        cold = average(10)
        print("Loading the CPU for 20 s...")
        stress.start(Load(threads=args.threads).commands(25))
        average(15)
        hot = average(5)
    finally:
        stress.stop()
        src.stop()
    rows = sorted(((hot[k] - cold[k], k, cold[k], hot[k]) for k in hot if k in cold), reverse=True)
    print(f"{'source':7}{'sensor':34}{'idle C':>8}{'load C':>8}{'change':>8}")
    for d, (s, n), a, b in rows:
        print(f"{s:7}{n:34}{a:8.1f}{b:8.1f}{d:+8.1f}")
    print("\nDie sensors (Tp, Te, Tf, Tg, MTR, tdie) should be near the top. If one of them never moves,\n"
          "leave it out with: run --exclude NAME. Slow sensors near room temperature are\n"
          "candidates for the case. Tg sensors move less here because this load is CPU only.")
    return 0


def print_summary(store: Store, run_id: Optional[int]) -> None:
    run = store.run(run_id)
    s = summarize(store.samples(run["id"]), run["ambient_c"])
    print(f"\nRun {run['id']} '{run['label']}': {run['status']}, {s['samples']} samples, "
          f"die source {run['die_source']}")
    for name in ("idle", "heat"):
        if name in s:
            print(f"  end of {name}: " + ", ".join(
                f"{k} {v:.2f}" for k, v in s[name].items() if v is not None))
    if s.get("pressure_seen"):
        print("  thermal pressure while heating: " + ", ".join(s["pressure_seen"]))
    if s.get("die_slope_c_per_min") is not None:
        print(f"  die drift over the last 5 min of heating: {s['die_slope_c_per_min']:+.2f} C/min -> "
              + ("near steady state" if s["steady"] else "NOT steady yet"))
    if "apparent_r_c_per_w" in s:
        print(f"  (die - ambient) / SoC power = {s['apparent_r_c_per_w']:.2f} C/W. Rough check only: it is "
              "too low\n    before steady state, and it leaves out heat from the rest of the machine.")
    for e in store.events(run["id"]):
        if e["event"] != "phase":
            print(f"  {e['t_s']:.0f} s {e['event']}: {e['detail']}")


def preflight() -> dict:
    """Shared checks before anything that records. Returns the machine details."""
    if os.geteuid() == 0:
        raise TelemetryError("run this without sudo; it asks for your password when needed")
    for name in ("thermal_sensors", "cpu_stress", "gpu_stress"):
        if not (BIN / name).exists():
            raise TelemetryError(f"bin/{name} is missing. Run `make` first.")
    info = machine_info()
    if info["low_power_mode"]:
        print("warning: Low Power Mode is on, so clocks are limited")
    if not info["on_ac"] or (info["battery_pct"] or 0) < 80:
        print("warning: best on AC with a full battery; charging and discharging add heat")
    print("powermetrics needs admin rights. macOS may ask for your password now.")
    if subprocess.run(["sudo", "-v"]).returncode != 0:
        raise TelemetryError("sudo was refused")
    return info


def stay_awake() -> subprocess.Popen:
    return subprocess.Popen(["caffeinate", "-dims", "-w", str(os.getpid())])


def cmd_app(args) -> int:
    info = preflight()
    awake = stay_awake()
    try:
        serve(Session(args.db, info), args.port, keep_sudo=True)
    finally:
        awake.terminate()
    return 0


def cmd_desktop(args) -> int:
    """Started by the Mac app, not by hand."""
    from .desktop import serve_desktop
    return serve_desktop(args.db, machine_info())


def cmd_demo(args) -> int:
    db = ROOT / "data" / "demo.sqlite"
    store = Store(db)
    if not store.runs():
        print("Making two simulated runs...")
        fill(store)
    store.close()
    serve(Session(db, {"model": "Simulated Mac"}, demo=True), args.port, keep_sudo=False)
    return 0


def cmd_run(args) -> int:
    info = preflight()
    cfg = Config(profile=PROFILES[args.profile], load=Load(args.load, args.threads, args.duty),
                 limits=Limits(hotspot_c=args.max_die, battery_c=args.max_battery),
                 label=args.label or f"{args.profile}-{args.load}", ambient_c=args.ambient,
                 die_source=args.die_source, exclude=args.exclude, notes={"machine": info})
    awake = stay_awake()
    store = Store(args.db)
    try:
        run_id = run_test(cfg, store)
        a, b = store.export_csv(run_id, args.db.parent)
        print_summary(store, run_id)
        print(f"\nSQLite: {args.db}\nCSV:    {a}\n        {b}")
    finally:
        store.close()
        awake.terminate()
    return 0


def cmd_summary(args) -> int:
    store = Store(args.db)
    print_summary(store, args.run)
    store.close()
    return 0


def cmd_report(args) -> int:
    store = Store(args.db)
    rep = build_report(store, store.run(args.run)["id"])
    store.close()
    path = args.db.parent / f"report_{rep['id']:03d}.html"
    path.write_text(report_html(rep), encoding="utf-8")
    print(f"{rep['verdict']['title']}. {rep['verdict']['text']}")
    if rep["fit"]:
        f, lad = rep["fit"], rep["fit"]["ladder"]
        err = f["se"]["r_total"]
        print(f"R chip to room   {f['r_total']:.2f} C/W" + (f" +/- {err:.2f}" if err is not None else ""))
        print(f"  chip to case   {lad['r_chip_case']:.2f} C/W    C chip {lad['c_chip']:.0f} J/K")
        print(f"  case to room   {lad['r_case_room']:.2f} C/W    C case {lad['c_case']:.0f} J/K")
        print(f"Room temperature {f['ambient']:.1f} C ({'given' if f['ambient_known'] else 'estimated'})")
        print(f"Fit error {f['rmse']:.2f} C" + ("" if f["cooling_rmse"] is None
              else f", cooling predicted from heating to {f['cooling_rmse']:.2f} C"))
        if not f["case_resolved"]:
            print("The case values are NOT reliable: the heating phase was too short for them.")
    else:
        print(f"No model fit: {rep['fit_error']}")
    print(path)
    return 0


def cmd_compare(args) -> int:
    store = Store(args.db)
    c = compare(*(build_report(store, i, materials=False) for i in (args.before, args.after)))
    store.close()
    print(c["verdict"])
    for r in c["rows"]:
        print(f"  {r['label']:42}{r['before']:8.2f} ->{r['after']:8.2f} {r['unit']}")
    for n in c["notes"]:
        print("  note: " + n)
    return 0


def cmd_twin(args) -> int:
    """Print the Fusion 360 inputs for a run, and check Fusion's answers against the Mac."""
    store = Store(args.db)
    rep = build_report(store, store.run(args.run)["id"])
    store.close()
    t = rep["twin"]
    if not t:
        raise TelemetryError(f"this run has no model fit: {rep['fit_error']}")
    print("Fusion 360 inputs")
    print(f"  heat on the die           {t['power_w']:.2f} W")
    print(f"  heat spread over the case {t['other_w']:.2f} W")
    print(f"  ambient                   {t['ambient_c']:.1f} C")
    print(f"  convection on the case    {t['h']:.1f} W/m2K "
          + ("(from your fit)" if t["h_from_fit"] else "(default: this run was too short to fit it)"))
    print(f"\n{'steady state, C':30}{'die':>8}{'case max':>10}{'case mean':>11}")
    print(f"{'layer model':30}{t['die_c']:8.1f}{t['case_max_c']:10.1f}{t['case_mean_c']:11.1f}")
    print(f"{'your Mac (from the fit)':30}{t['fit_die_c']:8.1f}")
    if args.fusion_die is not None or args.fusion_case is not None:
        cells = [f"{v:8.1f}" if v is not None else " " * 8 for v in (args.fusion_die, args.fusion_case)]
        print(f"{'Fusion 360':30}{cells[0]}{cells[1]:>10}")
    if args.fusion_die is not None:
        print(f"\nFusion die minus your Mac: {args.fusion_die - t['fit_die_c']:+.1f} C")
    print(f"\n{'material swap':38}{'die C':>8}{'change':>8}")
    for m in t["materials"]:
        print(f"{m['name']:38}{m['die_c']:8.1f}{m['die_change_c']:+8.1f}")
    return 0


def cmd_twin3d(args) -> int:
    store = Store(args.db)
    run_id = store.run(args.run)["id"]
    store.close()
    path = args.db.parent / f"twin3d_{run_id:03d}.html"
    path.write_text(twin_html(Session(args.db, {}), run_id), encoding="utf-8")
    print(path)
    return 0


def cmd_export(args) -> int:
    store = Store(args.db)
    for p in store.export_csv(store.run(args.run)["id"], args.db.parent):
        print(p)
    store.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    def duty(s: str) -> float:
        v = float(s)
        if not 0 < v <= 1:
            raise argparse.ArgumentTypeError("must be above 0 and at most 1")
        return v

    p = argparse.ArgumentParser(prog="telemetry", description=__doc__)
    p.add_argument("--db", type=Path, default=DB)
    p.add_argument("--mac", choices=AIRS, metavar="MODEL", help="MacBook Air to model, such as Mac14,2 (default: this Mac)")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="check that this Mac is ready").set_defaults(fn=cmd_doctor)
    q = sub.add_parser("probe", help="see which sensors respond to load")
    q.add_argument("--threads", type=int, default=4)
    q.set_defaults(fn=cmd_probe)
    r = sub.add_parser("run", help="record an idle/heat/cool test")
    r.add_argument("--profile", choices=PROFILES, default="smoke")
    r.add_argument("--load", choices=("cpu", "gpu", "both"), default="cpu")
    r.add_argument("--threads", type=int, default=4)
    r.add_argument("--duty", type=duty, default=1.0)
    r.add_argument("--ambient", type=float, help="optional room temperature in C; longer tests can estimate it")
    r.add_argument("--label")
    r.add_argument("--max-die", type=float, default=Limits.hotspot_c)
    r.add_argument("--max-battery", type=float, default=Limits.battery_c)
    r.add_argument("--die-source", choices=("auto", "smc", "hid", "tdie"), default="auto")
    r.add_argument("--exclude", nargs="*", default=[], metavar="SENSOR")
    r.set_defaults(fn=cmd_run)
    for name, fn, text in (("app", cmd_app, "open the app"), ("demo", cmd_demo, "open the app with simulated data")):
        a = sub.add_parser(name, help=text)
        a.add_argument("--port", type=int, default=0)
        a.set_defaults(fn=fn)
    sub.add_parser("desktop", help="backend for the Mac app").set_defaults(fn=cmd_desktop)
    m = sub.add_parser("compare", help="compare two runs")
    m.add_argument("before", type=int)
    m.add_argument("after", type=int)
    m.set_defaults(fn=cmd_compare)
    w = sub.add_parser("twin", help="Fusion 360 inputs, layer model and material swaps")
    w.add_argument("--run", type=int)
    w.add_argument("--fusion-die", type=float, metavar="C")
    w.add_argument("--fusion-case", type=float, metavar="C")
    w.set_defaults(fn=cmd_twin)
    for name, fn in (("summary", cmd_summary), ("export", cmd_export), ("report", cmd_report), ("twin3d", cmd_twin3d)):
        c = sub.add_parser(name, help=f"{name} of a run (default: newest)")
        c.add_argument("--run", type=int)
        c.set_defaults(fn=fn)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    use_mac(args.mac or sh("sysctl", "-n", "hw.model"))
    try:
        return args.fn(args)
    except (TelemetryError, LookupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped")
        return 130
