"""Turns a mix plan into audio.

Each song becomes a "deck": its source chunks are time-stretched and placed on the
mix timeline, then the transition automation (volume, 3-band EQ, filters, echo)
for its incoming and outgoing transitions is applied. Decks are summed into a
disk-backed buffer and limited in blocks, so long mixes do not need huge RAM.
"""
from __future__ import annotations

import os
import tempfile
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from ..analysis.analyzer import TrackAnalysis
from ..audio.io import ATEMPO_LEAD, CHANNELS, SAMPLE_RATE, decode, time_stretch
from ..mixing.moments import TAIL_BARS
from ..mixing.plan import ECHO_TAIL_BARS, Layout, Transition, Window, layout
from . import dsp

SR = SAMPLE_RATE


class SourceCache:
    """Keeps the last few decoded songs in memory."""

    def __init__(self, size: int = 3):
        self.size = size
        self._items: OrderedDict[str, np.ndarray] = OrderedDict()

    def get(self, path: str) -> np.ndarray:
        if path in self._items:
            self._items.move_to_end(path)
            return self._items[path]
        audio = decode(path)
        self._items[path] = audio
        while len(self._items) > self.size:
            self._items.popitem(last=False)
        return audio


_default_cache = SourceCache()


def _s(t: float) -> int:
    return int(round(t * SR))


def envelopes(ttype: str, role: str, p: np.ndarray, beat_frac: float) -> dict[str, np.ndarray]:
    """Automation curves over transition progress p in [0, 1].

    role "A" = outgoing song, "B" = incoming song. beat_frac = one beat as a fraction of the window.
    """
    one = np.ones_like(p)
    env = {"vol": one.copy(), "low": one.copy(), "mid": one.copy(), "high": one.copy()}
    swap = np.clip((p - 0.5) / max(beat_frac, 1e-3) + 0.5, 0, 1)  # one-beat bass swap at half way
    if ttype == "crossfade":
        env["vol"] = np.cos(p * np.pi / 2) if role == "A" else np.sin(p * np.pi / 2)
    elif ttype == "eq_blend":
        # Both songs overlap at about -3 dB each so the sum stays level; only one bass at a time.
        ramp = lambda x: np.clip(x, 0, 1) ** 2 * (3 - 2 * np.clip(x, 0, 1))  # smoothstep
        if role == "A":
            env["vol"] = np.where(p < 0.5, 1 - 0.3 * ramp((p - 0.2) / 0.3), 0.7 * np.cos((p - 0.5) * np.pi))
            env["low"] = 1 - swap
            env["mid"] = np.where(p < 0.5, 1.0, 1 - 0.4 * ramp((p - 0.5) / 0.3))
            env["high"] = np.where(p < 0.5, 1.0, 1 - 0.6 * ramp((p - 0.5) / 0.5))
        else:
            env["vol"] = np.where(p < 0.5, 0.7 * np.sin(np.clip(p * 2, 0, 1) * np.pi / 2), 0.7 + 0.3 * ramp((p - 0.5) / 0.3))
            env["low"] = swap
            env["mid"] = np.where(p < 0.5, 0.6 + 0.4 * ramp(p * 2), 1.0)
    elif ttype == "filter":
        if role == "A":
            env["vol"] = np.where(p < 0.6, 1.0, np.cos((p - 0.6) / 0.4 * np.pi / 2))
            env["hp"] = 20 * (1500 / 20) ** np.clip((p - 0.25) / 0.75, 0, 1)
        else:
            env["vol"] = 0.5 + 0.5 * np.clip(p / 0.4, 0, 1)
            env["low"] = swap
            env["lp"] = 300 * (19000 / 300) ** np.clip(p / 0.6, 0, 1)
    elif ttype == "echo_out":
        pass  # handled as a cut + echo tail
    return env


def _apply_window(deck: np.ndarray, deck_start: int, w: Window, tr: Transition, role: str) -> None:
    """Apply one transition's automation to the part of `deck` inside window w (in place)."""
    a = max(_s(w.t0) - deck_start, 0)
    b = min(_s(w.t1) - deck_start, len(deck))
    if b <= a or tr.type == "echo_out":
        return
    n_win = _s(w.t1) - _s(w.t0)
    offset = a - (_s(w.t0) - deck_start)
    n_ctl = (b - a) // dsp.CONTROL + 2
    p = np.clip((offset + np.arange(n_ctl) * dsp.CONTROL) / n_win, 0, 1)
    env = envelopes(tr.type, role, p, (w.beat * SR) / n_win)
    seg = deck[a:b]
    if "hp" in env:
        dry = seg.copy()
        wet = dsp.sweep_filter(seg, "highpass", env["hp"])
        mixw = np.clip(p * 20, 0, 1)  # fade the filter in over the first 5% to avoid a click
        m = dsp.control_to_samples(mixw, len(seg))[:, None]
        seg = dry * (1 - m) + wet * m
    if "lp" in env:
        wet = dsp.sweep_filter(seg, "lowpass", env["lp"])
        m = dsp.control_to_samples(1 - np.clip((p - 0.9) * 10, 0, 1), len(seg))[:, None]
        seg = seg * (1 - m) + wet * m
    deck[a:b] = dsp.apply_eq_and_gain(seg, env["vol"], env["low"], env["mid"], env["high"])


def _apply_song_effects(deck: np.ndarray, deck_start: int, t: TrackAnalysis, pl, effects) -> None:
    """In-song DJ effects (see mixing/moments.py). Only applied when the whole effect, with the
    audio it needs, lies inside this deck (transition previews don't include them)."""
    for e in effects:
        a = _s(pl.src_to_out(t.bar_time(e.bar - e.bars))) - deck_start
        b = _s(pl.src_to_out(t.bar_time(e.bar))) - deck_start
        beat = (b - a) // (4 * max(e.bars, 1))      # the real beat here, from the beat grid
        tail = TAIL_BARS.get(e.type, 0) * 4 * beat
        if a < 0 or b + tail > len(deck) or beat < _s(0.2):
            continue
        seg = deck[a:b]
        if e.type == "filter_build":
            deck[a:b] = dsp.filter_build(seg)
        elif e.type == "lowpass_dip":
            deck[a:b] = dsp.lowpass_dip(seg)
        elif e.type == "beat_roll":
            deck[a:b] = dsp.beat_roll(seg, beat)
        elif e.type == "echo_throw":
            deck[b:b + tail] += dsp.echo_throw(seg, beat, tail)


def build_deck(tracks: list[TrackAnalysis], transitions: list[Transition], lay: Layout, i: int,
               region: tuple[float, float] | None = None, cache: SourceCache | None = None,
               song_effects=None) -> tuple[int, np.ndarray]:
    """Render song i as it sounds in the mix (optionally only inside `region`, seconds).

    Returns (start sample on the mix timeline, audio).
    """
    cache = cache or _default_cache
    pl = lay.placements[i]
    t = tracks[i]
    src = cache.get(t.path)
    outgoing = transitions[i] if i < len(lay.windows) and i < len(transitions) else None
    echo = outgoing is not None and outgoing.type == "echo_out"
    tail_len = _s(ECHO_TAIL_BARS * 4 * 60 / t.bpm) if echo else 0

    r0, r1 = region if region else (pl.out_start, pl.out_end)
    r0, r1 = max(r0, pl.out_start), min(r1, pl.out_end)
    start = _s(r0)
    deck = np.zeros((max(_s(r1) - start, 0) + tail_len, CHANNELS), np.float32)
    for c in pl.chunks:
        if c.out1 <= r0 or c.out0 >= r1:
            continue
        o0, o1 = _s(c.out0), _s(c.out1)
        s0, s1 = _s(c.src0), min(_s(c.src1), len(src))
        if abs(c.ratio - 1) < 1e-4:
            # no stretch: copy just the needed part
            lo, hi = max(o0, start), min(o1, start + len(deck) - tail_len)
            seg = src[s0 + (lo - o0): s0 + (hi - o0)]
            deck[lo - start: lo - start + len(seg)] += seg
        else:
            # lead-in for atempo's timing shift, and a little extra tail so the end isn't starved
            lead = min(ATEMPO_LEAD, s0)
            seg = time_stretch(src[s0 - lead: min(s1 + 4096, len(src))], c.ratio, o1 - o0, lead=lead)
            lo, hi = max(o0, start), min(o1, start + len(deck) - tail_len)
            deck[lo - start: hi - start] += seg[lo - o0: hi - o0]
    deck *= np.float32(10 ** (pl.gain_db / 20))
    mine = [e for e in (song_effects or []) if e.track == i]
    if mine:
        _apply_song_effects(deck, start, t, pl, mine)

    if i > 0 and i - 1 < len(lay.windows):
        _apply_window(deck, start, lay.windows[i - 1], transitions[i - 1], "B")
        if transitions[i - 1].type == "echo_out" and start <= _s(lay.windows[i - 1].t0):
            dsp.fade(deck, n_in=int(0.004 * SR))
    if outgoing is not None and i < len(lay.windows):
        _apply_window(deck, start, lay.windows[i], outgoing, "A")
        if echo:
            body_end = len(deck) - tail_len
            if _s(r1) >= _s(pl.out_end):  # region reaches the cut point
                beat = _s(60 / t.bpm)
                dsp.fade(deck[:body_end], n_out=int(0.01 * SR))
                last_beat = deck[max(body_end - beat, 0):body_end].copy()
                deck[body_end:] += dsp.echo_tail(last_beat, beat, tail_len)
    elif i == len(tracks) - 1 and _s(r1) >= _s(pl.out_end):
        dsp.fade(deck, n_out=int(2.0 * SR))  # final song: short fade so the mix ends cleanly
    return start, deck


@dataclass
class TransitionAudio:
    start: int              # sample offset of these arrays on the mix timeline
    deck_a: np.ndarray
    deck_b: np.ndarray
    window: Window
    beats: np.ndarray | None = None  # song A's beats inside the window, seconds on the mix timeline

    @property
    def mix(self) -> np.ndarray:
        n = max(len(self.deck_a), len(self.deck_b))
        out = np.zeros((n, CHANNELS), np.float32)
        out[:len(self.deck_a)] += self.deck_a
        out[:len(self.deck_b)] += self.deck_b
        return out


def render_transition(tracks: list[TrackAnalysis], transitions: list[Transition], idx: int,
                      pad: float = 8.0, cache: SourceCache | None = None) -> TransitionAudio:
    """Render only the region around transition idx (A = song idx, B = song idx + 1)."""
    lay = layout(tracks, transitions, until=idx + 2)
    w = lay.windows[idx]
    r0, r1 = w.t0 - pad, w.t1 + pad
    start = _s(r0)
    n = _s(r1) - start
    decks = []
    for i in (idx, idx + 1):
        s, d = build_deck(tracks, transitions, lay, i, (r0, r1), cache)
        full = np.zeros((n, CHANNELS), np.float32)
        off = s - start
        m = min(len(d), n - off)
        if m > 0:
            full[off:off + m] = d[:m]
        decks.append(full)
    pl = lay.placements[idx]
    beats = np.array([pl.src_to_out(b) for b in tracks[idx].beats])
    beats = beats[(beats >= w.t0 - 1e-3) & (beats < w.t1 - 1e-3)]
    return TransitionAudio(start, decks[0], decks[1], w, beats)


def render_mix(tracks: list[TrackAnalysis], transitions: list[Transition], out_wav: str | os.PathLike,
               progress=None, cache: SourceCache | None = None, song_effects=None) -> Layout:
    """Render the full mix to a 24-bit WAV file."""
    cache = cache or SourceCache(size=2)
    lay = layout(tracks, transitions)
    total = _s(lay.duration) + 10 * SR  # room for an echo tail
    out_wav = Path(out_wav)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".f32", dir=out_wav.parent)
    os.close(fd)
    buf = None
    try:
        buf = np.memmap(tmp, dtype=np.float32, mode="w+", shape=(total, CHANNELS))
        last = 0
        for i in range(len(tracks)):
            if progress:
                progress(0.05 + 0.8 * i / len(tracks), f"Rendering song {i + 1} of {len(tracks)}")
            start, deck = build_deck(tracks, transitions, lay, i, None, cache, song_effects)
            end = min(start + len(deck), total)
            buf[start:end] += deck[:end - start]
            last = max(last, end)
        if progress:
            progress(0.88, "Mastering")
        limiter = dsp.Limiter()
        block = SR * 10
        with sf.SoundFile(str(out_wav), "w", SR, CHANNELS, subtype="PCM_24") as f:
            for pos in range(0, last, block):
                x = np.asarray(buf[pos:min(pos + block, last)])
                ahead = np.asarray(buf[pos + block: min(pos + block + 1024, last)])
                f.write(limiter.process(x, ahead))
    finally:
        # Windows can't delete a file that is still memory-mapped, and slices taken from the
        # memmap keep the mapping alive, so close it explicitly before removing the file.
        if buf is not None and getattr(buf, "_mmap", None) is not None:
            buf._mmap.close()
        buf = None
        try:
            os.remove(tmp)
        except OSError:
            pass
    if progress:
        progress(1.0, "Rendered")
    return lay


# ---------------------------------------------------------------- partial re-render (M7)
LIMIT_CHUNK = SR * 10          # render_mix limits in 10 s pieces; a splice on this grid matches it
SPLICE_XF = int(0.05 * SR)     # 50 ms crossfade where the new part rejoins the old file
MAX_PARTIAL_S = 20 * 60        # a bigger change is simply rendered in full


def _tkey(t: Transition) -> tuple:
    return (t.type, t.bars, t.a_out_bar, t.b_in_bar, t.b_bars, round(t.nudge_ms, 1))


def _fx_by_track(fx) -> dict[int, list]:
    d: dict[int, list] = {}
    for e in fx or []:
        d.setdefault(e.track, []).append((e.type, e.bar, e.bars))
    return {k: sorted(v) for k, v in d.items()}


def update_mix(tracks: list[TrackAnalysis], old_trs: list[Transition], old_fx, new_trs: list[Transition], new_fx,
               wav: str | os.PathLike, progress=None, cache: SourceCache | None = None) -> dict | None:
    """Re-render only the part of an existing mix WAV that changed between two plans (same song order).

    Everything before the first change is kept as it is. The changed part is rendered (with
    10 s of limiter warm-up on render_mix's own block grid, so it joins seamlessly), and the rest
    is the old audio moved by the change in length, joined with a 50 ms crossfade while only one
    song is playing. Returns None when a full render is needed instead.
    """
    wav = Path(wav)
    if len(old_trs) != len(new_trs) or len(new_trs) != len(tracks) - 1 or not wav.exists():
        return None
    J = [j for j in range(len(new_trs)) if _tkey(old_trs[j]) != _tkey(new_trs[j])]
    fo, fn = _fx_by_track(old_fx), _fx_by_track(new_fx)
    F = {k for k in set(fo) | set(fn) if fo.get(k) != fn.get(k)}
    D = set(F)
    for j in J:
        D |= {j, j + 1}
    if not D:
        return {"changed": False}
    lo, hi = min(D), max(D)
    old_lay, new_lay = layout(tracks, old_trs), layout(tracks, new_trs)

    # first moment that differs (everything earlier is the same on both timelines)
    times = []
    for j in J:
        times += [old_lay.windows[j].t0, new_lay.windows[j].t0]
    for k in F:
        for lay_, fx in ((old_lay, old_fx), (new_lay, new_fx)):
            for e in fx or []:
                if e.track == k:
                    times.append(lay_.placements[k].src_to_out(tracks[k].bar_time(e.bar - e.bars)))
    S = (max(_s(min(times) - 0.5), 0) // LIMIT_CHUNK) * LIMIT_CHUNK
    W0 = max(S - LIMIT_CHUNK, 0)

    suffix = hi < len(new_trs)
    d = 0
    if suffix:
        # rejoin the old file 1 s before transition `hi` (unchanged), where song `hi` plays alone, unstretched
        P = _s(new_lay.windows[hi].t0 - 1.0)
        chunks = []
        for lay_ in (old_lay, new_lay):
            c = lay_.placements[hi].chunks[-1]
            if abs(c.ratio - 1) > 1e-4 or c.out0 > lay_.windows[hi].t0 - 2.5:
                return None
            chunks.append(c)
        # how far the same source sample moved on the mix timeline (exactly as build_deck places it)
        d = (_s(chunks[1].out0) - _s(chunks[1].src0)) - (_s(chunks[0].out0) - _s(chunks[0].src0))
        R_end = P + SPLICE_XF + SR
        if P - d < 0 or P <= S:
            return None
    else:
        R_end = None
    if (R_end or _s(new_lay.duration) + 10 * SR) - W0 > MAX_PARTIAL_S * SR:
        return None

    # render every song that sounds inside [W0, R_end)
    cache = cache or SourceCache(size=3)
    pieces, last = [], 0
    todo = [i for i in range(len(tracks))
            if _s(new_lay.placements[i].out_end) + 12 * SR > W0 and (R_end is None or _s(new_lay.placements[i].out_start) < R_end)]
    for n, i in enumerate(todo):
        if progress:
            progress(0.05 + 0.7 * n / len(todo), f"Re-rendering song {i + 1}")
        start, deck = build_deck(tracks, new_trs, new_lay, i, None, cache, new_fx)
        pieces.append((start, deck))
        last = max(last, start + len(deck))
    if R_end is None:
        R_end = P = last
    buf = np.zeros((R_end - W0, CHANNELS), np.float32)
    for start, deck in pieces:
        a, b = max(start, W0), min(start + len(deck), R_end)
        if b > a:
            buf[a - W0:b - W0] += deck[a - start:b - start]
    pieces = None

    if progress:
        progress(0.8, "Mastering the changed part")
    limiter = dsp.Limiter()
    out = np.empty_like(buf)
    for pos in range(0, len(buf), LIMIT_CHUNK):
        x = buf[pos:pos + LIMIT_CHUNK]
        out[pos:pos + len(x)] = limiter.process(x, buf[pos + LIMIT_CHUNK: pos + LIMIT_CHUNK + 1024])

    tmp = wav.with_name(wav.stem + ".partial.wav")
    block = SR * 30
    with sf.SoundFile(str(wav)) as fin, sf.SoundFile(str(tmp), "w", SR, CHANNELS, subtype="PCM_24") as fout:
        for pos in range(0, S, block):                      # unchanged start
            fout.write(fin.read(min(block, S - pos), dtype="float32"))
        fout.write(out[S - W0:P - W0])                      # the changed part
        if suffix:
            fin.seek(P - d)
            old = fin.read(SPLICE_XF, dtype="float32")
            new = out[P - W0:P - W0 + len(old)]
            ramp = np.linspace(0, 1, len(old), dtype=np.float32)[:, None]
            fout.write(new * (1 - ramp) + old * ramp)
            while True:                                     # the rest, moved by d samples
                x = fin.read(block, dtype="float32")
                if not len(x):
                    break
                fout.write(x)
    os.replace(tmp, wav)
    if progress:
        progress(1.0, "Rendered")
    return {"changed": True, "from": round(S / SR, 2), "to": round(P / SR, 2),
            "rendered_seconds": round((R_end - W0) / SR, 1)}
