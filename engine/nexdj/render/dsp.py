"""DSP building blocks for DJ transitions. All functions work on float32 (n, 2) arrays."""
from __future__ import annotations

import numpy as np
from scipy import signal

from ..audio.io import SAMPLE_RATE

LOW_SPLIT = 180.0
HIGH_SPLIT = 2500.0
CONTROL = 256  # samples per automation step


def _sos(kind: str, fc: float, order: int = 4, sr: int = SAMPLE_RATE):
    fc = float(np.clip(fc, 10, sr / 2 * 0.95))
    return signal.butter(order, fc, btype=kind, fs=sr, output="sos")


def split_bands(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Complementary 3-band split: low + mid + high == x exactly."""
    # zero-phase (forward-backward) filtering so x - low really cancels the bass
    low = signal.sosfiltfilt(_sos("lowpass", LOW_SPLIT, order=2), x, axis=0).astype(np.float32)
    high = signal.sosfiltfilt(_sos("highpass", HIGH_SPLIT, order=2), x, axis=0).astype(np.float32)
    mid = x - low - high
    return low, mid, high


def control_to_samples(env: np.ndarray, n: int) -> np.ndarray:
    """Upsample a control-rate envelope (one value per CONTROL samples) to n samples."""
    xp = np.arange(len(env)) * CONTROL
    return np.interp(np.arange(n), xp, env).astype(np.float32)


def apply_eq_and_gain(x: np.ndarray, vol: np.ndarray, g_low: np.ndarray, g_mid: np.ndarray,
                      g_high: np.ndarray) -> np.ndarray:
    """Time-varying 3-band EQ + volume. Envelopes are control-rate. Unity gains leave x untouched."""
    n = len(x)
    if np.allclose(g_low, 1) and np.allclose(g_mid, 1) and np.allclose(g_high, 1):
        return x * control_to_samples(vol, n)[:, None]
    low, mid, high = split_bands(x)
    y = (x
         + (control_to_samples(g_low, n) - 1)[:, None] * low
         + (control_to_samples(g_mid, n) - 1)[:, None] * mid
         + (control_to_samples(g_high, n) - 1)[:, None] * high)
    return y * control_to_samples(vol, n)[:, None]


def sweep_filter(x: np.ndarray, kind: str, cutoffs: np.ndarray, block: int = CONTROL) -> np.ndarray:
    """Time-varying 2nd-order filter; `cutoffs` holds one cutoff (Hz) per block."""
    y = np.empty_like(x)
    zi = np.zeros((1, 2, x.shape[1]))
    for i, start in enumerate(range(0, len(x), block)):
        fc = cutoffs[min(i, len(cutoffs) - 1)]
        sos = _sos(kind, fc, order=2)
        seg = x[start:start + block]
        y[start:start + block], zi = signal.sosfilt(sos, seg, axis=0, zi=zi)
    return y


def echo_tail(source_tail: np.ndarray, beat_len: int, length: int, feedback: float = 0.55,
              delay_beats: float = 0.75) -> np.ndarray:
    """Feedback-delay echo of the last beat of a track, thinning out (high-passed) as it repeats."""
    out = np.zeros((length, source_tail.shape[1]), np.float32)
    tail = signal.sosfilt(_sos("highpass", 300, order=2), source_tail, axis=0).astype(np.float32)
    fade = np.linspace(1, 0, len(tail), dtype=np.float32) ** 0.5
    tail *= fade[:, None]
    d = int(beat_len * delay_beats)
    k, gain = 1, feedback
    while gain > 0.02:
        pos = k * d
        if pos >= length:
            break
        seg = tail[: length - pos]
        out[pos:pos + len(seg)] += gain * seg
        k += 1
        gain *= feedback
    # gentle fade so the tail never ends abruptly
    out *= np.linspace(1, 0, length, dtype=np.float32)[:, None] ** 0.7
    return out


def fade(x: np.ndarray, n_in: int = 0, n_out: int = 0) -> np.ndarray:
    if n_in:
        n_in = min(n_in, len(x))
        x[:n_in] *= np.linspace(0, 1, n_in, dtype=np.float32)[:, None]
    if n_out:
        n_out = min(n_out, len(x))
        x[len(x) - n_out:] *= np.linspace(1, 0, n_out, dtype=np.float32)[:, None]
    return x


class Limiter:
    """Look-ahead block peak limiter. Stateful so it can process a mix in pieces."""

    def __init__(self, ceiling: float = 0.966, block: int = 512, release_s: float = 0.25):
        self.ceiling = ceiling
        self.block = block
        self.release_step = block / (release_s * SAMPLE_RATE)
        self.g_prev = 1.0
        self.prev_peak = 0.0

    def process(self, x: np.ndarray, lookahead: np.ndarray | None = None) -> np.ndarray:
        """Limit x. `lookahead` is the audio that follows x (may be empty at the end)."""
        b = self.block
        n = len(x)
        nb = (n + b - 1) // b
        peaks = np.zeros(nb + 1)
        for i in range(nb):
            peaks[i] = np.abs(x[i * b:(i + 1) * b]).max(initial=0)
        if lookahead is not None and len(lookahead):
            peaks[nb] = np.abs(lookahead[:b]).max(initial=0)
        prev_peaks = np.concatenate([[self.prev_peak], peaks[:-1]])
        need = np.minimum(1.0, self.ceiling / np.maximum(np.maximum(peaks[:-1], prev_peaks[:-1]), peaks[1:]).clip(1e-9))
        gains = np.empty(nb)
        g = self.g_prev
        for i in range(nb):
            g = min(need[i], g + self.release_step)
            gains[i] = g
        env = np.empty(n, np.float32)
        start = self.g_prev
        for i in range(nb):
            seg = env[i * b:(i + 1) * b]
            seg[:] = np.linspace(start, gains[i], len(seg), endpoint=False) if len(seg) > 1 else gains[i]
            start = gains[i]
        self.g_prev = float(gains[-1]) if nb else self.g_prev
        self.prev_peak = float(peaks[nb - 1]) if nb else self.prev_peak
        return np.clip(x * env[:, None], -1.0, 1.0)
