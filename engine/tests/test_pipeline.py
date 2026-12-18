"""End-to-end tests on synthetic songs with known tempo, key and beat positions."""
from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from nexdj.analysis.analyzer import analyze_file
from nexdj.analysis.key import camelot_distance, detect_key
from nexdj.audio.io import SAMPLE_RATE as SR
from nexdj.mixing.mixer import create_mix, describe, regenerate
from nexdj.mixing.plan import layout
from nexdj.mixing.styles import MixSettings
from nexdj.render.renderer import render_mix, render_transition

A_MINOR = [57, 60, 64]   # A C E
E_MINOR = [52, 55, 59]   # E G B


def _midi(n):
    return 440.0 * 2 ** ((n - 69) / 12)


def make_song(path, bpm: float, chord: list[int], seconds: float = 100.0, intro_bars: int = 8, seed: int = 0):
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    y = np.zeros(n)
    beat = 60.0 / bpm
    nbeats = int(seconds / beat)
    for k in range(nbeats):
        s = int(k * beat * SR)
        L = min(int(0.15 * SR), n - s)
        tt = np.arange(L) / SR
        kick = np.sin(2 * np.pi * (50 + 80 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 18)
        y[s:s + L] += (1.0 if k % 4 == 0 else 0.7) * kick
        h = int((k + 0.5) * beat * SR)
        if h + 2000 < n and k >= intro_bars * 4:
            y[h:h + 2000] += 0.15 * rng.standard_normal(2000) * np.exp(-np.arange(2000) / 300)
    pad = sum(np.sin(2 * np.pi * _midi(m) * t) for m in chord) * 0.08
    bass = np.sin(2 * np.pi * _midi(chord[0] - 12) * t) * 0.15
    body = (t > intro_bars * 4 * beat).astype(float)
    y += pad + bass * body
    y /= np.abs(y).max() * 1.1
    sf.write(str(path), np.stack([y, y], axis=1).astype(np.float32), SR)
    return nbeats


@pytest.fixture(scope="module")
def songs(tmp_path_factory):
    d = tmp_path_factory.mktemp("songs")
    a, b = d / "a_120.wav", d / "b_124.wav"
    make_song(a, 120.0, A_MINOR, seed=1)
    make_song(b, 124.0, E_MINOR, seed=2)
    return analyze_file(a), analyze_file(b)


def test_key_detection_profiles():
    chroma = np.zeros(12)
    chroma[[9, 0, 4]] = 1.0  # A minor triad
    name, camelot, _ = detect_key(chroma)
    assert camelot in ("8A", "8B", "5A", "9A")  # A minor or a close relative
    assert camelot_distance("8A", "9A") == 1
    assert camelot_distance("8A", "8B") == 1
    assert camelot_distance("8A", "3A") == 5


def test_analysis_finds_tempo(songs):
    a, b = songs
    assert abs(a.bpm - 120) < 1.0
    assert abs(b.bpm - 124) < 1.0
    beat = 60 / a.bpm
    # downbeat phase: bar starts must sit on the accented kicks (every 4th beat from 0)
    phase = (np.array(a.bar_starts[:8]) / beat) % 4
    assert np.all(np.minimum(phase, 4 - phase) < 0.1)


def test_mix_is_beatmatched(songs, tmp_path):
    a, b = songs
    settings = MixSettings(style="house", transition_length=8, keep_order=True)
    ordered, plan = create_mix([a, b], settings)
    tr = plan.transitions[0]
    assert tr.type != "echo_out"
    # the engine's own listening check (pure-sine test kicks read a few ms late; the kick check below is exact)
    assert abs(tr.metrics["beat_offset_ms"]) < 15
    # EQ blends cut each song's bass for half the overlap; measure kicks on a plain crossfade
    plan = regenerate(ordered, plan, 0, overrides={"type": "crossfade", "bars": 8})
    ta = render_transition(ordered, plan.transitions, 0, pad=2.0)
    w0 = int(ta.window.t0 * SR) - ta.start
    w1 = int(ta.window.t1 * SR) - ta.start

    # middle of the crossfade, where both songs are clearly audible
    m0, m1 = w0 + (w1 - w0) * 3 // 10, w0 + (w1 - w0) * 7 // 10

    def kick_times(x):
        m = np.abs(x[m0:m1].mean(axis=1))
        env = np.convolve(m, np.ones(441) / 441, mode="same")  # 10 ms smoothing
        thr = env.max() * 0.5
        on = np.flatnonzero((env[1:] > thr) & (env[:-1] <= thr))
        keep = on[np.concatenate([[True], np.diff(on) > SR * 0.1])]  # one onset per kick
        return keep / SR

    ka, kb = kick_times(ta.deck_a), kick_times(ta.deck_b)
    assert len(ka) >= 4 and len(kb) >= 4
    # each B kick should have an A kick within 15 ms
    offsets = [np.min(np.abs(ka - k)) for k in kb]
    assert np.median(offsets) < 0.015, f"median offset {np.median(offsets) * 1000:.1f} ms"

    out = tmp_path / "mix.wav"
    lay = render_mix(ordered, plan.transitions, out)
    audio, sr = sf.read(str(out))
    assert sr == SR
    assert abs(len(audio) / SR - lay.duration) < 3
    assert np.abs(audio).max() <= 1.0
    d = describe(ordered, plan)
    assert d["transitions"][0]["score"] is not None


def test_regenerate_changes_transition(songs):
    a, b = songs
    settings = MixSettings(style="club", keep_order=True)
    ordered, plan = create_mix([a, b], settings)
    before = plan.transitions[0].signature()
    plan = regenerate(ordered, plan, 0)
    assert plan.transitions[0].signature() != before
    # timeline stays consistent
    lay = layout(ordered, plan.transitions)
    assert lay.placements[1].out_start < lay.placements[0].out_end + 30
