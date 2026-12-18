"""DJ effects inside the songs ("moments"), so a mix is more than song, transition, song.

Every 1-3 minutes (setting `song_effects`), on a phrase start in the body of a song and well
away from any transition, the planner picks one effect that suits that spot:

  echo_throw    the end of a sung line echoes over the start of the next phrase
  filter_build  a rising high-pass sweep that snaps back to full range on the phrase start
  beat_roll     the last beat stutters (1/2, 1/4, 1/8 beat) into the phrase start
  lowpass_dip   the music goes 'underwater' for a few bars and opens up on the phrase start

A transition counts as a moment too, so effects fill the gaps between transitions.
Placement is deterministic for the same songs and settings.
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass

import numpy as np

from ..analysis.analyzer import TrackAnalysis
from .plan import Layout, Transition, body_start_bar
from .styles import SONG_FX_GAPS, SONG_FX_LABELS, MixSettings

EFFECT_BARS = {"echo_throw": 1, "filter_build": 4, "beat_roll": 1, "lowpass_dip": 4}
TAIL_BARS = {"echo_throw": 2}
CLEARANCE_BARS = 8          # keep effects this far from transitions and song edges


@dataclass
class SongEffect:
    track: int      # index in the ordered track list
    type: str
    bar: int        # phrase start where the effect resolves (the 'drop')
    bars: int       # bars before `bar` the effect covers
    reason: str

    @property
    def label(self) -> str:
        return SONG_FX_LABELS.get(self.type, self.type)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["label"] = self.label
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "SongEffect":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def _mean(values: list[float], a: int, b: int) -> float:
    seg = values[max(a, 0):max(b, a + 1)]
    return float(np.mean(seg)) if seg else 0.0


def _allowed_bars(tracks: list[TrackAnalysis], transitions: list[Transition], i: int) -> tuple[int, int]:
    """Bars of song i where an effect may resolve (inclusive range)."""
    t = tracks[i]
    prev = transitions[i - 1] if i > 0 and i - 1 < len(transitions) else None
    lo = (body_start_bar(prev) if prev else max(t.intro_end_bar, 0)) + CLEARANCE_BARS
    end = transitions[i].a_out_bar if i < len(transitions) else t.outro_start_bar
    hi = min(end, t.n_bars) - CLEARANCE_BARS
    return lo + max(EFFECT_BARS.values()), hi - max(TAIL_BARS.values())


def _choose_type(t: TrackAnalysis, bar: int, weights: dict[str, float], previous: str | None,
                 rng: np.random.Generator) -> tuple[str, str]:
    v_end = _mean(t.bar_vocal, bar - 1, bar)
    e_before = _mean(t.bar_energy, bar - 4, bar)
    e_after = _mean(t.bar_energy, bar, bar + 4)
    rise = max(0.0, e_after - e_before)
    score = {
        "echo_throw": 0.4 + 1.0 * v_end,
        "filter_build": 0.5 + 2.0 * rise + 0.3 * e_after,
        "beat_roll": 0.4 + 0.8 * (1 - v_end) + 0.3 * e_after,
        "lowpass_dip": 0.5 + 0.4 * e_after,
    }
    best, best_s = None, -1e9
    for k, s in score.items():
        w = weights.get(k, 0.0)
        if w <= 0:
            continue
        s = s * w - (0.6 if k == previous else 0.0) + rng.uniform(0, 0.3)
        if s > best_s:
            best, best_s = k, s
    reasons = {
        "echo_throw": "the vocal line ends here, so it echoes into the next section"
        if v_end > 0.5 else "echo on the last beat of the phrase, ringing into the next section",
        "filter_build": "the music lifts here, so a filter build makes the next section land harder"
        if rise > 0.1 else "a filter build marks the start of a new section",
        "beat_roll": "a drum roll into the next section (no vocal is cut)"
        if v_end < 0.4 else "a quick roll into the next section",
        "lowpass_dip": "a short 'underwater' dip that opens up on the next section",
    }
    return best, reasons[best]


def plan_song_effects(tracks: list[TrackAnalysis], transitions: list[Transition], lay: Layout,
                      settings: MixSettings) -> list[SongEffect]:
    gaps = SONG_FX_GAPS.get(settings.song_effects)
    if not gaps:
        return []
    weights = settings.song_fx_weights()
    if not any(w > 0 for w in weights.values()):
        return []
    seed = int(hashlib.sha1(("|".join(t.fingerprint for t in tracks) + settings.style).encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)

    # every phrase start where an effect may land, with its time on the mix
    cands = []
    for i, t in enumerate(tracks):
        lo, hi = _allowed_bars(tracks, transitions, i)
        pl = lay.placements[i]
        for bar in t.phrase_starts():
            if lo <= bar <= hi:
                cands.append((pl.src_to_out(t.bar_time(bar)), i, bar))
    cands.sort()
    trans_times = sorted(w.t0 for w in lay.windows)

    effects: list[SongEffect] = []
    last, previous = 0.0, None
    gmin, gmax = gaps
    while True:
        target = last + rng.uniform(gmin, gmax)
        nxt = next((x for x in trans_times if x > last + 1e-6), None)
        if nxt is not None and nxt <= target:
            last = nxt          # the transition is this moment
            continue
        pool = [c for c in cands if last + gmin <= c[0] and (nxt is None or c[0] <= nxt - 0.75 * gmin)]
        if not pool:
            if nxt is None:
                break
            last = nxt
            continue
        time, i, bar = min(pool, key=lambda c: abs(c[0] - target))
        kind, why = _choose_type(tracks[i], bar, weights, previous, rng)
        if kind is None:
            break
        effects.append(SongEffect(i, kind, bar, EFFECT_BARS[kind], why))
        last, previous = time, kind
    return effects
