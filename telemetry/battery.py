"""Battery health, charge cycles and use per day. Needs no password.

macOS keeps about a week of charge history. Each reading is saved per day, so the history grows for as
long as the app is opened now and then.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

RATED_CYCLES = 1000   # used only if the battery does not report its own rating
SETUP_MARK = Path("/var/db/.AppleSetupDone")
_CHARGE = re.compile(r"^(\d{4}-\d\d-\d\d) \d\d:\d\d:\d\d .*?Using (AC|Batt)\w* ?\(Charge: ?(\d+)", re.I)


def _output(*cmd: str) -> bytes:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30).stdout


def read_battery() -> Optional[dict]:
    """The battery right now, or None on a Mac without one."""
    try:
        found = plistlib.loads(_output("/usr/sbin/ioreg", "-rn", "AppleSmartBattery", "-a") or b"<plist><array/></plist>")
    except (plistlib.InvalidFileException, ValueError, OSError, subprocess.SubprocessError):
        return None
    if not found or found[0].get("CycleCount") is None:
        return None
    raw, more = found[0], found[0].get("BatteryData") or {}
    out = {"cycles": raw["CycleCount"], "rated": raw.get("DesignCycleCount9C") or RATED_CYCLES,
           "charge": raw.get("CurrentCapacity"), "charging": bool(raw.get("IsCharging")), "plugged_in": bool(raw.get("ExternalConnected")),
           "full_mah": more.get("FullChargeCapacity") or raw.get("AppleRawMaxCapacity"),
           "design_mah": more.get("DesignCapacity") or raw.get("DesignCapacity"), "health": None, "condition": None}
    try:   # the same figures as System Settings
        for part in json.loads(_output("/usr/sbin/system_profiler", "SPPowerDataType", "-json"))["SPPowerDataType"]:
            h = part.get("sppower_battery_health_info")
            if h:
                out["condition"] = {"Good": "Normal"}.get(h.get("sppower_battery_health"), h.get("sppower_battery_health"))
                out["health"] = int(h["sppower_battery_health_maximum_capacity"].rstrip("% "))
    except (KeyError, ValueError, AttributeError, OSError, subprocess.SubprocessError):
        pass
    return out


def daily_use(lines: Iterable[str]) -> Dict[str, int]:
    """Percent of a full charge used on battery each day, from the lines of `pmset -g log`."""
    used: Dict[str, int] = {}
    before: Optional[Tuple[bool, int]] = None
    for line in lines:
        m = _CHARGE.match(line)
        if not m:
            continue
        day, on_battery, charge = m[1], m[2].lower() == "batt", int(m[3])
        used.setdefault(day, 0)
        if before and charge < before[1] and (on_battery or before[0]):
            used[day] += before[1] - charge
        before = on_battery, charge
    if used:   # a day without a line inside the log was a day asleep
        d, end = date.fromisoformat(min(used)), date.fromisoformat(max(used))
        while d < end:
            used.setdefault(d.isoformat(), 0)
            d += timedelta(days=1)
    return used


def read_daily_use() -> Dict[str, int]:
    p = subprocess.Popen(["/usr/bin/pmset", "-g", "log"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace")
    with p:
        return daily_use(p.stdout)


def set_up_on() -> Optional[date]:
    try:
        s = os.stat(SETUP_MARK)
        return date.fromtimestamp(min(s.st_mtime, getattr(s, "st_birthtime", s.st_mtime)))
    except OSError:
        return None


def summary(now: dict, days: List[dict], since: Optional[date], today: Optional[date] = None) -> dict:
    """Averages from one reading and the saved days (oldest first)."""
    today = today or date.today()
    out = {"cycles_per_day": None, "since": None, "basis": None, "used_per_day": None, "used_days": 0, "years_left": None}
    counted = [d for d in days if d["cycles"] is not None]
    if counted and (today - date.fromisoformat(counted[0]["day"])).days >= 30:   # long enough to trust our own count
        start, first, out["basis"] = date.fromisoformat(counted[0]["day"]), counted[0]["cycles"], "tracked"
    elif since and since < today:
        start, first, out["basis"] = since, 0, "setup"
    else:
        start = first = None
    if start is not None and now["cycles"] >= first:
        out["since"], out["cycles_per_day"] = start.isoformat(), (now["cycles"] - first) / (today - start).days
    used = [d for d in days if d["used"] is not None]
    full = [d["used"] for d in used[1:] if d["day"] < today.isoformat()][-30:]   # the first day and today are not whole days
    if full:
        out["used_per_day"], out["used_days"] = sum(full) / len(full), len(full)
    if out["cycles_per_day"]:
        out["years_left"] = max(0, now["rated"] - now["cycles"]) / out["cycles_per_day"] / 365.25
    return out


class BatteryTracker:
    """Saves one row a day. Reading the log takes seconds, so it runs beside the page and never during a test."""

    def __init__(self, open_store, busy) -> None:
        self.open_store, self.busy = open_store, busy
        self.read_at = -1e9
        self.lock = threading.Lock()

    def _save(self, now: Optional[dict], used: Dict[str, int]) -> None:
        store = self.open_store()
        try:
            for day, percent in used.items():
                store.save_battery_day(day, used=percent)
            if now:
                store.save_battery_day(date.today().isoformat(), cycles=now["cycles"], health=now["health"])
        finally:
            store.close()

    def refresh(self, every_s: float = 0) -> None:
        if self.busy() or not self.lock.acquire(blocking=False):
            return
        try:
            if time.monotonic() - self.read_at < every_s:
                return
            now = read_battery()
            if now:
                self._save(now, read_daily_use())
            self.read_at = time.monotonic()
        finally:
            self.lock.release()

    def report(self) -> dict:
        now = read_battery()
        if not now:
            return {"present": False}
        self._save(now, {})
        store = self.open_store()
        try:
            days = store.battery_days()
        finally:
            store.close()
        return {"present": True, **now, **summary(now, days, set_up_on()), "days": days[-30:], "reading": self.read_at < 0 and not self.busy()}
