"""Local web app. Listens on this Mac only and has no outside connections."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional
from urllib.parse import parse_qs, unquote, urlparse

from thermal.stack import AIRS, Stack, mac, model_in_use
from thermal.fit import FitError
from thermal.twin3d import EngineError, calibrate, gap_stack, view_model

from .battery import BatteryTracker
from .checkup import build_report, compare, twin_run
from .control import PROFILES
from .runner import BIN, ROOT, Config, Load, LineSource, TelemetryError, run_test
from .sensors import DieAggregator
from .storage import Store

log = logging.getLogger("thermal")
PAGE = ROOT / "ui" / "app.html"
TWIN_PAGE = ROOT / "ui" / "twin.html"
THREE_JS = ROOT / "ui" / "vendor" / "three.min.js"
LIVE_KEYS = ("t_s", "phase", "die_c", "hotspot_c", "battery_c", "soc_w", "system_w", "p_mhz", "thermal_pressure")


def page(boot: dict, template: Path = PAGE) -> str:
    # "<" is escaped so that a run label can never close the script tag.
    data = json.dumps(boot).replace("<", "\\u003c")
    return template.read_text(encoding="utf-8").replace("/*BOOT*/null", data, 1)


def twin_page(boot: dict) -> str:
    """The 3D view with its graphics library inside, so it works offline and as a single file."""
    model = boot.pop("model", None) or model_in_use()
    air, s = AIRS[model], AIRS[model].stack
    boot = {**boot, "mac": {"w": s.case_w_mm, "d": s.case_d_mm, "x": s.die_x_mm, "y": s.die_y_mm, "die": s.die_mm, "sw": s.sp_w_mm,
                            "sx": s.die_x_mm + s.sp_dx_mm, "model": model, "name": air.name, "layout": air.layout, "wh": air.battery_wh}}
    return page(boot, TWIN_PAGE).replace("/*THREE*/", THREE_JS.read_text(encoding="utf-8"), 1)


def report_html(report: dict) -> str:
    """One self-contained file that can be sent to someone else."""
    return page({"report": report})


class Monitor:
    """Live temperatures without a test. Runs only while someone is looking."""

    def __init__(self, idle_s: float = 10.0) -> None:
        self.idle_s, self.lock = idle_s, threading.Lock()
        self.source: Optional[LineSource] = None
        self.aggregate = DieAggregator()
        self.asked = 0.0

    def command(self) -> list:
        return [str(BIN / "thermal_sensors"), "--interval-ms", "1000"]

    def read(self) -> dict:
        with self.lock:
            self.asked = time.monotonic()
            if self.source is None or self.source.proc.poll() is not None:
                fresh = self.source is None
                self._close()
                self.source = LineSource(self.command())
                if fresh:
                    threading.Thread(target=self._watch, daemon=True).start()
            source = self.source
        if not source.ready.wait(8):
            raise TelemetryError("the temperature sensors gave no data")
        frame, _ = source.latest(5)
        if frame is None:
            raise TelemetryError("the temperature sensors stopped")
        t = self.aggregate(frame)
        return {"die_c": t.die_c, "hotspot_c": t.hotspot_c, "battery_c": t.battery_c, "system_w": frame.system_w}

    def _close(self) -> None:
        if self.source:
            self.source.stop()
            self.source = None

    def _watch(self) -> None:
        while True:
            time.sleep(min(1.0, self.idle_s))
            with self.lock:
                if self.source is None:
                    return
                if time.monotonic() - self.asked > self.idle_s:
                    return self._close()

    def close(self) -> None:
        with self.lock:
            self._close()


class Session:
    """The one test that may run at a time, plus finished reports."""

    def __init__(self, db: Path, machine: dict, demo: bool = False,
                 recorder: Callable[..., int] = run_test, config: type = Config) -> None:
        self.config = config
        self.monitor = Monitor()
        self.battery = BatteryTracker(lambda: Store(self.db), self.running)
        self.db, self.machine, self.demo, self.recorder = db, machine, demo, recorder
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.live: list = []
        self.info: dict = {"state": "idle"}
        self.reports: Dict[int, dict] = {}
        self.report_lock = threading.Lock()
        self.twins: Dict[int, dict] = {}
        self.twin_lock, self.live_lock = threading.Lock(), threading.Lock()

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, req: dict) -> None:
        try:
            profile = PROFILES[req.get("profile", "quick")]
            kind, label = req.get("load", "cpu"), str(req.get("label", "")).strip()[:80]
            if kind not in ("cpu", "gpu", "both"):
                raise KeyError(kind)
        except (KeyError, TypeError):
            raise TelemetryError("unknown test settings")
        if self.demo:
            raise TelemetryError("this is the demo, so it cannot run a real test")
        with self.lock:
            if self.running():
                raise TelemetryError("a test is already running")
            self.stop_event.clear()
            self.live = []
            self.info = {"state": "starting", "total_s": profile.total_s, "profile": vars(profile)}
            cfg = self.config(profile=profile, load=Load(kind), label=label or f"{str(req.get('profile', 'quick')).capitalize()} test",
                         notes={"machine": self.machine})
            self.thread = threading.Thread(target=self._work, args=(cfg,), daemon=True)
            self.thread.start()

    def _work(self, cfg: Config) -> None:
        store = Store(self.db)  # sqlite connections belong to one thread

        def on_sample(run_id: int, row: dict) -> None:
            self.info = {**self.info, "state": "running", "run_id": run_id}
            self.live.append({k: row.get(k) for k in LIVE_KEYS})
        log.info("test starting: %s", cfg)
        try:
            run_id = self.recorder(cfg, store, stop=self.stop_event, on_sample=on_sample)
            store.export_csv(run_id, self.db.parent)
            self.info = {"state": "done", "run_id": run_id}
            log.info("test %s finished", run_id)
        except Exception as exc:  # shown in the page; the recorder has already stopped the load
            self.info = {"state": "error", "error": str(exc), "cancelled": type(exc).__name__ == "Cancelled"}
            log.exception("test failed")
        finally:
            store.close()

    def stop(self) -> None:
        self.stop_event.set()

    def close(self) -> None:
        self.stop()
        if self.thread:
            self.thread.join(timeout=20)
        self.monitor.close()

    def status(self, since: int) -> dict:
        n = len(self.live)
        return {**self.info, "n": n, "samples": self.live[max(0, since):n]}

    def runs(self) -> list:
        store = Store(self.db)
        try:
            out = []
            for r in store.runs():
                cfg = json.loads(r["config_json"])
                out.append({"id": r["id"], "label": r["label"], "started_utc": r["started_utc"],
                            "status": r["status"], "n": r["n"], "simulated": bool(cfg.get("simulated"))})
            return out
        finally:
            store.close()

    def report(self, run_id: int) -> dict:
        with self.report_lock:  # a report takes a few seconds: never build the same one twice
            if run_id not in self.reports:
                store = Store(self.db)
                try:
                    rep = build_report(store, run_id)
                finally:
                    store.close()
                if rep["status"] == "running":
                    return rep
                self.reports[run_id] = rep
            return self.reports[run_id]


    def _kept(self, file: str, about: str, build: Callable[[], dict], stack: Optional[Stack] = None) -> dict:
        """Solving takes several seconds of full CPU, which would disturb a test. Solve once, keep it."""
        key = hashlib.sha256((repr(stack or mac()) + about).encode())
        for name in ("thermal/twin3d.py", "thermal/stack.py", "native/heat3d.cpp", "bin/heat3d"):
            path = ROOT / name
            key.update(path.read_bytes() if path.exists() else b"")
        cache = self.db.parent / file
        try:
            saved = json.loads(cache.read_text())
            if saved["key"] == key.hexdigest():
                return saved["models"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        models = build()
        part = cache.with_suffix(".part")
        part.write_text(json.dumps({"key": key.hexdigest(), "models": models}))
        part.replace(cache)
        return models

    def _textbook_models(self) -> dict:
        return self._kept("models.json", "", lambda: {"assumed": view_model(), "gap": view_model(stack=gap_stack())})

    def air_models(self, model: str) -> dict:
        """The textbook models of any MacBook Air, to look at from this Mac."""
        if model == model_in_use():
            return self.twin(0)
        if model not in AIRS:
            raise LookupError("there is no model for this Mac")
        s = AIRS[model].stack

        def build() -> dict:
            if self.running():
                raise TelemetryError("Solving another Mac would heat this one. Try again when the test is over.")
            return {"assumed": view_model(stack=s), "gap": view_model(stack=gap_stack(s))}
        with self.twin_lock:
            return self._kept(f"models_{model.replace(',', '_')}.json", "", build, s)

    def live_model(self) -> dict:
        """The model tuned to this Mac by its newest long test, for the live 3D view. Without one, "fitted" is None."""
        runs = [r for r in self.runs() if r["status"] == "complete" and not r["simulated"]]

        def build() -> dict:
            store = Store(self.db)
            try:
                for r in sorted(runs, key=lambda r: -r["id"]):
                    try:
                        fit = build_report(store, r["id"], materials=False)["fit"]
                    except (LookupError, FitError):
                        continue
                    cal = calibrate(fit)
                    if cal:
                        return {"fitted": view_model(cal), "room": fit["ambient"], "label": r["label"], "id": r["id"]}
            finally:
                store.close()
            return {"fitted": None}
        with self.live_lock:
            return self._kept("live_model.json", repr([(r["id"], r["started_utc"], r["n"]) for r in runs]), build)

    def battery_report(self) -> dict:
        if self.demo:
            return {"present": False}
        threading.Thread(target=self.refresh_battery, args=(600,), daemon=True).start()
        return self.battery.report()

    def refresh_battery(self, every_s: float = 0) -> None:
        try:
            self.battery.refresh(every_s)
        except Exception:
            log.exception("could not read the battery history")

    def track_battery(self) -> None:
        """While the app is open, save the battery history a few times a day."""
        while True:
            self.refresh_battery()
            time.sleep(6 * 3600)

    def warm_up(self) -> None:
        """Prepare the 3D view when the app opens, not in the middle of a test."""
        try:
            self.twin(0)
            self.live_model()
        except Exception:
            log.exception("could not prepare the 3D models")

    def twin(self, run_id: int) -> dict:
        """Run 0 is the model with assumed values. Other ids add that recording."""
        with self.twin_lock:
            if 0 not in self.twins:
                self.twins[0] = self._textbook_models()
            if run_id not in self.twins:
                rep = self.report(run_id)
                store = Store(self.db)
                try:
                    data = twin_run(store, run_id, rep, self.twins[0]["assumed"])
                finally:
                    store.close()
                if rep["status"] == "running":
                    return data
                self.twins[run_id] = data
            return self.twins[run_id]


def twin_html(session: Session, run_id: int) -> str:
    """A 3D view of one recording as a single file."""
    run = next(r for r in session.runs() if r["id"] == run_id)
    data = {**session.twin(0), **session.twin(run_id)}
    return twin_page({"data": data, "runs": [run]})


def make_server(session: Session, port: int = 0) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            pass

        def _send(self, code: int, body: bytes, kind: str, extra: Optional[dict] = None) -> None:
            self.send_response(code)
            for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                         "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", **(extra or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _allowed(self, need_token: bool) -> bool:
            # Other websites must not be able to read data here or start a stress test.
            host = self.headers.get("Host", "")
            port = self.server.server_address[1]
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return False
            return not need_token or secrets.compare_digest(self.headers.get("X-Token", ""), token)

        def _handle(self, method: str) -> None:
            url = urlparse(self.path)
            parts = [p for p in url.path.split("/") if p]
            if method == "GET" and not parts:
                if not self._allowed(False):
                    return self._json({"error": "forbidden"}, 403)
                embedded = "embedded" in parse_qs(url.query, keep_blank_values=True)
                boot = {"token": token, "embedded": embedded, "machine": session.machine, "demo": session.demo,
                        "profiles": {k: vars(p) for k, p in PROFILES.items()}}
                return self._send(200, page(boot).encode(), "text/html; charset=utf-8")
            if method == "GET" and parts == ["twin"]:
                if not self._allowed(False):
                    return self._json({"error": "forbidden"}, 403)
                embedded = "embedded" in parse_qs(url.query, keep_blank_values=True)
                boot = {"token": token, "embedded": embedded, "live": session.running(), "now": not session.demo,
                        "runs": session.runs(), "airs": [[k, a.name] for k, a in AIRS.items()], "here": model_in_use()}
                other = parse_qs(url.query).get("mac", [""])[0]
                if other in AIRS and other != model_in_use():  # a look at another Air: no live data and no recordings
                    boot.update(model=other, testing=boot["live"], live=False, now=False, runs=[])
                return self._send(200, twin_page(boot).encode(), "text/html; charset=utf-8")
            if not self._allowed(True):
                return self._json({"error": "forbidden"}, 403)
            try:
                if method == "GET" and parts[:2] == ["api", "status"] and len(parts) == 3:
                    return self._json(session.status(int(parts[2])))
                if method == "GET" and parts == ["api", "now"]:
                    return self._json({**session.monitor.read(), "testing": session.running()})
                if method == "GET" and parts == ["api", "battery"]:
                    return self._json(session.battery_report())
                if method == "GET" and parts == ["api", "runs"]:
                    return self._json(session.runs())
                if method == "GET" and parts[:2] == ["api", "run"] and len(parts) == 3:
                    return self._json(session.report(int(parts[2])))
                if method == "GET" and parts == ["api", "live_model"]:
                    return self._json(session.live_model())
                if method == "GET" and parts[:2] == ["api", "twin"] and len(parts) == 3:
                    return self._json(session.twin(int(parts[2])))
                if method == "GET" and parts[:2] == ["api", "air"] and len(parts) == 3:
                    return self._json(session.air_models(unquote(parts[2])))
                if method == "GET" and parts[:2] == ["api", "file"] and len(parts) == 3:
                    return self._send(200, report_html(session.report(int(parts[2]))).encode(), "text/html; charset=utf-8")
                if method == "GET" and parts[:2] == ["api", "compare"] and len(parts) == 4:
                    return self._json(compare(session.report(int(parts[2])), session.report(int(parts[3]))))
                if method == "POST" and parts == ["api", "start"]:
                    size = min(int(self.headers.get("Content-Length", 0)), 10000)
                    body = json.loads(self.rfile.read(size) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError
                    session.start(body)
                    return self._json({"ok": True})
                if method == "POST" and parts == ["api", "note"]:  # layout details from the Mac app, for the log
                    size = min(int(self.headers.get("Content-Length", 0)), 2000)
                    log.info("app: %s", str(json.loads(self.rfile.read(size)).get("text", ""))[:400])
                    return self._json({"ok": True})
                if method == "POST" and parts == ["api", "stop"]:
                    session.stop()
                    return self._json({"ok": True})
            except (TelemetryError, LookupError, EngineError) as exc:
                return self._json({"error": str(exc)}, 400)
            except (ValueError, AttributeError):
                return self._json({"error": "bad request"}, 400)
            self._json({"error": "not found"}, 404)

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.token = token  # for the Mac app, which starts this server
    return server


def serve(session: Session, port: int, keep_sudo: bool, open_browser: bool = True) -> None:
    server = make_server(session, port)
    done = threading.Event()

    def refresh_sudo() -> None:
        while not done.wait(60):
            subprocess.run(["sudo", "-n", "-v"], stderr=subprocess.DEVNULL)
    if keep_sudo:
        threading.Thread(target=refresh_sudo, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"Thermal Checkup is open at {url}\nKeep this window open. Press Ctrl-C to quit.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nClosing. Any running load is being stopped.")
    finally:
        done.set()
        session.close()
        server.server_close()
