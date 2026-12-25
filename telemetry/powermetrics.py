"""Parse the plist stream printed by `powermetrics -f plist`."""
from __future__ import annotations

import plistlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from xml.parsers.expat import ExpatError

_END = b"</plist>"


@dataclass
class PowerSample:
    window_s: Optional[float] = None  # power is an average over this window
    cpu_w: Optional[float] = None
    gpu_w: Optional[float] = None
    ane_w: Optional[float] = None
    soc_w: Optional[float] = None
    e_mhz: Optional[float] = None
    p_mhz: Optional[float] = None
    cpu_active: Optional[float] = None
    gpu_mhz: Optional[float] = None
    gpu_active: Optional[float] = None
    thermal_pressure: Optional[str] = None
    clusters: Dict[str, float] = field(default_factory=dict)


class StreamSplitter:
    """Cut the byte stream into complete plists, however the pipe chunks it."""

    def __init__(self) -> None:
        self._buf = b""

    def feed(self, chunk: bytes) -> List[bytes]:
        self._buf += chunk
        *done, self._buf = self._buf.split(_END)
        return [d.strip(b"\0 \r\n\t") + _END for d in done]


def _watts(proc: dict, name: str, window_s: Optional[float]) -> Optional[float]:
    if f"{name}_power" in proc:  # mW
        return proc[f"{name}_power"] / 1000.0
    if f"{name}_energy" in proc and window_s:  # mJ over the window
        return proc[f"{name}_energy"] / 1000.0 / window_s
    return None


def _mhz(value: Optional[float]) -> Optional[float]:
    # CPU clusters report Hz. The GPU field is also called freq_hz but holds MHz.
    if value is None:
        return None
    return value / 1e6 if value > 1e5 else float(value)


def _active(block: dict) -> Optional[float]:
    if "idle_ratio" not in block:
        return None
    return min(1.0, max(0.0, 1.0 - block["idle_ratio"]))


def parse_plist(data: bytes) -> PowerSample:
    """Raises ValueError if `data` is not a usable powermetrics plist."""
    try:
        root = plistlib.loads(data)
    except (plistlib.InvalidFileException, ExpatError, ValueError) as exc:
        raise ValueError(f"bad plist: {exc}") from exc
    if not isinstance(root, dict) or "processor" not in root:
        raise ValueError("plist has no 'processor' section")

    proc, gpu = root["processor"], root.get("gpu", {})
    s = PowerSample(window_s=root["elapsed_ns"] / 1e9 if root.get("elapsed_ns") else None)
    s.cpu_w = _watts(proc, "cpu", s.window_s)
    s.gpu_w = _watts(proc, "gpu", s.window_s)
    s.ane_w = _watts(proc, "ane", s.window_s)
    if "combined_power" in proc:
        s.soc_w = proc["combined_power"] / 1000.0
    elif s.cpu_w is not None and s.gpu_w is not None:
        s.soc_w = s.cpu_w + s.gpu_w + (s.ane_w or 0.0)

    core_active = []
    for cluster in proc.get("clusters", []):
        mhz = _mhz(cluster.get("freq_hz"))
        if mhz is not None:
            s.clusters[cluster.get("name", "?")] = round(mhz, 1)
        core_active += [a for a in map(_active, cluster.get("cpus", [])) if a is not None]
    # E = efficiency. Anything else is a fast cluster (its name varies by chip).
    e = [f for n, f in s.clusters.items() if n.upper().startswith("E")]
    p = [f for n, f in s.clusters.items() if not n.upper().startswith("E")]
    s.e_mhz, s.p_mhz = max(e, default=None), max(p, default=None)
    if core_active:
        s.cpu_active = sum(core_active) / len(core_active)
    s.gpu_mhz, s.gpu_active = _mhz(gpu.get("freq_hz")), _active(gpu)
    s.thermal_pressure = root.get("thermal_pressure")
    return s
