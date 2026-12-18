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


# ---- in-song DJ effects ------------------------------------------------------------------
# Each works on the audio of a few bars ending exactly at a phrase start ("the drop") and
# returns audio of the same length; echo_throw also returns a tail that rings past the drop.

def _smooth(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0, 1)
    return x * x * (3 - 2 * x)


def filter_build(x: np.ndarray, peak_hz: float = 1200.0, lift_db: float = 2.0) -> np.ndarray:
    """Rising high-pass sweep over x that thins the music out, with a small volume lift,
    so the full-range drop after x hits harder."""
    n_ctl = len(x) // CONTROL + 2
    p = np.linspace(0, 1, n_ctl)
    cut = 25 * (peak_hz / 25) ** (p ** 1.6)
    wet = sweep_filter(x, "highpass", cut)
    m = control_to_samples(np.clip(p * 12, 0, 1), len(x))[:, None]   # fade in to avoid a click
    gain = control_to_samples(10 ** (lift_db * p ** 2 / 20), len(x))[:, None]
    return (x * (1 - m) + wet * m) * gain


def lowpass_dip(x: np.ndarray, floor_hz: float = 350.0) -> np.ndarray:
    """Low-pass closes over the first two thirds (the music goes 'underwater'), then opens
    fully again just before the drop."""
    n_ctl = len(x) // CONTROL + 2
    p = np.linspace(0, 1, n_ctl)
    down = _smooth(p / 0.6)
    up = _smooth((p - 0.8) / 0.2)
    depth = down * (1 - up)
    cut = 19000 * (floor_hz / 19000) ** depth
    wet = sweep_filter(x, "lowpass", cut)
    m = control_to_samples(np.clip(depth * 8, 0, 1), len(x))[:, None]
    return x * (1 - m) + wet * m


def beat_roll(x: np.ndarray, beat_len: int) -> np.ndarray:
    """The last bar of a phrase rolls: beats 1-2 play, beat 3 repeats a half-beat, beat 4
    repeats quarter- then eighth-beats of beat 3, rising in pitch-free 'stutter' into the drop."""
    y = x.copy()
    bar = 4 * beat_len
    if len(x) < bar:
        if len(x) < 3.5 * beat_len:
            return y
        bar, beat_len = len(x), len(x) // 4     # bar from the grid is a hair shorter: use it
    s = len(x) - bar                       # start of the last bar
    slice_at = s + 2 * beat_len            # beat 3 of the last bar
    pieces = [(2 * beat_len, beat_len // 2, 2), (3 * beat_len, beat_len // 4, 2), (3 * beat_len + beat_len // 2, beat_len // 8, 4)]
    fade_n = max(32, beat_len // 64)
    win = np.ones(1, np.float32)
    for offset, length, reps in pieces:
        src = x[slice_at:slice_at + length].copy()
        win = np.ones(length, np.float32)
        win[:fade_n] = np.linspace(0, 1, fade_n)
        win[-fade_n:] = np.linspace(1, 0, fade_n)
        src *= win[:, None]
        for k in range(reps):
            a = s + offset + k * length
            y[a:a + length] = src[: max(0, min(length, len(y) - a))]
    # thin the roll out a little as it speeds up, then the drop restores everything
    tail = y[s + 2 * beat_len:]
    n_ctl = len(tail) // CONTROL + 2
    cut = 25 * (600 / 25) ** np.linspace(0, 1, n_ctl) ** 2
    y[s + 2 * beat_len:] = sweep_filter(tail, "highpass", cut)
    return y


def echo_throw(x: np.ndarray, beat_len: int, tail_len: int, level_db: float = -3.0) -> np.ndarray:
    """Echo of the last beat of x (typically the end of a sung line) that repeats every
    3/4 beat and rings over the start of the next phrase. Returns only the tail to add."""
    last = x[max(len(x) - beat_len, 0):]
    tail = echo_tail(last, beat_len, tail_len, feedback=0.5, delay_beats=0.75)
    return tail * np.float32(10 ** (level_db / 20))
