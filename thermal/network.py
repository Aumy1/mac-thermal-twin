"""Transient RC ladder network, solved with 4th-order Runge-Kutta.

    P_soc -> [node 0: chip] --R0--> [node 1: case] --R1--> room
Any number of nodes works. Node i has heat capacity C[i] and leaks to node i+1 through R[i].
"""
from __future__ import annotations

import math
from typing import Callable, List, Sequence


class Ladder:
    def __init__(self, r: Sequence[float], c: Sequence[float], ambient: float) -> None:
        if len(r) != len(c) or not r or min(*r, *c) <= 0:
            raise ValueError("need equal, non-empty, positive R and C lists")
        self.r, self.c, self.ambient = list(r), list(c), ambient

    def flow(self, temps: Sequence[float]) -> List[float]:
        """Heat leaving each node toward the room, in watts."""
        nxt = list(temps[1:]) + [self.ambient]
        return [(t - n) / r for t, n, r in zip(temps, nxt, self.r)]

    def derivative(self, temps: Sequence[float], power: Sequence[float]) -> List[float]:
        q = self.flow(temps)
        return [(p + (q[i - 1] if i else 0.0) - q[i]) / self.c[i] for i, p in enumerate(power)]

    def steady(self, power: Sequence[float]) -> List[float]:
        temps, t = [0.0] * len(self.r), self.ambient
        for i in reversed(range(len(self.r))):
            t += sum(power[:i + 1]) * self.r[i]
            temps[i] = t
        return temps

    def max_step(self) -> float:
        """A safe step: well inside the RK4 stability limit of the fastest node."""
        rates = [(1 / self.r[i] + (1 / self.r[i - 1] if i else 0)) / self.c[i] for i in range(len(self.r))]
        return 0.5 / max(rates)

    def step(self, temps: Sequence[float], power: Sequence[float], dt: float) -> List[float]:
        """Advance by dt with constant power, in as many RK4 substeps as stability needs."""
        n = max(1, math.ceil(dt / self.max_step()))
        h, y = dt / n, list(temps)
        for _ in range(n):
            k1 = self.derivative(y, power)
            k2 = self.derivative([a + h / 2 * k for a, k in zip(y, k1)], power)
            k3 = self.derivative([a + h / 2 * k for a, k in zip(y, k2)], power)
            k4 = self.derivative([a + h * k for a, k in zip(y, k3)], power)
            y = [a + h / 6 * (p + 2 * q + 2 * r + s) for a, p, q, r, s in zip(y, k1, k2, k3, k4)]
        return y


def rk4(f: Callable[[float, float], float], y: float, t_end: float, steps: int) -> float:
    """Plain scalar RK4 with a fixed step, used to check the order of convergence."""
    h, t = t_end / steps, 0.0
    for _ in range(steps):
        k1 = f(t, y)
        k2 = f(t + h / 2, y + h / 2 * k1)
        k3 = f(t + h / 2, y + h / 2 * k2)
        k4 = f(t + h, y + h * k3)
        y += h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
        t += h
    return y


def newton_cooling(t: float, start: float, ambient: float, r: float, c: float, power: float = 0.0) -> float:
    """Exact one-node answer: Newton's law of cooling, with optional constant heating."""
    final = ambient + power * r
    return final + (start - final) * math.exp(-t / (r * c))


def foster_to_ladder(r1: float, tau1: float, r2: float, tau2: float):
    """Convert R1/(1+s tau1) + R2/(1+s tau2) into physical ladder values (R, C)."""
    a, b = r1 + r2, r1 * tau2 + r2 * tau1
    c0 = tau1 * tau2 / b
    g = tau1 + tau2 - c0 * a
    ra = b / g
    rb = a - ra
    return [ra, rb], [c0, g / rb]
