"""Listens to rendered transitions and scores them.

Each transition is rendered deck by deck so we can measure things a DJ hears:
are the beats on top of each other, do two bass lines fight, do two vocals talk
over each other, does the volume dip or jump, is anything clipping.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from ..analysis.analyzer import TrackAnalysis
from ..audio.io import SAMPLE_RATE
from ..mixing.plan import Transition
from ..render.renderer import TransitionAudio

SR = SAMPLE_RATE
ENV_HOP = 128  # ~2.9 ms resolution
MEL_SR, MEL_HOP = 22050, 64  # onset envelope for beat alignment (~2.9 ms)


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1)


def _onset_env(x: np.ndarray) -> np.ndarray:
    """Simple spectral-flux-like onset envelope from band-limited energy (kick + snare region)."""
    sos = signal.butter(2, [40, 4000], btype="bandpass", fs=SR, output="sos")
    y = signal.sosfilt(sos, _mono(x))
    n = len(y) // ENV_HOP
    e = np.sqrt((y[: n * ENV_HOP].reshape(n, ENV_HOP) ** 2).mean(axis=1) + 1e-12)
    e = np.log(e + 1e-4)
    flux = np.maximum(np.diff(e, prepend=e[0]), 0)
    return flux - flux.mean()


def _beat_alignment(ta: TransitionAudio) -> tuple[float | None, float, int]:
    """How far apart the two songs' beats are, in ms (A later = positive).

    Each deck is measured on its own against song A's beat positions, using only the bars where
    that deck is clearly audible (a fading deck's onsets are noise), weighted by its level.
    Comparing the two decks directly fails on dense or syncopated music (rumba guitars, afro
    percussion): two different rhythm patterns can line up best at the wrong place.
    Returns (offset, uncertainty in ms, bars used).
    """
    if ta.beats is None or len(ta.beats) < 8:
        return None, 0.0, 0
    dt = MEL_HOP / MEL_SR
    g = np.round((ta.beats - ta.start / SR) / dt).astype(int)
    ml = int(0.08 / dt)
    lags, sharp, used = [], [], 0
    for deck in (ta.deck_a, ta.deck_b):
        env = _onset_env_mel(deck)
        mono = _mono(deck)
        bars = [g[s:s + 4] for s in range(0, len(g) - 3, 4)]
        lev = []
        for bar in bars:
            i0 = int(bar[0] * dt * SR)
            i1 = int(min(bar[-1] * dt * SR + (bar[-1] - bar[-2]) * dt * SR, len(mono)))
            lev.append(10 * np.log10(np.mean(mono[i0:i1] ** 2) + 1e-12))
        lev = np.array(lev)
        weight = np.clip((lev - (lev.max() - 9)) / 9, 0, 1)
        total = np.zeros(2 * ml + 1)
        for bar, w in zip(bars, weight):
            if w > 0:
                total += w * _grid_scores(env, bar, ml)
        used += int((weight > 0).sum())
        if not total.any():
            return None, 0.0, used
        k = int(np.argmax(total))
        lags.append(k - ml)
        # uncertainty: width of the region within 90% of the peak (above the median floor)
        floor = np.median(total)
        near = np.where(total - floor >= 0.9 * (total[k] - floor))[0]
        sharp.append((near.max() - near.min()) * dt * 1000 / 2)
    return (lags[0] - lags[1]) * dt * 1000, float(max(sharp)), used


def _onset_env_mel(x: np.ndarray) -> np.ndarray:
    """Log-mel spectral flux with a short (23 ms) window.

    A long window makes the detected onset lag the real hit by an amount that depends on what
    else is playing (a bare kick reads ~12 ms later than one over a bass line), which would
    show up as a fake offset between two different songs.
    """
    import librosa
    y = librosa.resample(_mono(x), orig_sr=SR, target_sr=MEL_SR, res_type="soxr_hq")
    mel = librosa.feature.melspectrogram(y=y, sr=MEL_SR, n_fft=512, hop_length=MEL_HOP, n_mels=40, fmin=30)
    e = librosa.onset.onset_strength(S=librosa.power_to_db(mel), sr=MEL_SR, hop_length=MEL_HOP, lag=1, max_size=1)
    return (e - e.mean()) / (e.std() + 1e-9)


def _grid_scores(env: np.ndarray, frames: np.ndarray, max_lag: int) -> np.ndarray:
    """Onset energy on the given beat positions for every shift in -max_lag..max_lag frames."""
    return np.array([env[np.clip(frames + k, 0, len(env) - 1)].sum() for k in range(-max_lag, max_lag + 1)])


def _band_rms(x: np.ndarray, lo: float | None, hi: float | None, hop: int) -> np.ndarray:
    if lo and hi:
        sos = signal.butter(4, [lo, hi], btype="bandpass", fs=SR, output="sos")
    elif hi:
        sos = signal.butter(4, hi, btype="lowpass", fs=SR, output="sos")
    else:
        sos = None
    y = _mono(x) if sos is None else signal.sosfilt(sos, _mono(x))
    n = len(y) // hop
    return np.sqrt((y[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-12)


def _db(x):
    return 20 * np.log10(np.maximum(x, 1e-9))


def evaluate(ta: TransitionAudio, tr: Transition, a: TrackAnalysis, b: TrackAnalysis) -> dict:
    """Return {'score': 0..100, 'issues': [...], 'metrics': {...}} for one transition."""
    issues: list[str] = []
    metrics: dict[str, float] = {}
    w0 = ta.window.t0 * SR - ta.start
    w1 = ta.window.t1 * SR - ta.start
    w0, w1 = int(max(w0, 0)), int(min(w1, len(ta.deck_a)))
    beat = ta.window.beat
    parts: dict[str, float] = {}

    # ---- beat alignment (only when both songs play together) -------------
    if tr.type != "echo_out" and w1 - w0 > SR * 4:
        off, spread, n_seg = _beat_alignment(ta)
        if off is None:
            parts["beat"] = 0.8  # not enough clear percussion to judge: neutral
            metrics["beat_offset_ms"] = None
            metrics["beat_confidence"] = 0.0
        else:
            confidence = float(np.clip(30 / (spread + 5), 0, 6))
            metrics["beat_offset_ms"] = round(off, 1)
            metrics["beat_uncertainty_ms"] = round(spread, 1)
            metrics["beat_confidence"] = round(confidence, 2)
            gap = abs(off)
            parts["beat"] = 1.0 if gap <= 12 else max(0.0, 1 - (gap - 12) / 35)
            if confidence < 2.0:
                # no sharp peak: rhythm too dense/syncopated to measure precisely
                parts["beat"] = max(parts["beat"], 0.8)
            elif gap > 20:
                issues.append(f"Beats are about {gap:.0f} ms apart")
    else:
        parts["beat"] = 0.85  # not beatmatched: neutral, never "perfect"

    # ---- bass clash -----------------------------------------------------------
    hop = int(beat * SR)
    if tr.type != "echo_out" and w1 - w0 > hop * 4:
        la = _db(_band_rms(ta.deck_a[w0:w1], None, 150, hop))
        lb = _db(_band_rms(ta.deck_b[w0:w1], None, 150, hop))
        ref = max(np.percentile(la, 90), np.percentile(lb, 90))
        both = (la > ref - 9) & (lb > ref - 9)
        clash = float(both.mean())
        metrics["bass_overlap"] = round(clash, 3)
        parts["bass"] = max(0.0, 1 - clash * 2.5)
        if clash > 0.2:
            issues.append(f"Two bass lines play together for {clash * 100:.0f}% of the blend")
    else:
        parts["bass"] = 1.0

    # ---- vocal clash (analysis vocal curves weighted by audible level) -------
    if tr.type != "echo_out" and tr.bars:
        bars = range(tr.bars)
        m = tr.b_bars / max(tr.bars, 1)
        def vv(t, bar):
            return t.bar_vocal[bar] if 0 <= bar < len(t.bar_vocal) else 0.0
        ga = _db(_band_rms(ta.deck_a[w0:w1], 300, 3400, max((w1 - w0) // tr.bars, 1)))[:tr.bars]
        gb = _db(_band_rms(ta.deck_b[w0:w1], 300, 3400, max((w1 - w0) // tr.bars, 1)))[:tr.bars]
        top = max(ga.max(initial=-120), gb.max(initial=-120))
        aud_a = np.clip((ga - (top - 18)) / 18, 0, 1)
        aud_b = np.clip((gb - (top - 18)) / 18, 0, 1)
        clash = [min(vv(a, tr.a_out_bar + k) * aud_a[k], vv(b, tr.b_in_bar + int(k * m)) * aud_b[k])
                 for k in bars if k < len(aud_a) and k < len(aud_b)]
        vc = float(np.mean(clash)) if clash else 0.0
        metrics["vocal_overlap"] = round(vc, 3)
        parts["vocal"] = max(0.0, 1 - vc * 2.2)
        if vc > 0.25:
            issues.append("Vocals from both songs overlap")
    else:
        # echo-out: cutting A in the middle of a sung line is what listeners notice
        last = a.bar_vocal[tr.a_out_bar - 1] if 0 < tr.a_out_bar <= len(a.bar_vocal) else 0.0
        parts["vocal"] = 1.0 - 0.6 * last
        metrics["vocal_at_cut"] = round(last, 3)
        if last > 0.6:
            issues.append("Song A is cut while the vocal is still singing")

    # ---- loudness continuity ---------------------------------------------------
    mix = ta.mix
    lh = int(0.4 * SR)
    lev = _db(_band_rms(mix, None, None, lh))
    pre = lev[: max(int(w0 / lh), 1)]
    post = lev[int(w1 / lh):] if int(w1 / lh) < len(lev) else lev[-2:]
    inside = lev[int(w0 / lh): max(int(w1 / lh), int(w0 / lh) + 1)]
    around = np.concatenate([pre, post])
    # Compare with the surrounding music's own range, not its median: the seconds around a
    # transition are often a quiet outro/intro, and the songs' normal dynamics are not a fault.
    dip = float(np.percentile(around, 25)) - float(np.percentile(inside, 10)) if inside.size else 0.0
    jump = float(np.percentile(inside, 95)) - float(np.percentile(around, 90)) if inside.size else 0.0
    step = abs(float(np.median(post)) - float(np.median(pre)))
    metrics.update(loudness_dip_db=round(dip, 1), loudness_jump_db=round(jump, 1), loudness_step_db=round(step, 1))
    lp = 1.0
    if dip > 6:
        lp -= min(0.6, (dip - 6) / 10)
        issues.append(f"Volume dips {dip:.0f} dB in the middle of the transition")
    if jump > 4:
        lp -= min(0.6, (jump - 4) / 8)
        issues.append(f"Volume jumps {jump:.0f} dB during the transition")
    if step > 4:
        lp -= min(0.4, (step - 4) / 8)
        issues.append(f"Songs differ in loudness by {step:.0f} dB")
    parts["loudness"] = max(lp, 0.0)

    # ---- clipping before the limiter --------------------------------------
    peak = float(np.abs(mix).max(initial=0))
    metrics["peak_db"] = round(float(_db(peak)), 1)
    parts["clip"] = 1.0 if peak < 1.4 else max(0.4, 1 - (peak - 1.4))
    if peak > 1.6:
        issues.append("Summed level is hot; the limiter works hard here")

    # ---- harmonic + tempo (from the plan) -------------------------------------
    blend_weight = 0.0 if tr.type == "echo_out" else (0.5 if tr.type == "filter" else 1.0) * min(1.0, tr.bars / 8)
    kd = tr.key_distance
    parts["key"] = 1.0 - blend_weight * min(1.0, max(0, kd - 1) * 0.25)
    if kd >= 3 and blend_weight > 0.4:
        issues.append(f"Keys clash ({a.camelot} vs {b.camelot})")
    parts["tempo"] = 1.0 - min(1.0, max(0.0, tr.stretch - 0.02) * 6) if tr.type != "echo_out" else 1.0
    if tr.stretch > 0.05 and tr.type != "echo_out":
        issues.append(f"Tempo changed by {tr.stretch * 100:.0f}%; may sound unnatural")

    # ---- energy flow ----------------------------------------------------------
    a_en = np.mean(a.bar_energy[max(tr.a_out_bar - 4, 0): tr.a_out_bar] or [0.5])
    b_en = np.mean(b.bar_energy[tr.b_in_bar + tr.b_bars: tr.b_in_bar + tr.b_bars + 8] or [0.5])
    parts["energy"] = 1.0 if b_en >= a_en - 0.35 else 0.7
    if parts["energy"] < 1:
        issues.append("Energy drops after the transition")

    # ---- continuity: a beatmatched blend keeps the groove; an echo-out breaks it on purpose
    if tr.type == "echo_out":
        parts["flow"] = 0.85 if tr.stretch > 0.06 else 0.6
    else:
        parts["flow"] = 1.0

    weights = {"flow": 0.12, "beat": 0.22, "bass": 0.15, "vocal": 0.15, "loudness": 0.12, "clip": 0.05,
               "key": 0.08, "tempo": 0.06, "energy": 0.05}
    score = 100 * sum(weights[k] * parts[k] for k in weights)
    metrics.update({f"part_{k}": round(v, 3) for k, v in parts.items()})
    return {"score": round(score, 1), "issues": issues, "metrics": metrics}


def grade(score: float | None) -> str:
    if score is None:
        return "Not checked"
    if score >= 88:
        return "Excellent"
    if score >= 75:
        return "Good"
    if score >= 60:
        return "Needs improvement"
    return "Poor"
