"""Steady heat spreading: die -> TIM -> spreader -> aluminium case -> air.

Two thin sheets (spreader and case) on one grid, coupled through a contact layer. The die and TIM
are one-dimensional, because heat goes straight through them. This is a fast check for the Fusion
model and draws the heat map in the app. The geometry is a simplified MacBook Air, not Apple's.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import List, Optional


@dataclass(frozen=True)
class Stack:
    # 15-inch MacBook Air (M5): Apple's published footprint. Lines marked (a) are assumptions.
    case_w_mm: float = 340.4
    case_d_mm: float = 237.6
    case_t_mm: float = 1.0       # (a)
    case_k: float = 167.0        # aluminium 6061-T6
    die_mm: float = 12.6         # square of about 159 mm2, from published M5 die measurements
    die_t_mm: float = 0.7        # (a)
    die_k: float = 110.0         # silicon near 80 C
    die_x_mm: float = 170.1      # (a) centred, toward the hinge
    die_y_mm: float = 170.1
    tim_t_mm: float = 0.05       # (a)
    tim_k: float = 5.0           # good paste
    sp_w_mm: float = 130.2       # (a)
    sp_d_mm: float = 79.8        # (a)
    sp_t_mm: float = 0.1         # (a)
    sp_k: float = 1500.0         # pyrolytic graphite, in plane
    contact_h: float = 6000.0    # (a) spreader to case, W/m2K: about 50 um of adhesive
    h: float = 12.0              # case to air, W/m2K; replaced by the value from your fit


SIZES = {
    "15": {},
    "13": {"case_w_mm": 304.1, "case_d_mm": 215.0, "die_x_mm": 153.3, "die_y_mm": 153.3},
}
_size = "15"

# hw.model of every 13-inch Air with Apple silicon, M1 to M5 (support.apple.com/102869)
AIR_13 = {"MacBookAir10,1", "Mac14,2", "Mac15,12", "Mac16,12", "Mac17,3"}


def size_of(model: str) -> str:
    return "13" if model in AIR_13 else "15"


def use_size(size: str) -> None:
    global _size
    if size not in SIZES:
        raise ValueError("size must be 13 or 15")
    _size = size


def mac() -> Stack:
    """The MacBook Air size in use."""
    return Stack(**SIZES[_size])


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


@dataclass
class Result:
    die_c: float
    case_max_c: float
    case_mean_c: float
    case_map: List[List[float]]
    r_die_stack: float  # die + TIM, C/W


def solve_stack(s: Stack, power: float, ambient: float, spread_power: float = 0.0,
                cell_mm: float = 4.2, tol: float = 1e-5) -> Result:
    """`power` enters through the die. `spread_power` (display, memory...) warms the case evenly."""
    d = cell_mm / 1000
    nx, ny = round(s.case_w_mm / cell_mm), round(s.case_d_mm / cell_mm)
    n = nx * ny
    a = d * d

    def block(cx: float, cy: float, w: float, h: float) -> List[int]:
        return [j * nx + i for j in range(ny) for i in range(nx)
                if abs((i + .5) * cell_mm - cx) < w / 2 and abs((j + .5) * cell_mm - cy) < h / 2]
    die = block(s.die_x_mm, s.die_y_mm, s.die_mm, s.die_mm)
    in_sp = [False] * n
    for c in block(s.die_x_mm, s.die_y_mm, s.sp_w_mm, s.sp_d_mm):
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
    for name, change in VARIANTS.items():
        r = solve_stack(replace(base, **change), power, ambient, spread_power)
        out.append({"name": name, "die_c": r.die_c, "case_max_c": r.case_max_c,
                    "die_change_c": r.die_c - (out[0]["die_c"] if out else r.die_c)})
    return out
