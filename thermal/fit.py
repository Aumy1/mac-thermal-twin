"""Fit a two-time-constant thermal model to a recorded run.

    T_die = T_room + R_chip * slow1(P_soc) + R_case * slow2(P_case) + leftover * exp(-t / tau_case)

slowN is a first-order lag. R_chip/tau_chip is the fast part (chip and heat spreader), R_case/
tau_case the slow part (chassis to air). P_case is whole-machine power when logged, because the
display and memory warm the case too; otherwise it is SoC power. The leftover term covers a case
that had not settled when the run started. Recorded power drives the model, so throttling is fine.

For given time constants the model is linear in everything else, so only the two time constants
need a search. The lag form is exact for one heat source and a close approximation for two when
tau_chip is much smaller than tau_case.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .network import foster_to_ladder

MAX_POINTS = 900


class FitError(ValueError):
    pass


def solve(a: Sequence[Sequence[float]], b: Sequence[float]) -> List[float]:
    """Gaussian elimination with partial pivoting."""
    n = len(b)
    m = [list(row) + [v] for row, v in zip(a, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda k: abs(m[k][i]))
        if abs(m[p][i]) < 1e-14:
            raise FitError("the data cannot separate the model parameters")
        m[i], m[p] = m[p], m[i]
        for k in range(i + 1, n):
            f = m[k][i] / m[i][i]
            for j in range(i, n + 1):
                m[k][j] -= f * m[i][j]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (m[i][n] - sum(m[i][j] * x[j] for j in range(i + 1, n))) / m[i][i]
    return x


def least_squares(cols: Sequence[Sequence[float]], y: Sequence[float]) -> List[float]:
    scale = [math.sqrt(sum(v * v for v in c)) or 1.0 for c in cols]
    unit = [[v / s for v in c] for c, s in zip(cols, scale)]
    ata = [[sum(map(float.__mul__, p, q)) for q in unit] for p in unit]
    aty = [sum(map(float.__mul__, p, y)) for p in unit]
    return [x / s for x, s in zip(solve(ata, aty), scale)]


def lag(t: Sequence[float], u: Sequence[float], tau: float, start: float) -> List[float]:
    """First-order lag, exact for power that is constant over each sample window."""
    out, x = [start], start
    for i in range(1, len(t)):
        x += (u[i] - x) * -math.expm1(-(t[i] - t[i - 1]) / tau)
        out.append(x)
    return out


def nelder_mead(f, x0: Sequence[float], step: float, iters: int = 90) -> List[float]:
    pts = [list(x0)] + [[v + (step if i == j else 0) for j, v in enumerate(x0)] for i in range(len(x0))]
    s = sorted((f(p), p) for p in pts)
    for _ in range(iters):
        if s[-1][0] - s[0][0] <= 1e-9 * (abs(s[0][0]) + 1e-12):
            break
        mid = [sum(p[1][j] for p in s[:-1]) / (len(s) - 1) for j in range(len(x0))]

        def at(k):
            p = [m + k * (w - m) for m, w in zip(mid, s[-1][1])]
            return f(p), p
        refl = at(-1)
        if refl[0] < s[0][0]:
            s[-1] = min(refl, at(-2))
        elif refl[0] < s[-2][0]:
            s[-1] = refl
        else:
            con = at(0.5)
            if con[0] < s[-1][0]:
                s[-1] = con
            else:
                best = s[0][1]
                s = [s[0]] + [(f(q), q) for q in ([(a + b) / 2 for a, b in zip(best, p)] for _, p in s[1:])]
        s.sort()
    return s[0][1]


@dataclass
class Fit:
    r_chip: float
    r_case: float
    tau_chip: float
    tau_case: float
    ambient: float
    leftover: float
    ambient_known: bool
    case_input: str              # "system_w" or "soc_w"
    rmse: float
    se: dict                     # one standard error for r_chip, r_case, r_total, ambient, ...
    cooling_rmse: Optional[float]  # error when predicting cooling from idle and heating only
    case_resolved: bool
    p0_soc: float
    p0_case: float

    @property
    def r_total(self) -> float:
        return self.r_chip + self.r_case

    def ladder(self) -> dict:
        r, c = foster_to_ladder(self.r_chip, self.tau_chip, self.r_case, self.tau_case)
        return {"r_chip_case": r[0], "r_case_room": r[1], "c_chip": c[0], "c_case": c[1]}


@dataclass
class Series:
    t: List[float]
    die: List[float]
    soc: List[float]
    case: List[float]
    phase: List[str]
    case_input: str


MIN_CASE_J_PER_K = 150.0  # a 1 mm aluminium lid alone stores about this much; the whole body stores more
MAX_OTHER_W = 12.0  # display, memory, storage and losses of a fanless laptop stay well below this


def system_power_is_heat(rows: Sequence) -> bool:
    """Whole-machine power can include battery charging, which is mostly stored rather than turned
    into heat. If the Mac at rest draws far more than a laptop can use, the reading is not used."""
    rest = [r for r in rows if r["phase"] == "idle" and r["system_w"] is not None and r["soc_w"] is not None]
    if not rest or sum(1 for r in rows if r["system_w"] is not None and r["system_w"] > 0) < 0.95 * len(rows):
        return False
    other = sorted(r["system_w"] - r["soc_w"] for r in rest)
    return 0 <= other[len(other) // 2] <= MAX_OTHER_W


def prepare(rows: Sequence) -> Series:
    """Pull clean arrays from logger rows. Short power gaps hold the last value."""
    good = [r for r in rows if r["die_c"] is not None]
    if len(good) < 40 or not any(r["phase"] == "heat" for r in good):
        raise FitError("too little data: need idle and heating samples with die temperature")
    key = "system_w" if system_power_is_heat(good) else "soc_w"

    def hold(k: str) -> List[float]:
        last = next((float(r[k]) for r in good if r[k] is not None), None)
        if last is None:
            raise FitError("no power data")
        out = []
        for r in good:
            last = float(r[k]) if r[k] is not None else last
            out.append(last)
        return out
    return Series([float(r["t_s"]) for r in good], [float(r["die_c"]) for r in good],
                  hold("soc_w"), hold(key), [r["phase"] for r in good], key)


def _mean(v: Sequence[float]) -> float:
    return sum(v) / len(v)


def _model(s: Series, p: Sequence[float], p0: Tuple[float, float]) -> List[float]:
    r1, r2, lt1, lt2, amb, left = p
    t1, t2 = math.exp(lt1), math.exp(lt2)
    a, b = lag(s.t, s.soc, t1, p0[0]), lag(s.t, s.case, t2, p0[1])
    return [amb + r1 * x + r2 * z + left * math.exp(-(t - s.t[0]) / t2) for t, x, z in zip(s.t, a, b)]


def _search(s: Series, ambient: Optional[float], p0: Tuple[float, float]) -> List[float]:
    stride = max(1, len(s.t) // MAX_POINTS)
    keep = range(0, len(s.t), stride)
    y = [s.die[i] - (ambient or 0.0) for i in keep]
    span = s.t[-1] - s.t[0]
    lo1, hi1 = math.log(max(0.5, 0.5 * span / len(s.t))), math.log(span / 4)
    hi2 = math.log(span * 3)

    def linear(q):
        t1, t2 = math.exp(q[0]), math.exp(q[0] + q[1])
        a, b = lag(s.t, s.soc, t1, p0[0]), lag(s.t, s.case, t2, p0[1])
        cols = [[a[i] for i in keep], [b[i] for i in keep],
                [math.exp(-(s.t[i] - s.t[0]) / t2) for i in keep]]
        if ambient is None:
            cols.append([1.0] * len(y))
        x = least_squares(cols, y)
        err = sum((sum(k * c[i] for k, c in zip(x, cols)) - y[i]) ** 2 for i in range(len(y)))
        return err, x

    def cost(q):
        out = max(0, lo1 - q[0]) + max(0, q[0] - hi1) + max(0, math.log(3) - q[1]) + max(0, q[0] + q[1] - hi2)
        if out > 0:
            return 1e12 * (1 + out)
        try:
            err, x = linear(q)
        except FitError:
            return 1e12
        return err * (1 + 1e3 * ((x[0] < 0) + (x[1] < 0)))

    starts = []
    for k in range(1, 6):
        for ratio in (4, 12, 40, 120):
            q = [lo1 + (hi1 - lo1) * k / 6, math.log(ratio)]
            starts.append((cost(q), q))
    starts.sort()
    q = min((nelder_mead(cost, q0, 0.4) for _, q0 in starts[:2]), key=cost)
    if cost(q) >= 1e12:
        raise FitError("no model with positive resistances matches this run")
    x = linear(q)[1]
    if min(x[0], x[1]) <= 0:
        raise FitError("no model with positive resistances matches this run")
    return [x[0], x[1], q[0], q[0] + q[1], ambient if ambient is not None else x[3], x[2]]


def _errors(s: Series, p: Sequence[float], p0, ambient_known: bool) -> dict:
    """Standard errors from the Jacobian, widened because neighbouring residuals are correlated."""
    stride = max(1, len(s.t) // MAX_POINTS)
    base = _model(s, p, p0)[::stride]
    free = [0, 1, 2, 3, 5] + ([] if ambient_known else [4])
    jac = []
    for i in free:
        h = 1e-4 * max(1.0, abs(p[i]))
        q = list(p)
        q[i] += h
        jac.append([(a - b) / h for a, b in zip(_model(s, q, p0)[::stride], base)])
    res = [m - y for m, y in zip(base, s.die[::stride])]
    n, k = len(res), len(free)
    ss = sum(r * r for r in res)
    rho = sum(a * b for a, b in zip(res, res[1:])) / ss if ss else 0.0
    rho = min(0.98, max(0.0, rho))
    var = ss / max(1, n - k) * (1 + rho) / (1 - rho)
    ata = [[sum(map(float.__mul__, a, b)) for b in jac] for a in jac]
    cov = {}
    for j, pj in enumerate(free):
        col = solve(ata, [1.0 if i == j else 0.0 for i in range(k)])
        for i, pi in enumerate(free):
            cov[pi, pj] = col[i] * var

    def sd(v: float) -> float:
        return math.sqrt(max(0.0, v))
    return {"r_chip": sd(cov[0, 0]), "r_case": sd(cov[1, 1]),
            "r_total": sd(cov[0, 0] + cov[1, 1] + 2 * cov[0, 1]),
            "tau_chip": sd(cov[2, 2]) * math.exp(p[2]), "tau_case": sd(cov[3, 3]) * math.exp(p[3]),
            "ambient": 0.0 if ambient_known else sd(cov[4, 4])}


def fit_run(rows: Sequence, ambient: Optional[float] = None) -> Tuple[Fit, Series, List[float]]:
    """Returns the fit, the arrays it used, and the model temperature at each sample."""
    s = prepare(rows)
    idle = [i for i, ph in enumerate(s.phase) if ph == "idle"] or [0]
    p0 = (_mean([s.soc[i] for i in idle]), _mean([s.case[i] for i in idle]))
    p = _search(s, ambient, p0)
    model = _model(s, p, p0)
    rmse = math.sqrt(_mean([(a - b) ** 2 for a, b in zip(model, s.die)]))
    try:
        se = _errors(s, p, p0, ambient is not None)
    except FitError:
        se = {k: math.inf for k in ("r_chip", "r_case", "r_total", "tau_chip", "tau_case", "ambient")}

    cooling = None
    cool = [i for i, ph in enumerate(s.phase) if ph == "cool"]
    if len(cool) > 20 and cool[0] > 40:
        cut = cool[0]
        part = Series(s.t[:cut], s.die[:cut], s.soc[:cut], s.case[:cut], s.phase[:cut], s.case_input)
        try:
            pred = _model(s, _search(part, ambient, p0), p0)
            cooling = math.sqrt(_mean([(pred[i] - s.die[i]) ** 2 for i in cool]))
        except FitError:
            pass

    heat_t = [t for t, ph in zip(s.t, s.phase) if ph == "heat"]
    tau_case = math.exp(p[3])
    # A short run can settle on the heat spreader and mistake it for the case. The case is much
    # heavier, so a "case" that stores too little heat has not really been measured.
    heavy = foster_to_ladder(p[0], math.exp(p[2]), p[1], tau_case)[1][1] >= MIN_CASE_J_PER_K
    resolved = heavy and heat_t[-1] - heat_t[0] >= 1.2 * tau_case and se["r_case"] < 0.15 * p[1]
    return Fit(p[0], p[1], math.exp(p[2]), tau_case, p[4], p[5], ambient is not None, s.case_input,
               rmse, se, cooling, resolved, p0[0], p0[1]), s, model
