"""Mix plan data model, timeline layout and transition candidate generation."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np

from ..analysis.analyzer import TrackAnalysis
from ..analysis.key import camelot_distance
from .ordering import tempo_match
from .styles import TYPE_LABELS, MixSettings

GLIDE_BARS = 4          # bars used to glide the incoming track back to its own tempo
MIN_PLAY_BARS = 8       # a song plays at least this many bars on its own
ECHO_TAIL_BARS = 2
BEATMATCH_EPS = 0.003   # below this tempo difference we do not stretch at all
MAX_EDIT_STRETCH = 0.10 # a hand-made blend may stretch further than a style allows, but not more than this


@dataclass
class Transition:
    type: str
    bars: int               # overlap length in bars of the outgoing track (0 for echo_out)
    a_out_bar: int          # outgoing track: bar where the transition starts
    b_in_bar: int           # incoming track: bar where it enters
    b_bars: int             # incoming bars covered by the overlap
    ratio: float            # incoming playback-speed factor during the overlap
    stretch: float          # |tempo change| as a fraction
    key_distance: int
    rule_score: float
    reason: str
    score: float | None = None          # quality score 0..100 after listening analysis
    issues: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    locked: bool = False
    variant: int = 0
    nudge_ms: float = 0.0   # fine alignment of the incoming song found by listening
    edited: bool = False    # set by the DJ in the transition editor

    @property
    def a_end_bar(self) -> int:
        return self.a_out_bar + self.bars

    @property
    def label(self) -> str:
        return TYPE_LABELS.get(self.type, self.type)

    def signature(self) -> tuple:
        return (self.type, self.bars, self.a_out_bar, self.b_in_bar)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["label"] = self.label
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Transition":
        d = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**d)


@dataclass
class Chunk:
    src0: float   # seconds in the source file
    src1: float
    out0: float   # seconds in the mix
    out1: float

    @property
    def ratio(self) -> float:
        return (self.src1 - self.src0) / max(self.out1 - self.out0, 1e-9)


@dataclass
class Placement:
    track: int                  # index into the ordered track list
    chunks: list[Chunk]
    gain_db: float

    @property
    def out_start(self) -> float:
        return self.chunks[0].out0

    @property
    def out_end(self) -> float:
        return self.chunks[-1].out1

    def src_to_out(self, t: float) -> float:
        for c in self.chunks:
            if t <= c.src1 or c is self.chunks[-1]:
                t = max(t, c.src0)
                return c.out0 + (t - c.src0) / c.ratio
        return self.out_end


@dataclass
class Window:
    """Where a transition happens on the mix timeline."""
    t0: float
    t1: float
    beat: float     # outgoing beat length, seconds


@dataclass
class Layout:
    placements: list[Placement]
    windows: list[Window]

    @property
    def duration(self) -> float:
        return max(p.out_end for p in self.placements)


def layout(tracks: list[TrackAnalysis], transitions: list[Transition], until: int | None = None) -> Layout:
    """Place every track on the mix timeline. `until` stops after that many tracks (for previews)."""
    n = len(tracks) if until is None else min(until, len(tracks))
    placements: list[Placement] = []
    windows: list[Window] = []
    for i in range(n):
        t = tracks[i]
        last = i == len(tracks) - 1 or i >= len(transitions)
        if last:
            src_end = t.duration
        else:
            tr = transitions[i]
            src_end = t.bar_time(tr.a_out_bar if tr.type == "echo_out" else tr.a_end_bar)
        src_end = min(src_end, t.duration)

        if i == 0:
            start_src = 0.0
            chunks = [Chunk(start_src, src_end, 0.0, src_end - start_src)]
        else:
            a, pa, tr = tracks[i - 1], placements[i - 1], transitions[i - 1]
            t0 = pa.src_to_out(a.bar_time(tr.a_out_bar))
            nudge = tr.nudge_ms / 1000.0
            b0 = max(t.bar_time(tr.b_in_bar) + nudge, 0.0)
            chunks = []
            if tr.type == "echo_out":
                chunks.append(Chunk(b0, src_end, t0, t0 + (src_end - b0)))
                windows.append(Window(t0, t0 + ECHO_TAIL_BARS * 4 * 60 / a.bpm, 60 / a.bpm))
            else:
                t1 = pa.src_to_out(a.bar_time(tr.a_end_bar))
                b1 = t.bar_time(tr.b_in_bar + tr.b_bars) + nudge
                chunks.append(Chunk(b0, b1, t0, t1))
                windows.append(Window(t0, t1, 60 / a.bpm))
                ratio = (b1 - b0) / (t1 - t0)
                cur_src, cur_out, bar = b1, t1, tr.b_in_bar + tr.b_bars
                if abs(ratio - 1) > BEATMATCH_EPS:
                    for k in range(GLIDE_BARS):
                        r = ratio + (1 - ratio) * (k + 1) / (GLIDE_BARS + 1)
                        nxt = t.bar_time(bar + 1) + nudge
                        if nxt >= src_end:
                            break
                        chunks.append(Chunk(cur_src, nxt, cur_out, cur_out + (nxt - cur_src) / r))
                        cur_out += (nxt - cur_src) / r
                        cur_src, bar = nxt, bar + 1
                if src_end > cur_src + 1e-6:
                    chunks.append(Chunk(cur_src, src_end, cur_out, cur_out + (src_end - cur_src)))
        placements.append(Placement(i, chunks, t.gain_db))
    return Layout(placements, windows)


def body_start_bar(tr: Transition | None) -> int:
    """First bar of the incoming track that plays at its own tempo after transition `tr`."""
    if tr is None:
        return 0
    if tr.type == "echo_out":
        return tr.b_in_bar
    return tr.b_in_bar + tr.b_bars + GLIDE_BARS


def _mean(values: list[float], a: int, b: int) -> float:
    seg = values[max(a, 0):max(b, a + 1)]
    return float(np.mean(seg)) if seg else 0.0


def candidates(a: TrackAnalysis, b: TrackAnalysis, settings: MixSettings, prev: Transition | None,
               desired_end_bar: int | None) -> list[Transition]:
    """All sensible ways to mix A into B, best first, each with a written reason."""
    m, stretch = tempo_match(a.bpm, b.bpm)
    kd = camelot_distance(a.camelot, b.camelot)
    can_beatmatch = stretch <= settings.preset.max_stretch
    min_out = body_start_bar(prev) + MIN_PLAY_BARS
    vocal_w = {"avoid": 1.4, "auto": 0.6, "instrumental": 1.0, "vocal": 0.15}[settings.vocals]

    base_bars = settings.bars
    lengths = sorted({max(2, base_bars // 2), base_bars, min(64, base_bars * 2)})
    a_phrases = [s for s in a.phrase_starts() if s >= min_out]
    if not a_phrases:  # very short song: allow any bar after the minimum
        a_phrases = list(range(min_out, max(min_out + 1, a.n_bars - 2)))
    b_limit = max(b.intro_end_bar + 8, b.n_bars // 4)
    b_phrases = [s for s in b.phrase_starts() if s <= b_limit][:4] or [0]

    if desired_end_bar is None:
        desired_end_bar = a.n_bars
    out: list[Transition] = []

    for ttype in ("eq_blend", "filter", "crossfade", "echo_out"):
        tw = settings.type_weight(ttype)
        if tw <= 0:
            continue
        if ttype != "echo_out" and not can_beatmatch:
            continue
        for L in (lengths if ttype != "echo_out" else [0]):
            Lb = int(round(L / m)) if L else 0
            for s in a_phrases:
                e = s + L
                if e > a.n_bars:
                    continue
                for bi in b_phrases:
                    if bi + Lb + GLIDE_BARS + MIN_PLAY_BARS > b.n_bars:
                        continue
                    score, why = 1.0, []
                    score += 0.25 * tw
                    dist = abs(e - desired_end_bar) / 8
                    score -= 0.07 * dist
                    if ttype == "echo_out":
                        # B should land on something strong; A should not be cut mid-vocal phrase
                        b_hit = _mean(b.bar_energy, bi, bi + 2)
                        a_voc = _mean(a.bar_vocal, s - 1, s)
                        score += 0.3 * b_hit - 1.0 * a_voc * vocal_w
                        # A DJ blends when the tempos allow it; an echo-out then is a stylistic choice.
                        if can_beatmatch:
                            score -= 0.45
                        score -= 0.004 * max(0, bi - b.intro_end_bar)  # don't throw away much of B
                        if not can_beatmatch:
                            score += 0.3
                            why.append(f"tempos are {stretch * 100:.0f}% apart, too far to beatmatch cleanly, so A echoes out and B drops in")
                        elif kd >= 3:
                            why.append(f"keys clash ({a.camelot} → {b.camelot}), so a clean echo-out avoids a long off-key blend")
                        else:
                            why.append("a clean echo-out keeps the energy up")
                        if b_hit > 0.7:
                            why.append("B enters on a strong phrase")
                        ratio = 1.0
                    else:
                        v_overlap = float(np.mean([min(_mean(a.bar_vocal, s + k, s + k + 1),
                                                       _mean(b.bar_vocal, bi + int(k / m), bi + int(k / m) + 1))
                                                   for k in range(L)]))
                        b_voc = _mean(b.bar_vocal, bi, bi + Lb)
                        a_en = _mean(a.bar_energy, s, e)
                        b_en = _mean(b.bar_energy, bi, bi + Lb)
                        score -= vocal_w * 1.2 * v_overlap
                        if settings.vocals == "instrumental":
                            score -= 0.5 * b_voc
                        score -= 2.0 * stretch
                        key_pen = 0.12 * max(0, kd - 1) * (L / 16)
                        if ttype == "filter":
                            key_pen *= 0.5   # filters hide most of the harmonic clash
                        score -= key_pen
                        score -= 0.12 * b_en + 0.08 * a_en
                        score -= 0.04 * abs(np.log2(L / base_bars)) * 4
                        if v_overlap < 0.15:
                            why.append("no vocals clash in the overlap")
                        elif v_overlap > 0.4:
                            why.append("some vocal overlap (best available spot)")
                        if e >= a.outro_start_bar - 2:
                            why.append("A is in its outro")
                        if b_en < 0.55:
                            why.append("B's intro is light enough to blend under A")
                        if kd <= 1:
                            why.append(f"keys are compatible ({a.camelot} → {b.camelot})")
                        elif kd >= 3:
                            why.append(f"keys clash ({a.camelot} → {b.camelot})" + (", the filter hides most of it" if ttype == "filter"
                                                                              else ", kept short" if L <= 8 else ""))
                        if stretch > BEATMATCH_EPS:
                            why.append(f"B is time-stretched {stretch * 100:.1f}% to lock the beats")
                        ratio = (b.bar_time(bi + Lb) - b.bar_time(bi)) / max(a.bar_time(e) - a.bar_time(s), 1e-6)
                    out.append(Transition(
                        type=ttype, bars=L, a_out_bar=s, b_in_bar=bi, b_bars=Lb, ratio=round(ratio, 5),
                        stretch=round(stretch, 4), key_distance=kd, rule_score=round(score, 4),
                        reason="; ".join(why) or "best phrase-aligned option",
                    ))
    out.sort(key=lambda t: -t.rule_score)
    return out


def desired_end_bars(tracks: list[TrackAnalysis], settings: MixSettings) -> list[int | None]:
    """Where each song should hand over, from the target duration (None = play it fully)."""
    if not settings.target_minutes:
        return [None] * len(tracks)
    total = sum(t.duration for t in tracks)
    overlap = (len(tracks) - 1) * settings.bars * 4 * 60 / np.mean([t.bpm for t in tracks])
    target = settings.target_minutes * 60 + overlap
    scale = min(1.0, target / total)
    res: list[int | None] = []
    for t in tracks:
        res.append(int(t.n_bars * scale))
    return res


# ---------------------------------------------------------------- hand-made transitions (editor)
def edit_limits(a: TrackAnalysis, b: TrackAnalysis, prev: Transition | None, ttype: str, bars: int) -> dict:
    """The range of cue points that still give a valid transition of this type and length."""
    m, stretch = tempo_match(a.bpm, b.bpm)
    L = 0 if ttype == "echo_out" else bars
    Lb = int(round(L / m)) if L else 0
    a_min = body_start_bar(prev) + MIN_PLAY_BARS
    a_max = a.n_bars - max(L, 1)
    b_max = b.n_bars - Lb - (0 if ttype == "echo_out" else GLIDE_BARS) - MIN_PLAY_BARS
    return {"a_min": a_min, "a_max": a_max, "b_min": 0, "b_max": b_max, "b_bars": Lb,
            "stretch": round(stretch, 4), "can_blend": stretch <= MAX_EDIT_STRETCH}


def build_transition(a: TrackAnalysis, b: TrackAnalysis, prev: Transition | None, ttype: str, bars: int,
                     a_out_bar: int, b_in_bar: int, nudge_ms: float = 0.0) -> Transition:
    """A transition exactly as the DJ asked for it. Raises ValueError (in plain words) if it can't work."""
    if ttype not in TYPE_LABELS:
        raise ValueError(f"Unknown transition type '{ttype}'")
    if ttype != "echo_out" and not 1 <= bars <= 64:
        raise ValueError("A blend must be 1 to 64 bars long")
    lim = edit_limits(a, b, prev, ttype, bars)
    if ttype != "echo_out" and not lim["can_blend"]:
        raise ValueError(f"The tempos are {lim['stretch'] * 100:.0f}% apart, too far to blend; use Echo out + drop")
    if not lim["a_min"] <= a_out_bar <= lim["a_max"]:
        raise ValueError(f"Song A can start leaving between bar {lim['a_min']} and bar {lim['a_max']}")
    if not 0 <= b_in_bar <= lim["b_max"]:
        raise ValueError(f"Song B can come in between bar 0 and bar {lim['b_max']}")
    if abs(nudge_ms) > 250:
        raise ValueError("Beat nudge must be within ±250 ms")
    m, stretch = tempo_match(a.bpm, b.bpm)
    L = 0 if ttype == "echo_out" else int(bars)
    Lb = lim["b_bars"]
    ratio = 1.0
    if L:
        ratio = (b.bar_time(b_in_bar + Lb) - b.bar_time(b_in_bar)) / max(a.bar_time(a_out_bar + L) - a.bar_time(a_out_bar), 1e-6)
    notes = ["set by you"]
    if a_out_bar not in a.phrase_starts():
        notes.append("song A leaves off a phrase start")
    if b_in_bar not in b.phrase_starts():
        notes.append("song B comes in off a phrase start")
    return Transition(type=ttype, bars=L, a_out_bar=int(a_out_bar), b_in_bar=int(b_in_bar), b_bars=Lb,
                      ratio=round(ratio, 5), stretch=round(stretch, 4),
                      key_distance=camelot_distance(a.camelot, b.camelot), rule_score=0.0,
                      reason="; ".join(notes), nudge_ms=round(float(nudge_ms), 1), edited=True, locked=True)
