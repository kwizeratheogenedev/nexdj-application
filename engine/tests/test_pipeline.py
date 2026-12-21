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


def test_song_effects(tmp_path):
    """DJ effects inside songs: spaced as asked, away from transitions, and really rendered."""
    from nexdj.render import dsp
    from nexdj.render.renderer import build_deck

    # each effect works on real-sized audio and keeps it finite and level
    beat = int(0.5 * SR)
    x = (np.random.default_rng(0).standard_normal((beat * 16, 2)) * 0.1).astype(np.float32)
    for y in (dsp.filter_build(x), dsp.lowpass_dip(x), dsp.beat_roll(x, beat)):
        assert y.shape == x.shape and np.isfinite(y).all() and np.abs(y).max() < 1.0
    assert dsp.echo_throw(x, beat, beat * 8).shape == (beat * 8, 2)

    paths = []
    for k, (bpm, chord) in enumerate([(120.0, A_MINOR), (122.0, E_MINOR), (121.0, A_MINOR)]):
        p = tmp_path / f"s{k}.wav"
        make_song(p, bpm, chord, seconds=240.0, seed=k)
        paths.append(p)
    tracks = [analyze_file(p) for p in paths]
    ordered, plan = create_mix(tracks, MixSettings(style="house", song_effects="lots", keep_order=True))
    assert plan.song_effects, "expected in-song effects on a 12-minute mix"
    d = describe(ordered, plan)
    moments = sorted([t["start"] for t in d["transitions"]] + [e["at"] for e in d["effects"]])
    assert min(np.diff(moments)) >= 45 * 0.75 - 1        # 'lots' = every 45-90 s
    for e in d["effects"]:
        for t in d["transitions"]:
            assert not (t["start"] - 10 < e["at"] < t["end"] + 10), "effect too close to a transition"

    # rendering applies them: the deck around an effect differs from the plain deck
    off = MixSettings(style="house", song_effects="off", keep_order=True)
    assert create_mix(tracks, off)[1].song_effects == []
    e = plan.song_effects[0]
    lay = layout(ordered, plan.transitions)
    _, plain = build_deck(ordered, plan.transitions, lay, e.track)
    start, fx = build_deck(ordered, plan.transitions, lay, e.track, song_effects=[e])
    t = ordered[e.track]
    a = int(lay.placements[e.track].src_to_out(t.bar_time(e.bar - e.bars)) * SR) - start
    b = int(lay.placements[e.track].src_to_out(t.bar_time(e.bar)) * SR) - start
    assert np.abs(fx[:a] - plain[:a]).max() < 1e-6                     # untouched before it
    assert np.abs(fx[a:b + 2 * 4 * beat] - plain[a:b + 2 * 4 * beat]).max() > 1e-3   # changed in it
    # plans survive a save/load round trip
    from nexdj.mixing.mixer import MixPlan
    again = MixPlan.from_dict(plan.to_dict())
    assert [x.to_dict() for x in again.song_effects] == [x.to_dict() for x in plan.song_effects]


def test_edit_transition_and_partial_render(tmp_path):
    """M7: a hand-edited transition is used as asked, and re-rendering only the changed part
    gives the same audio as rendering the whole edited mix."""
    import soundfile as sf
    import pytest
    from nexdj.mixing.mixer import MixPlan, edit_transition, render_key
    from nexdj.render.renderer import SourceCache, render_mix, update_mix

    paths = []
    for k, (bpm, ch) in enumerate([(120.0, A_MINOR), (122.0, E_MINOR), (121.0, A_MINOR), (119.0, E_MINOR)]):
        p = tmp_path / f"s{k}.wav"
        make_song(p, bpm, ch, seconds=150.0, seed=k)
        paths.append(p)
    tracks = [analyze_file(p) for p in paths]
    o, plan = create_mix(tracks, MixSettings(style="house", song_effects="lots", keep_order=True))
    cache = SourceCache(4)
    render_mix(o, plan.transitions, tmp_path / "a.wav", cache=cache, song_effects=plan.song_effects)
    old = MixPlan.from_dict(plan.to_dict())

    tr = plan.transitions[1]
    new = edit_transition(o, MixPlan.from_dict(plan.to_dict()), 1,
                          {"type": "filter", "bars": 8, "a_out_bar": tr.a_out_bar - 8}, cache)
    t = new.transitions[1]
    assert (t.type, t.bars, t.a_out_bar, t.b_in_bar) == ("filter", 8, tr.a_out_bar - 8, tr.b_in_bar)
    assert t.edited and t.locked and t.score is not None and "set by you" in t.reason
    assert render_key(new) != render_key(old)
    # songs far from the edit keep their effects
    assert [e for e in new.song_effects if e.track == 0] == [e for e in old.song_effects if e.track == 0]

    # bad requests are refused in plain words
    with pytest.raises(ValueError, match="Song A can start leaving"):
        edit_transition(o, MixPlan.from_dict(new.to_dict()), 1, {"a_out_bar": 1})
    with pytest.raises(ValueError, match="Can't edit"):
        edit_transition(o, MixPlan.from_dict(new.to_dict()), 1, {"ratio": 2})
    # an edit that would run into a locked neighbour is refused instead of silently replacing it
    from nexdj.mixing.plan import body_start_bar, build_transition, edit_limits
    locked = MixPlan.from_dict(new.to_dict())
    locked.transitions[2].locked = True
    t1 = locked.transitions[1]
    b_late = edit_limits(o[1], o[2], locked.transitions[0], t1.type, t1.bars)["b_max"]
    late = build_transition(o[1], o[2], locked.transitions[0], t1.type, t1.bars, t1.a_out_bar, b_late)
    assert locked.transitions[2].a_out_bar < body_start_bar(late) + 8   # B that late collides with transition 3
    with pytest.raises(ValueError, match="locked"):
        edit_transition(o, locked, 1, {"b_in_bar": b_late})

    info = update_mix(o, old.transitions, old.song_effects, new.transitions, new.song_effects,
                      tmp_path / "a.wav", cache=cache)
    assert info and info["changed"] and info["rendered_seconds"] < 0.6 * len(o) * 150
    render_mix(o, new.transitions, tmp_path / "b.wav", cache=cache, song_effects=new.song_effects)
    a, _ = sf.read(tmp_path / "a.wav", dtype="float32")
    b, _ = sf.read(tmp_path / "b.wav", dtype="float32")
    assert len(a) == len(b)
    cut = int(info["to"] * 44100)
    assert np.abs(a[:cut] - b[:cut]).max() < 1e-5            # identical up to the splice
    snr = 10 * np.log10((b ** 2).sum() / ((a - b) ** 2).sum())
    assert snr > 45, snr                                       # the rest only differs by sample rounding
    # nothing changed -> nothing rendered
    assert update_mix(o, new.transitions, new.song_effects, new.transitions, new.song_effects,
                      tmp_path / "a.wav") == {"changed": False}
