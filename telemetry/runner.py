"""Runs the processes and records one test."""
from __future__ import annotations

import datetime as dt
import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from .control import Limits, Profile, SafetyMonitor, Schedule
from .powermetrics import StreamSplitter, parse_plist
from .sensors import DieAggregator, DieTemps, SensorFrame
from .storage import Store

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"
STARTUP_TIMEOUT_S = 15.0


class TelemetryError(RuntimeError):
    pass


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


class LineSource:
    """Keeps the newest JSON line from thermal_sensors."""

    def __init__(self, cmd: Sequence[str]) -> None:
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        self._lock = threading.Lock()
        self._latest: Optional[SensorFrame] = None
        self._at = 0.0
        self.ready = threading.Event()
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            try:
                frame = SensorFrame.from_json(json.loads(line))
            except ValueError:
                continue
            with self._lock:
                self._latest, self._at = frame, time.monotonic()
            self.ready.set()

    def latest(self, max_age_s: float):
        """(frame, age). Stale frames are not returned, so old data is never logged as new."""
        with self._lock:
            frame, at = self._latest, self._at
        if frame is None:
            return None, None
        age = time.monotonic() - at
        return (frame if age <= max_age_s else None), age

    def stop(self) -> None:
        stop_process(self.proc)
        self._thread.join(timeout=2)
        if not self._thread.is_alive():
            self.proc.stdout.close()


class PowerSource:
    """Feeds parsed powermetrics samples into a queue. Puts None when the stream ends."""

    def __init__(self, cmd: Sequence[str]) -> None:
        self.stderr = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=self.stderr)
        self.queue: "queue.Queue" = queue.Queue()
        self.bad = 0
        self.bad_reason = ""
        self._stopping = False
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        splitter = StreamSplitter()
        fd = self.proc.stdout.fileno()
        while not self._stopping:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            for blob in splitter.feed(chunk):
                try:
                    self.queue.put((time.monotonic(), parse_plist(blob)))
                except ValueError as exc:
                    self.bad += 1
                    self.bad_reason = self.bad_reason or f"{exc}: {blob[:300]!r}"
        # Closing the pipe is how a root-owned powermetrics is stopped without root:
        # its next write fails and it exits.
        self.proc.stdout.close()
        self.queue.put(None)

    def error_text(self) -> str:
        self.stderr.seek(0)
        return self.stderr.read().decode("utf-8", "replace").strip()

    def stop(self) -> None:
        self._stopping = True
        try:
            self.proc.terminate()
        except PermissionError:
            pass  # root-owned: see _pump
        self._thread.join(timeout=5)
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass  # it also has a sample limit (-n)
        self.stderr.close()


def stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@dataclass
class Load:
    kind: str = "cpu"  # cpu, gpu or both
    threads: int = 4
    duty: float = 1.0

    def commands(self, seconds: float) -> List[List[str]]:
        base = ["--seconds", f"{seconds:.1f}", "--duty", str(self.duty)]
        out = []
        if self.kind in ("cpu", "both"):
            out.append([str(BIN / "cpu_stress"), *base, "--threads", str(self.threads)])
        if self.kind in ("gpu", "both"):
            out.append([str(BIN / "gpu_stress"), *base])
        return out


@dataclass
class Config:
    profile: Profile
    load: Load = field(default_factory=Load)
    limits: Limits = field(default_factory=Limits)
    interval_s: float = 1.0
    label: str = "run"
    ambient_c: Optional[float] = None
    die_source: str = "auto"
    exclude: List[str] = field(default_factory=list)
    notes: dict = field(default_factory=dict)

    def power_cmd(self) -> List[str]:
        n = int((self.profile.total_s + 60) / self.interval_s)
        return ["sudo", "-n", "/usr/bin/powermetrics", "-f", "plist",
                "-s", "cpu_power,gpu_power,thermal",
                "-i", str(int(self.interval_s * 1000)), "-n", str(n)]

    def power_error(self) -> str:
        """Extra detail when the power source fails."""
        return ""

    def cleanup(self) -> None:
        pass

    def sensor_cmd(self) -> List[str]:
        return [str(BIN / "thermal_sensors"), "--interval-ms", str(int(self.interval_s * 1000))]


class Stress:
    def __init__(self) -> None:
        self.procs: List[subprocess.Popen] = []

    def start(self, commands: Sequence[Sequence[str]]) -> None:
        for c in commands:
            self.procs.append(subprocess.Popen(c, stdout=subprocess.PIPE, text=True))

    def died(self) -> bool:
        return any(p.poll() is not None for p in self.procs)

    def stop(self) -> List[str]:
        """Stop everything and return each tool's result line."""
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        results = []
        for p in self.procs:
            stop_process(p)
            results.append(p.stdout.read().strip())
            p.stdout.close()
        self.procs = []
        return results


def run_test(cfg: Config, store: Store, say: Callable[[str], None] = print,
             stop: Optional[threading.Event] = None,
             on_sample: Optional[Callable[[int, dict], None]] = None) -> int:
    """Record one idle -> heat -> cool test. Returns the run id.

    `stop` ends the run early, like Ctrl-C. `on_sample` gets every stored row."""
    sched, safety = Schedule(cfg.profile), SafetyMonitor(cfg.limits)
    aggregate = DieAggregator(cfg.die_source, cfg.exclude)
    config = {"profile": asdict(cfg.profile), "load": asdict(cfg.load), "limits": asdict(cfg.limits),
              "interval_s": cfg.interval_s, "exclude": cfg.exclude, **cfg.notes}
    max_age = 3 * cfg.interval_s
    stall_s = max(cfg.limits.max_blind_s, 3 * cfg.interval_s)

    stress = Stress()
    sensors = power = None
    run_id = None
    status, t, seq, phase = "failed", 0.0, 0, "idle"

    def detail() -> str:
        return " ".join(filter(None, (power.error_text(), cfg.power_error(), power.bad_reason)))
    try:
        sensors = LineSource(cfg.sensor_cmd())
        if not sensors.ready.wait(STARTUP_TIMEOUT_S):
            raise TelemetryError("thermal_sensors gave no data")
        power = PowerSource(cfg.power_cmd())
        try:
            first = power.queue.get(timeout=STARTUP_TIMEOUT_S)
        except queue.Empty:
            first = None
        if first is None:
            raise TelemetryError("powermetrics gave no usable data. " + detail())
        if aggregate(sensors.latest(max_age)[0] or SensorFrame()).die_c is None:
            raise TelemetryError("no die temperature sensor found. Run `probe`.")

        # Both sources work, so the run can start.
        t0 = time.monotonic()
        run_id = store.start_run(cfg.label, utc_now(), cfg.ambient_c, config)
        store.add_event(run_id, 0.0, "phase", "idle")
        say(f"run {run_id}: idle for {cfg.profile.idle_s:.0f} s")

        def end_heat(reason: str) -> None:
            sched.trip(t)
            store.add_event(run_id, t, "safety_trip", reason)
            say(f"SAFETY: {reason}. Load off, now cooling.")

        while True:
            if stop is not None and stop.is_set():
                raise KeyboardInterrupt
            try:
                item = power.queue.get(timeout=stall_s)
            except queue.Empty:
                item = None
            now = time.monotonic()
            if item is None:
                raise TelemetryError("powermetrics stopped sending data. " + detail())
            arrived, ps = item
            t = max(0.0, arrived - t0)
            if arrived < t0:
                continue
            frame, age = sensors.latest(max_age)
            temps = aggregate(frame) if frame else DieTemps()

            new_phase = sched.phase(t)
            if new_phase == "heat":
                reason = safety.check(t, temps.hotspot_c, temps.battery_c, ps.thermal_pressure)
                if reason is None and stress.procs and stress.died():
                    reason = "a load generator stopped early"
                if reason:
                    end_heat(reason)
                    new_phase = sched.phase(t)
            if new_phase != phase:
                if phase == "heat":
                    for line in stress.stop():
                        store.add_event(run_id, t, "load_result", line)
                if new_phase == "heat":
                    # The generators also carry their own deadline.
                    stress.start(cfg.load.commands(cfg.profile.heat_s + 30))
                phase = new_phase
                store.add_event(run_id, t, "phase", phase)
                if phase == "done":
                    break
                say(f"run {run_id}: {phase} at t = {t:.0f} s")

            row = {k: v for k, v in asdict(ps).items() if k != "clusters"}
            row.update(asdict(temps), t_s=round(t, 3), utc=utc_now(), phase=phase,
                       system_w=frame.system_w if frame else None, sensor_age_s=age,
                       clusters_json=json.dumps(ps.clusters))
            store.add_sample(run_id, seq, row, frame.items() if frame else ())
            if on_sample:
                on_sample(run_id, row)
            if seq % 10 == 0:
                say("  " + format_row(row))
            seq += 1
        status = "complete"
    except KeyboardInterrupt:
        status = "aborted"
        say("Stopped by you. The load is off and the data so far is saved.")
    finally:
        stress.stop()  # always first
        if sensors:
            sensors.stop()
        if power:
            bad = power.bad
            power.stop()
            if run_id and bad:
                store.add_event(run_id, t, "bad_plists", str(bad))
        cfg.cleanup()
        if run_id:
            store.finish_run(run_id, status, aggregate.source)
    if run_id is None:
        raise TelemetryError("stopped before the first sample")
    return run_id


def format_row(r: dict) -> str:
    def f(key: str, unit: str, places: int = 1) -> str:
        v = r.get(key)
        return f"{'--' if v is None else format(v, f'.{places}f')} {unit}"
    return (f"t={r['t_s']:7.1f}s {r['phase']:4}  SoC {f('soc_w', 'W', 2):>8}  "
            f"system {f('system_w', 'W', 2):>8}  die {f('die_c', 'C')}  max {f('hotspot_c', 'C')}  "
            f"batt {f('battery_c', 'C')}  P {f('p_mhz', 'MHz', 0)}  {r.get('thermal_pressure') or '--'}")
