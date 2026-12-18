"""Song ordering: tempo flow, harmonic compatibility and an energy journey."""
from __future__ import annotations

import numpy as np

from ..analysis.analyzer import TrackAnalysis
from ..analysis.key import camelot_distance
from .styles import MixSettings


def tempo_match(a_bpm: float, b_bpm: float) -> tuple[float, float]:
    """Best multiplier m in {0.5, 1, 2} so that b_bpm * m ~ a_bpm. Returns (m, stretch fraction)."""
    best = min((abs(b_bpm * m / a_bpm - 1), m) for m in (0.5, 1.0, 2.0))
    return best[1], best[0]


def energy_targets(curve: str, n: int) -> np.ndarray:
    x = np.linspace(0, 1, max(n, 1))
    return {
        "low": np.full_like(x, 0.15),
        "medium": np.full_like(x, 0.5),
        "high": np.full_like(x, 0.8),
        "maximum": np.full_like(x, 1.0),
        "gradual": 0.1 + 0.85 * x,
        "wave": 0.5 + 0.4 * np.sin(x * 2 * np.pi * 1.5 - np.pi / 2),
    }[curve]


def pair_cost(a: TrackAnalysis, b: TrackAnalysis, settings: MixSettings) -> float:
    _, stretch = tempo_match(a.bpm, b.bpm)
    cost = 4.0 * stretch + 10.0 * max(0.0, stretch - settings.preset.max_stretch)
    cost += 0.08 * camelot_distance(a.camelot, b.camelot)
    return cost


def order_tracks(tracks: list[TrackAnalysis], settings: MixSettings) -> list[int]:
    """Return indices of `tracks` in play order."""
    n = len(tracks)
    if n <= 2 or settings.keep_order:
        idx = list(range(n))
        if n == 2 and not settings.keep_order and settings.energy in ("gradual", "high", "maximum"):
            idx.sort(key=lambda i: tracks[i].energy)
        return idx

    # Rank-normalise energy within this set so the curve spans the songs we have.
    raw = np.array([t.energy for t in tracks])
    ranks = raw.argsort().argsort() / (n - 1)
    energy = 0.5 * ranks + 0.5 * (raw - raw.min()) / max(np.ptp(raw), 1e-6)
    target = energy_targets(settings.energy, n)
    pc = np.array([[pair_cost(tracks[i], tracks[j], settings) if i != j else 0 for j in range(n)] for i in range(n)])

    def total(order: list[int]) -> float:
        c = sum(0.6 * abs(energy[t] - target[p]) for p, t in enumerate(order))
        return c + sum(pc[order[k], order[k + 1]] for k in range(n - 1))

    best_order, best_cost = None, float("inf")
    for start in range(n):
        order, left = [start], set(range(n)) - {start}
        while left:
            p = len(order)
            nxt = min(left, key=lambda j: pc[order[-1], j] + 0.6 * abs(energy[j] - target[p]))
            order.append(nxt)
            left.remove(nxt)
        c = total(order)
        if c < best_cost:
            best_order, best_cost = order, c

    # 2-opt improvement
    improved = True
    while improved:
        improved = False
        for i in range(n - 1):
            for j in range(i + 1, n):
                cand = best_order[:i] + best_order[i:j + 1][::-1] + best_order[j + 1:]
                c = total(cand)
                if c + 1e-9 < best_cost:
                    best_order, best_cost, improved = cand, c, True
    return best_order
