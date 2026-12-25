"""Test schedule and safety rules. Pure logic: no clocks, no processes."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Profile:
    idle_s: float
    heat_s: float
    cool_s: float

    @property
    def total_s(self) -> float:
        return self.idle_s + self.heat_s + self.cool_s


PROFILES = {
    "smoke": Profile(20, 30, 30),          # does everything work?
    "quick": Profile(60, 180, 240),        # die-level response
    "baseline": Profile(300, 1200, 1800),  # chassis response, 55 min
    "steady": Profile(300, 3600, 3600),    # near steady state, about 2 h
}


class Schedule:
    """idle -> heat -> cool -> done. A safety trip shortens heat; cooling keeps full length."""

    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        self.heat_end = profile.idle_s + profile.heat_s

    def phase(self, t: float) -> str:
        if t < self.profile.idle_s:
            return "idle"
        if t < self.heat_end:
            return "heat"
        return "cool" if t < self.heat_end + self.profile.cool_s else "done"

    def trip(self, t: float) -> None:
        self.heat_end = min(self.heat_end, t)


@dataclass(frozen=True)
class Limits:
    """Project choices, stricter than the Mac's own protection. Not Apple specifications."""
    hotspot_c: float = 105.0
    hotspot_hold_s: float = 10.0
    battery_c: float = 42.0
    max_blind_s: float = 5.0


class SafetyMonitor:
    BAD_PRESSURE = frozenset({"trapping", "sleeping"})

    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self._hot_since: Optional[float] = None
        self._last_seen: Optional[float] = None

    def check(self, t: float, hotspot_c: Optional[float], battery_c: Optional[float],
              pressure: Optional[str]) -> Optional[str]:
        """Return the reason to stop heating, or None."""
        lim = self.limits
        if self._last_seen is None:
            self._last_seen = t
        if hotspot_c is None:
            if t - self._last_seen > lim.max_blind_s:
                return f"no die temperature for {t - self._last_seen:.0f} s"
        else:
            self._last_seen = t
            if hotspot_c < lim.hotspot_c:
                self._hot_since = None
            elif self._hot_since is None:
                self._hot_since = t
            if self._hot_since is not None and t - self._hot_since >= lim.hotspot_hold_s:
                return f"hotspot {hotspot_c:.1f} C at or above {lim.hotspot_c:.0f} C"
        if battery_c is not None and battery_c >= lim.battery_c:
            return f"battery {battery_c:.1f} C at or above {lim.battery_c:.0f} C"
        if pressure and pressure.lower() in self.BAD_PRESSURE:
            return f"thermal pressure is {pressure}"
        return None
