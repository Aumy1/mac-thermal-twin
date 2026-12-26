"""The 3D digital twin: builds the voxel Mac, runs the C++ solver, prepares data for the 3D view.

Layers, bottom to top: aluminium case, anisotropic graphite spreader, TIM, silicon die. Room air
takes heat from the bottom of the case. Dimensions and materials come from thermal/stack.py, so
the 2D check, the Fusion guide and this model all describe the same machine.
"""
from __future__ import annotations

import base64
import math
import struct
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .stack import AIR_GAP_H, Stack, mac

ENGINE = Path(__file__).resolve().parent.parent / "bin" / "heat3d"


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class Material:
    name: str
    kxy: float            # in-plane conductivity, W/mK
    kz: float             # through-plane conductivity, W/mK
    rho: float            # kg/m3
    cp: float             # J/kgK
    heat_input: int = -1  # 0 = chip power, 1 = rest of the Mac, -1 = none


@dataclass(frozen=True)
class Tim:
    name: str
    k: float
    t_mm: float
    rho: float
    cp: float


# Typical published values. Real products vary, and so does how well they are applied.
TIMS = {
    "paste": Tim("Standard paste", 5.0, 0.05, 2500, 1000),
    "graphene": Tim("Graphene pad", 25.0, 0.10, 2000, 750),
    "liquid": Tim("Liquid metal", 40.0, 0.03, 6440, 296),
}


@dataclass(frozen=True)
class Calibration:
    """Values taken from a recorded run. The defaults mean 'nothing fitted'."""
    h: Optional[float] = None          # case to air, W/m2K
    case_j_per_k: Optional[float] = None  # heat capacity of everything that warms with the case
    chip_j_per_k: Optional[float] = None  # chip, package and spreader together
    package_r: float = 0.0             # extra resistance between die and TIM, C/W


@dataclass
class Layer:
    name: str
    material: Material
    x: Tuple[float, float]  # mm
    y: Tuple[float, float]
    t_mm: float
    cells: int              # grid cells through the thickness
    joint_above: float = 0.0  # thermal resistance to the next layer, m2K/W


@dataclass
class Problem:
    layers: List[Layer]
    x: List[float]          # cell edges, mm
    y: List[float]
    z: List[float]
    h_bottom: float
    h_top: float = 0.0
    layer_of: List[int] = field(default_factory=list)  # layer index of each z cell

    def cells(self) -> List[int]:
        """Material index of every cell, in x, then y, then z order. -1 is empty."""
        mid = lambda e: [(a + b) / 2 for a, b in zip(e, e[1:])]  # noqa: E731
        xs, ys, out = mid(self.x), mid(self.y), []
        for li in self.layer_of:
            la = self.layers[li]
            for v in ys:
                in_y = la.y[0] < v < la.y[1]
                out += [li if in_y and la.x[0] < u < la.x[1] else -1 for u in xs]
        return out

    def text(self) -> str:
        d = lambda e: " ".join(repr((b - a) / 1000) for a, b in zip(e, e[1:]))  # noqa: E731
        joints = [self.layers[a].joint_above if a != b else 0.0 for a, b in zip(self.layer_of, self.layer_of[1:])]
        mats = [f"{m.kxy} {m.kz} {m.rho * m.cp} {m.heat_input}" for m in (la.material for la in self.layers)]
        return "\n".join([f"{len(self.x) - 1} {len(self.y) - 1} {len(self.z) - 1}", d(self.x), d(self.y), d(self.z),
                          " ".join(map(repr, joints)), str(len(mats)), *mats, f"{self.h_bottom} {self.h_top}",
                          " ".join(map(str, self.cells()))]) + "\n"


def graded(stops: Sequence[float], sizes: Sequence[float]) -> List[float]:
    """Edges that hit every stop exactly, with about sizes[i] mm cells between stops i and i+1."""
    out = [stops[0]]
    for a, b, s in zip(stops, stops[1:], sizes):
        n = max(1, round((b - a) / s))
        out += [a + (b - a) * i / n for i in range(1, n + 1)]
    return out


def make_problem(layers: List[Layer], x: List[float], y: List[float], h_bottom: float, h_top: float = 0.0) -> Problem:
    z, layer_of = [0.0], []
    for i, la in enumerate(layers):
        start = z[-1]
        z += [start + la.t_mm * (c + 1) / la.cells for c in range(la.cells)]
        layer_of += [i] * la.cells
    return Problem(layers, x, y, z, h_bottom, h_top, layer_of)


def build_mac(tim: str = "paste", stack: Optional[Stack] = None, cal: Calibration = Calibration(),
              refine: float = 1.0) -> Problem:
    s, t = stack or mac(), TIMS[tim]
    case = Material("Aluminium case", s.case_k, s.case_k, 2700, 896, 1)
    die = Material("Silicon die", s.die_k, s.die_k, 2330, 770, 0)
    graphite = Material(s.sp_name, s.sp_k, s.sp_kz, s.sp_rho, s.sp_cp)
    paste = Material(t.name, t.k, t.k, t.rho, t.cp)
    die_area = (s.die_mm / 1000) ** 2

    def joules(m: Material, w: float, d: float, h: float) -> float:
        return m.rho * m.cp * w * d * h * 1e-9
    if cal.case_j_per_k:  # the battery, keyboard and the rest of the body warm up with the case
        case = replace(case, cp=case.cp * max(1.0, cal.case_j_per_k / joules(case, s.case_w_mm, s.case_d_mm, s.case_t_mm)))
    if cal.chip_j_per_k:  # the package and board warm up with the die
        rest = joules(graphite, s.sp_w_mm, s.sp_d_mm, s.sp_t_mm)
        own = joules(die, s.die_mm, s.die_mm, s.die_t_mm)
        die = replace(die, cp=die.cp * max(1.0, (cal.chip_j_per_k - rest) / own))

    def span(c: float, w: float) -> Tuple[float, float]:
        return c - w / 2, c + w / 2
    dx, dy = span(s.die_x_mm, s.die_mm), span(s.die_y_mm, s.die_mm)
    gx, gy = span(s.die_x_mm + s.sp_dx_mm, s.sp_w_mm), span(s.die_y_mm + s.sp_dy_mm, s.sp_d_mm)
    layers = [
        Layer(case.name, case, (0, s.case_w_mm), (0, s.case_d_mm), s.case_t_mm, 2, 1 / s.contact_h),
        Layer(graphite.name, graphite, gx, gy, s.sp_t_mm, 2),
        Layer(paste.name, paste, dx, dy, t.t_mm, 1, cal.package_r * die_area),
        Layer(die.name, die, dx, dy, s.die_t_mm, 3),
    ]
    f = 1 / refine
    sizes = [8 * f, 4 * f, 2 * f, 4 * f, 8 * f]
    return make_problem(layers, graded([0, gx[0], dx[0], dx[1], gx[1], s.case_w_mm], sizes),
                        graded([0, gy[0], dy[0], dy[1], gy[1], s.case_d_mm], sizes), cal.h or s.h)


def call(problem: Problem, commands: str) -> List[str]:
    if not ENGINE.exists():
        raise EngineError("bin/heat3d is missing. Run `make` first.")
    r = subprocess.run([str(ENGINE)], input=problem.text() + commands, capture_output=True, text=True)
    if r.returncode:
        raise EngineError(r.stderr.strip() or "the 3D solver failed")
    return r.stdout.splitlines()


@dataclass
class Steady:
    lost_w: float
    rise: List[float]        # every cell, C above the room
    chip: float              # mean of the die
    case_max: float
    case_mean: float


def solve_steady(p: Problem, chip_w: float, other_w: float = 0.0) -> Steady:
    lost, cells = call(p, f"steady {chip_w} {other_w}\n")
    rise = [float(v) for v in cells.split()]
    layer = len(p.x) - 1, len(p.y) - 1
    n = layer[0] * layer[1]
    area = [(b - a) * (d - c) for c, d in zip(p.y, p.y[1:]) for a, b in zip(p.x, p.x[1:])]
    bottom = rise[:n]
    mat, top = p.cells(), len(p.layers) - 1
    vol = [w * (p.z[k + 1] - p.z[k]) for k in range(len(p.z) - 1) for w in area]
    chip = [(t, v) for t, v, m in zip(rise, vol, mat) if m == top]
    return Steady(float(lost), rise, sum(t * v for t, v in chip) / sum(v for _, v in chip),
                  max(bottom), sum(t * a for t, a in zip(bottom, area)) / sum(area))


def run_transient(p: Problem, steps: Sequence[Tuple[float, float, float]], start: float = 0.0,
                  fields: bool = False):
    """steps: (dt, chip W, other W). Returns [(chip rise, J lost, J stored)] and the last field."""
    out = call(p, f"init {start}\nrun {len(steps)}\n" + "".join(f"{a} {b} {c}\n" for a, b, c in steps)
               + ("field\n" if fields else ""))
    rows = [tuple(map(float, r.split())) for r in out[:len(steps)]]
    return rows, [float(v) for v in out[-1].split()] if fields else None


@dataclass
class Modes:
    rate: List[float]                  # 1/s
    drive: List[Tuple[float, float]]   # response of each mode to chip and other power
    shape: List[List[float]]           # rise of every filled cell per unit of each mode
    chip: List[float]                  # mean die rise per unit of each mode

    def simulate(self, steps: Sequence[Tuple[float, float, float]]) -> List[float]:
        a, out = [0.0] * len(self.rate), []
        for dt, u, v in steps:
            for i, (r, (bu, bv)) in enumerate(zip(self.rate, self.drive)):
                goal = (bu * u + bv * v) / r
                a[i] = goal + (a[i] - goal) * math.exp(-r * dt)
            out.append(sum(x * c for x, c in zip(a, self.chip)))
        return out


def reduce_model(p: Problem, modes: int = 12, t_end: float = 20000.0) -> Modes:
    out = call(p, f"reduce {modes} {t_end}\n")
    keep = [i for i, m in enumerate(p.cells()) if m >= 0]
    n, top = int(out[0].split()[1]), len(p.layers) - 1
    mat = p.cells()
    nxy = (len(p.x) - 1) * (len(p.y) - 1)
    area = [(b - a) * (d - c) for c, d in zip(p.y, p.y[1:]) for a, b in zip(p.x, p.x[1:])]
    die = [(i, area[i % nxy] * (p.z[i // nxy + 1] - p.z[i // nxy])) for i in keep if mat[i] == top]
    vol = sum(v for _, v in die)
    m = Modes([], [], [], [])
    for i in range(n):
        r, bu, bv = map(float, out[1 + 2 * i].split())
        phi = [float(v) for v in out[2 + 2 * i].split()]
        m.rate.append(r)
        m.drive.append((bu, bv))
        m.shape.append([phi[c] for c in keep])
        m.chip.append(sum(phi[c] * v for c, v in die) / vol)
    return m


def calibrate(fit: dict) -> Optional[Calibration]:
    """Turn the RC fit of a run into 3D model inputs. None if the run could not measure the case."""
    if not fit or not fit["case_resolved"]:
        return None
    s, lad = mac(), fit["ladder"]
    h = 1 / (lad["r_case_room"] * s.case_w_mm * s.case_d_mm * 1e-6)
    cal = Calibration(h, lad["c_case"], lad["c_chip"])
    gap = lad["r_chip_case"] + lad["r_case_room"] - solve_steady(build_mac(cal=cal), 1.0).chip
    return replace(cal, package_r=max(0.0, gap))


def _pack(values: Sequence[float]) -> dict:
    """16-bit integers: far finer than anything visible, and a tenth of the size of JSON."""
    top = max(abs(v) for v in values) or 1.0
    raw = struct.pack(f"<{len(values)}h", *(round(v / top * 32767) for v in values))
    return {"scale": top / 32767, "data": base64.b64encode(raw).decode()}


def gap_stack(stack: Optional[Stack] = None) -> Stack:
    """A stock-like Air: the spreader does not touch the bottom lid. The real machine also loses
    heat through the keyboard side, which this leaves out, so the result reads too hot."""
    return replace(stack or mac(), contact_h=AIR_GAP_H)


def view_model(cal: Calibration = Calibration(), stack: Optional[Stack] = None) -> dict:
    """Everything the browser needs to simulate and draw the twin, for all three TIMs."""
    out: Dict[str, object] = {"tims": {}}
    problems = {k: build_mac(k, stack, cal) for k in TIMS}
    with ThreadPoolExecutor() as pool:  # one solver process per material
        reduced = dict(zip(problems, pool.map(reduce_model, problems.values())))
    for key, tim in TIMS.items():
        p, m = problems[key], reduced[key]
        out["tims"][key] = {"name": tim.name, "k": tim.k, "t_mm": tim.t_mm, "rate": m.rate, "drive": m.drive,
                            "chip": m.chip, "shape": [_pack(v) for v in m.shape]}
        if key == "paste":
            out["x"], out["y"] = p.x, p.y
            out["layers"] = [{"name": la.name, "x": la.x, "y": la.y, "t_mm": la.t_mm, "cells": la.cells,
                              "kxy": la.material.kxy, "kz": la.material.kz} for la in p.layers]
            out["h"] = p.h_bottom
    out["package_r"] = cal.package_r
    return out
