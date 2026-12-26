"""SQLite storage and CSV export."""
from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path
from typing import Iterable, Optional, Tuple

SAMPLE_COLUMNS = {
    "t_s": "REAL NOT NULL",       # seconds since the run started (monotonic clock)
    "utc": "TEXT NOT NULL",
    "phase": "TEXT NOT NULL",
    "window_s": "REAL",           # powers and clocks are averages over this window
    "cpu_w": "REAL", "gpu_w": "REAL", "ane_w": "REAL",
    "soc_w": "REAL",              # CPU + GPU + ANE
    "system_w": "REAL",           # SMC key PSTR: whole machine
    "die_c": "REAL", "hotspot_c": "REAL", "cpu_c": "REAL", "gpu_c": "REAL",
    "battery_c": "REAL", "n_die": "INTEGER",
    "sensor_age_s": "REAL",
    "e_mhz": "REAL", "p_mhz": "REAL", "gpu_mhz": "REAL",
    "cpu_active": "REAL", "gpu_active": "REAL",
    "thermal_pressure": "TEXT",
    "clusters_json": "TEXT",
}

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, label TEXT NOT NULL, started_utc TEXT NOT NULL,
    status TEXT NOT NULL, ambient_c REAL, die_source TEXT, config_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS samples (
    run_id INTEGER NOT NULL REFERENCES runs(id), seq INTEGER NOT NULL,
    {", ".join(f"{k} {v}" for k, v in SAMPLE_COLUMNS.items())},
    PRIMARY KEY (run_id, seq));
CREATE TABLE IF NOT EXISTS sensor_readings (
    run_id INTEGER NOT NULL, seq INTEGER NOT NULL, source TEXT NOT NULL,
    name TEXT NOT NULL, celsius REAL NOT NULL,
    PRIMARY KEY (run_id, seq, source, name),
    FOREIGN KEY (run_id, seq) REFERENCES samples(run_id, seq)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
    run_id INTEGER NOT NULL REFERENCES runs(id), t_s REAL NOT NULL,
    event TEXT NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS battery_days (
    day TEXT PRIMARY KEY, cycles INTEGER, health INTEGER, used INTEGER);
"""


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    def save_battery_day(self, day: str, cycles: Optional[int] = None, health: Optional[int] = None,
                         used: Optional[int] = None) -> None:
        """New values replace old ones, but use never shrinks: macOS drops the start of its log first."""
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO battery_days (day) VALUES (?)", (day,))
            self.db.execute("UPDATE battery_days SET cycles = COALESCE(?, cycles), health = COALESCE(?, health), "
                            "used = CASE WHEN ? IS NULL THEN used ELSE MAX(COALESCE(used, 0), ?) END WHERE day = ?",
                            (cycles, health, used, used, day))

    def battery_days(self) -> list:
        return [dict(r) for r in self.db.execute("SELECT day, cycles, health, used FROM battery_days ORDER BY day")]

    def start_run(self, label: str, utc: str, ambient_c: Optional[float], config: dict) -> int:
        with self.db:
            cur = self.db.execute(
                "INSERT INTO runs (label, started_utc, status, ambient_c, config_json) "
                "VALUES (?, ?, 'running', ?, ?)", (label, utc, ambient_c, json.dumps(config)))
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, die_source: Optional[str]) -> None:
        with self.db:
            self.db.execute("UPDATE runs SET status = ?, die_source = ? WHERE id = ?",
                            (status, die_source, run_id))

    def add_event(self, run_id: int, t: float, event: str, detail: str = "") -> None:
        with self.db:
            self.db.execute("INSERT INTO events VALUES (?, ?, ?, ?)", (run_id, t, event, detail))

    def add_sample(self, run_id: int, seq: int, row: dict,
                   sensors: Iterable[Tuple[str, str, float]]) -> None:
        """One transaction per sample: a crash loses at most the sample in progress."""
        cols = list(SAMPLE_COLUMNS)
        marks = ", ".join("?" * (len(cols) + 2))
        with self.db:
            self.db.execute(f"INSERT INTO samples (run_id, seq, {', '.join(cols)}) VALUES ({marks})",
                            [run_id, seq] + [row.get(c) for c in cols])
            self.db.executemany("INSERT INTO sensor_readings VALUES (?, ?, ?, ?, ?)",
                                [(run_id, seq, s, n, c) for s, n, c in sensors])

    def run(self, run_id: Optional[int] = None) -> sqlite3.Row:
        """The given run, or the newest one."""
        sql = "SELECT * FROM runs " + ("WHERE id = ?" if run_id else "ORDER BY id DESC LIMIT 1")
        row = self.db.execute(sql, (run_id,) if run_id else ()).fetchone()
        if row is None:
            raise LookupError("no such run")
        return row

    def runs(self) -> list:
        return self.db.execute(
            "SELECT r.*, (SELECT COUNT(*) FROM samples s WHERE s.run_id = r.id) AS n "
            "FROM runs r ORDER BY id DESC").fetchall()

    def samples(self, run_id: int) -> list:
        return self.db.execute(
            "SELECT * FROM samples WHERE run_id = ? ORDER BY seq", (run_id,)).fetchall()

    def events(self, run_id: int) -> list:
        return self.db.execute(
            "SELECT * FROM events WHERE run_id = ? ORDER BY t_s", (run_id,)).fetchall()

    def export_csv(self, run_id: int, folder: Path) -> Tuple[Path, Path]:
        """samples = one row per second; sensors = every raw sensor, long format."""
        folder.mkdir(parents=True, exist_ok=True)
        jobs = (("samples", "SELECT * FROM samples WHERE run_id = ? ORDER BY seq"),
                ("sensors", "SELECT s.t_s, r.seq, r.source, r.name, r.celsius FROM sensor_readings r "
                            "JOIN samples s USING (run_id, seq) WHERE r.run_id = ? "
                            "ORDER BY r.seq, r.source, r.name"))
        paths = []
        for kind, sql in jobs:
            path = folder / f"run_{run_id:03d}_{kind}.csv"
            cur = self.db.execute(sql, (run_id,))
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow([d[0] for d in cur.description])
                w.writerows(tuple(r) for r in cur)
            paths.append(path)
        return paths[0], paths[1]
