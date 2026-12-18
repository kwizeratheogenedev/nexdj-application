"""Musical key detection (Krumhansl-Schmuckler) with Camelot notation."""
from __future__ import annotations

import numpy as np

PITCHES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]

# Krumhansl & Kessler (1982) key profiles.
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])

# Camelot wheel numbers indexed by tonic pitch class.
_CAMELOT_MAJOR = {0: 8, 7: 9, 2: 10, 9: 11, 4: 12, 11: 1, 6: 2, 1: 3, 8: 4, 3: 5, 10: 6, 5: 7}
_CAMELOT_MINOR = {9: 8, 4: 9, 11: 10, 6: 11, 1: 12, 8: 1, 3: 2, 10: 3, 5: 4, 0: 5, 7: 6, 2: 7}


def detect_key(chroma_mean: np.ndarray) -> tuple[str, str, float]:
    """Return (key name, camelot code, confidence 0..1) from a 12-bin mean chroma vector."""
    c = np.asarray(chroma_mean, dtype=float)
    if not np.any(c > 0):
        return "Unknown", "", 0.0
    scores = []
    for tonic in range(12):
        for mode, profile in (("major", _MAJOR), ("minor", _MINOR)):
            r = np.corrcoef(c, np.roll(profile, tonic))[0, 1]
            scores.append((r, tonic, mode))
    scores.sort(reverse=True)
    best, second = scores[0], scores[1]
    _, tonic, mode = best
    confidence = float(np.clip((best[0] - second[0]) * 5 + best[0] * 0.5, 0, 1))
    name = f"{PITCHES[tonic]} {mode}"
    camelot = f"{(_CAMELOT_MAJOR if mode == 'major' else _CAMELOT_MINOR)[tonic]}{'B' if mode == 'major' else 'A'}"
    return name, camelot, confidence


def camelot_distance(a: str, b: str) -> int:
    """Harmonic distance on the Camelot wheel. 0 = same key, 1 = perfect neighbour."""
    if not a or not b:
        return 2  # unknown key: treat as "probably fine but not ideal"
    na, la = int(a[:-1]), a[-1]
    nb, lb = int(b[:-1]), b[-1]
    step = min((na - nb) % 12, (nb - na) % 12)
    if la == lb:
        return step
    # relative major/minor (same number, other letter) is a perfect match too
    return 1 + step if step else 1
