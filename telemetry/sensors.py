"""Turn the raw sensor list into die, battery and case temperatures.

Apple does not document these sensors. The groups below follow the naming that
open-source monitors use. Run `probe` to check them on your own Mac.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

# (source, CPU name prefixes, GPU name prefixes), best source first
# M3 names its performance cores Tf0/Tf4 and its GPU Tf1/Tf2; the other chips use Tp and Tg.
_DIE_GROUPS = {
    "smc": ("smc", ("Tp", "Te", "Tf0", "Tf4"), ("Tg", "Tf1", "Tf2")),
    "hid": ("hid", ("pACC MTR Temp", "eACC MTR Temp"), ("GPU MTR Temp",)),
    "tdie": ("hid", ("PMU tdie", "PMU2 tdie"), ()),
}


@dataclass
class DieTemps:
    die_c: Optional[float] = None      # mean of all die sensors: use this for fitting
    hotspot_c: Optional[float] = None  # hottest die sensor: use this for safety
    cpu_c: Optional[float] = None
    gpu_c: Optional[float] = None
    battery_c: Optional[float] = None
    n_die: int = 0


@dataclass
class SensorFrame:
    hid: Dict[str, float] = field(default_factory=dict)
    smc: Dict[str, float] = field(default_factory=dict)
    system_w: Optional[float] = None

    @classmethod
    def from_json(cls, obj: dict) -> "SensorFrame":
        return cls(obj.get("hid") or {}, obj.get("smc") or {}, obj.get("system_w"))

    def items(self) -> Iterable[Tuple[str, str, float]]:
        for src, values in (("hid", self.hid), ("smc", self.smc)):
            for name, c in values.items():
                yield src, name, c


def _mean(v: List[float]) -> Optional[float]:
    return sum(v) / len(v) if v else None


class DieAggregator:
    """Picks one sensor family and keeps it, so a run never changes definition midway."""

    def __init__(self, source: str = "auto", exclude: Iterable[str] = ()) -> None:
        if source != "auto" and source not in _DIE_GROUPS:
            raise ValueError(f"unknown die source {source!r}")
        self.source = None if source == "auto" else source
        self.exclude = frozenset(exclude)

    def _pick(self, frame: SensorFrame, group: str) -> Tuple[List[float], List[float]]:
        attr, cpu, gpu = _DIE_GROUPS[group]
        values = {n: c for n, c in getattr(frame, attr).items() if n not in self.exclude}
        return ([c for n, c in values.items() if n.startswith(cpu)],
                [c for n, c in values.items() if gpu and n.startswith(gpu)])

    def __call__(self, frame: SensorFrame) -> DieTemps:
        if self.source is None:
            self.source = next((g for g in _DIE_GROUPS if self._pick(frame, g)[0]), None)
        out = DieTemps()
        if self.source:
            cpu, gpu = self._pick(frame, self.source)
            die = cpu + gpu
            out.cpu_c, out.gpu_c, out.die_c = _mean(cpu), _mean(gpu), _mean(die)
            out.hotspot_c, out.n_die = max(die, default=None), len(die)
        batt = [c for n, c in frame.hid.items() if "battery" in n.lower()] or \
               [c for n, c in frame.smc.items() if n.startswith("TB")]
        out.battery_c = max(batt, default=None)
        return out
