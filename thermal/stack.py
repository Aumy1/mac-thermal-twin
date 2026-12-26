"""Steady heat spreading: die -> TIM -> spreader -> aluminium case -> air.

Two thin sheets (spreader and case) on one grid, coupled through a contact layer. The die and TIM
are one-dimensional, because heat goes straight through them. This is a fast check for the Fusion
model and draws the heat map in the app. The geometry is a simplified MacBook Air, not Apple's.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import List, Optional


@dataclass(frozen=True)
class Stack:
    # 15-inch MacBook Air (M5): Apple's published footprint. Lines marked (a) are assumptions.
    # x runs from the left edge and y from the front edge, seen from above.
    case_w_mm: float = 340.4
    case_d_mm: float = 237.6
    case_t_mm: float = 1.0       # (a)
    case_k: float = 167.0        # aluminium 6061-T6
    die_mm: float = 12.6         # square of about 159 mm2. Published M5 die measurements run from 154 to 159
    die_t_mm: float = 0.7        # (a)
    die_k: float = 110.0         # silicon near 80 C
    die_x_mm: float = 162.0      # (a) between the four screw posts beside the chip in teardown photos
    die_y_mm: float = 179.0      # (a)
    tim_t_mm: float = 0.05       # (a)
    tim_k: float = 5.0           # good paste
    sp_name: str = "Graphite spreader"
    sp_w_mm: float = 130.2       # (a)
    sp_d_mm: float = 79.8        # (a)
    sp_t_mm: float = 0.1         # (a)
    sp_k: float = 1500.0         # pyrolytic graphite, in plane
    sp_kz: float = 10.0          # and through its thickness
    sp_rho: float = 1900.0
    sp_cp: float = 750.0
    sp_dx_mm: float = 0.0        # centre of the spreader, measured from the centre of the die
    sp_dy_mm: float = 0.0
    contact_h: float = 6000.0    # (a) spreader to case, W/m2K: about 50 um of adhesive
    h: float = 12.0              # case to air, W/m2K; replaced by the value from your fit


@dataclass(frozen=True)
class Air:
    """One MacBook Air. Outside sizes, screen and battery are from Apple's tech specs pages."""
    chip: str
    inches: int
    year: int
    die_mm2: float               # from die photos. Apple does not publish it
    die_known: bool              # False: published values disagree, so this is an estimate
    battery_wh: float
    height_mm: float
    layout: str                  # board, battery and speaker layout, from teardown photos
    stack: Stack

    @property
    def name(self) -> str:
        return f"{self.inches}-inch {self.chip} ({self.year})"


_13 = Stack(case_w_mm=304.1, case_d_mm=215.0, die_x_mm=143.0, die_y_mm=159.0)
# The M1 Air is a wedge with an aluminium plate over the chip instead of graphite. Plate thickness is assumed.
_M1 = replace(_13, case_d_mm=212.4, die_mm=10.9, die_x_mm=161.0, die_y_mm=170.0, sp_name="Aluminium plate", sp_w_mm=146.0,
              sp_d_mm=42.0, sp_t_mm=0.8, sp_k=167.0, sp_kz=167.0, sp_rho=2700.0, sp_cp=896.0, sp_dx_mm=44.0, sp_dy_mm=4.0)

# hw.model: the Air. Model numbers are from support.apple.com/102869
AIRS = {
    "MacBookAir10,1": Air("M1", 13, 2020, 119, True, 49.9, 16.1, "m1", _M1),
    "Mac14,2": Air("M2", 13, 2022, 155, False, 52.6, 11.3, "13", replace(_13, die_mm=12.45)),
    "Mac14,15": Air("M2", 15, 2023, 155, False, 66.5, 11.5, "15", Stack(die_mm=12.45)),
    "Mac15,12": Air("M3", 13, 2024, 146, False, 52.6, 11.3, "13", replace(_13, die_mm=12.1)),
    "Mac15,13": Air("M3", 15, 2024, 146, False, 66.5, 11.5, "15", Stack(die_mm=12.1)),
    "Mac16,12": Air("M4", 13, 2025, 169, True, 53.8, 11.3, "13", replace(_13, die_mm=13.0)),
    "Mac16,13": Air("M4", 15, 2025, 169, True, 66.5, 11.5, "15", Stack(die_mm=13.0)),
    "Mac17,3": Air("M5", 13, 2026, 159, True, 53.8, 11.3, "13", _13),
    "Mac17,4": Air("M5", 15, 2026, 159, True, 66.5, 11.5, "15", Stack()),
}
DEFAULT = "Mac17,4"              # the one this project was tested on
_model = DEFAULT


def use_mac(model: str) -> str:
    """Choose the Air to model. Any other Mac gets the default. Returns the one in use."""
    global _model
    _model = model if model in AIRS else DEFAULT
    return _model


def model_in_use() -> str:
    return _model


def mac() -> Stack:
    """The MacBook Air in use."""
    return AIRS[_model].stack


# Still air between spreader and bottom lid: 0.026 W/mK over about 1.25 mm
AIR_GAP_H = 0.026 / 0.00125

VARIANTS = {
    "Standard paste, graphite spreader": {},
    "Graphene pad as TIM": {"tim_k": 25.0, "tim_t_mm": 0.1},
    "Liquid metal as TIM": {"tim_k": 40.0, "tim_t_mm": 0.03},
    "Copper spreader, 0.1 mm": {"sp_k": 390.0},
    "Copper spreader, 0.5 mm": {"sp_k": 390.0, "sp_t_mm": 0.5},
    "Double-thickness graphite": {"sp_t_mm": 0.2},
    "No spreader (bare case)": {"sp_t_mm": 1e-6, "sp_k": 0.001},
}
VARIANTS_PLATE = {
    "Standard paste, aluminium plate": {},
    **{k: VARIANTS[k] for k in ("Graphene pad as TIM", "Liquid metal as TIM")},
    "Copper plate, same thickness": {"sp_k": 390.0},
    "Graphite sheet, 0.1 mm": {"sp_k": 1500.0, "sp_t_mm": 0.1},
    "Double-thickness plate": {"sp_t_mm": 1.6},
    "No spreader (bare case)": VARIANTS["No spreader (bare case)"],
}


@dataclass
class Result:
    die_c: float
    case_max_c: float
    case_mean_c: float
    case_map: List[List[float]]
    r_die_stack: float  # die + TIM, C/W


def solve_stack(s: Stack, power: float, ambient: float, spread_power: float = 0.0,
                cell_mm: Optional[float] = None, tol: float = 1e-5) -> Result:
    """`power` enters through the die. `spread_power` (display, memory...) warms the case evenly."""
    cell_mm = cell_mm or s.die_mm / 3
    across = round(s.die_mm / cell_mm)

    def snap(c: float) -> float:  # put the die on whole cells: at most half a cell away
        return (math.floor(c / cell_mm) + .5) * cell_mm if across % 2 else round(c / cell_mm) * cell_mm
    cx, cy = snap(s.die_x_mm), snap(s.die_y_mm)
    d = cell_mm / 1000
    nx, ny = round(s.case_w_mm / cell_mm), round(s.case_d_mm / cell_mm)
    n = nx * ny
    a = d * d

    def block(cx: float, cy: float, w: float, h: float) -> List[int]:
        return [j * nx + i for j in range(ny) for i in range(nx)
                if abs((i + .5) * cell_mm - cx) < w / 2 and abs((j + .5) * cell_mm - cy) < h / 2]
    die = block(cx, cy, s.die_mm, s.die_mm)
    in_sp = [False] * n
    for c in block(cx + s.sp_dx_mm, cy + s.sp_dy_mm, s.sp_w_mm, s.sp_d_mm):
        in_sp[c] = True
    if abs(len(die) * cell_mm ** 2 / s.die_mm ** 2 - 1) > 0.01:
        raise ValueError("die edges must line up with the grid")
    if not all(in_sp[c] for c in die):
        raise ValueError("the die must sit on the spreader")

    g_case, g_sp = s.case_k * s.case_t_mm / 1000, s.sp_k * s.sp_t_mm / 1000  # sheet conductances
    g_con, g_air = s.contact_h * a, s.h * s.case_w_mm * s.case_d_mm * 1e-6 / n  # exact outer area
    q_die, q_case = power / len(die), spread_power / n
    src = [0.0] * n
    for c in die:
        src[c] = q_die

    nb: List[List[int]] = []
    for c in range(n):
        i, j = c % nx, c // nx
        nb.append([k for k, ok in ((c - 1, i > 0), (c + 1, i < nx - 1), (c - nx, j > 0),
                                   (c + nx, j < ny - 1)) if ok])
    nb_sp = [[k for k in nb[c] if in_sp[k]] if in_sp[c] else [] for c in range(n)]
    area = s.case_w_mm * s.case_d_mm * 1e-6
    mean = (power + spread_power) / (s.h * area)
    tc, ts = [mean] * n, [mean] * n   # rise above ambient
    w = 1.93
    dc = [g_case * len(nb[c]) + g_air + (g_con if in_sp[c] else 0) for c in range(n)]
    ds = [g_sp * len(nb_sp[c]) + g_con for c in range(n)]
    sp_cells = [c for c in range(n) if in_sp[c]]
    for it in range(20000):
        worst = 0.0
        for c in sp_cells:
            x = ts[c]
            e = w * ((g_sp * sum([ts[k] for k in nb_sp[c]]) + g_con * tc[c] + src[c]) / ds[c] - x)
            ts[c] = x + e
            if e > worst or -e > worst:
                worst = abs(e)
        for c in range(n):
            x = tc[c]
            q = g_case * sum([tc[k] for k in nb[c]]) + q_case
            if in_sp[c]:
                q += g_con * ts[c]
            e = w * (q / dc[c] - x)
            tc[c] = x + e
            if e > worst or -e > worst:
                worst = abs(e)
        if worst < tol:
            break
    else:
        raise RuntimeError("stack solver did not converge")

    r_stack = (s.die_t_mm / 1000 / s.die_k + s.tim_t_mm / 1000 / s.tim_k) / (s.die_mm / 1000) ** 2
    under = sum(ts[c] for c in die) / len(die)
    rows = [[ambient + tc[j * nx + i] for i in range(nx)] for j in range(ny)]
    return Result(ambient + under + power * r_stack, ambient + max(tc), ambient + sum(tc) / n, rows, r_stack)


def h_from_fit(r_case: float, s: Optional[Stack] = None) -> float:
    """Effective film coefficient on the modelled face that reproduces the fitted case resistance."""
    s = s or mac()
    return 1.0 / (r_case * s.case_w_mm * s.case_d_mm * 1e-6)


def compare_materials(base: Stack, power: float, ambient: float, spread_power: float = 0.0) -> List[dict]:
    out = []
    for name, change in (VARIANTS if base.sp_name == Stack.sp_name else VARIANTS_PLATE).items():
        r = solve_stack(replace(base, **change), power, ambient, spread_power)
        out.append({"name": name, "die_c": r.die_c, "case_max_c": r.case_max_c,
                    "die_change_c": r.die_c - (out[0]["die_c"] if out else r.die_c)})
    return out
