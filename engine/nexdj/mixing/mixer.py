"""The AI mixing pipeline: order -> plan transitions -> listen -> fix."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..analysis.analyzer import TrackAnalysis
from ..quality.checker import evaluate, grade
from ..render.renderer import SourceCache, render_transition
from .ordering import order_tracks
from .moments import SongEffect, plan_song_effects
from .plan import Transition, body_start_bar, candidates, desired_end_bars, layout
from .styles import MixSettings

FIX_THRESHOLD = 78.0     # below this the fixer tries alternatives
MAX_TRIES = 4            # candidates listened to per transition when fixing


@dataclass
class MixPlan:
    order: list[str]                      # fingerprints in play order
    settings: dict
    transitions: list[Transition]
    quality: float | None = None
    log: list[str] = field(default_factory=list)
    song_effects: list[SongEffect] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"order": self.order, "settings": self.settings, "quality": self.quality, "log": self.log,
                "transitions": [t.to_dict() for t in self.transitions],
                "song_effects": [e.to_dict() for e in self.song_effects]}

    @classmethod
    def from_dict(cls, d: dict) -> "MixPlan":
        return cls(order=d["order"], settings=d["settings"], quality=d.get("quality"), log=d.get("log", []),
                   transitions=[Transition.from_dict(t) for t in d["transitions"]],
                   song_effects=[SongEffect.from_dict(e) for e in d.get("song_effects", [])])

    def refresh_song_effects(self, tracks: list[TrackAnalysis]) -> None:
        """Re-place the in-song effects (after the transitions changed)."""
        settings = MixSettings.from_dict(self.settings)
        self.song_effects = plan_song_effects(tracks, self.transitions, layout(tracks, self.transitions), settings)


def _distinct(cands: list[Transition], limit: int) -> list[Transition]:
    """Pick up to `limit` meaningfully different candidates (type/length/position)."""
    picked: list[Transition] = []
    seen: set = set()
    for c in cands:
        key = (c.type, c.bars, c.a_out_bar // 8, c.b_in_bar)
        if key in seen:
            continue
        seen.add(key)
        picked.append(c)
        if len(picked) >= limit:
            break
    return picked


def _listen(tracks, transitions, idx, cache) -> dict:
    ta = render_transition(tracks, transitions, idx, cache=cache)
    return evaluate(ta, transitions[idx], tracks[idx], tracks[idx + 1])


def _fine_align(tracks, trial, idx, cand, cache, log) -> None:
    """If the beats are measurably apart, shift the incoming song by the measured offset and re-check."""
    m = cand.metrics
    off = m.get("beat_offset_ms")
    if off is None or abs(off) < 6 or m.get("beat_confidence", 0) < 2.0:
        return
    old = (cand.nudge_ms, cand.score, cand.issues, cand.metrics)
    cand.nudge_ms = round(cand.nudge_ms - off, 1)
    res = _listen(tracks, trial, idx, cache)
    if res["metrics"].get("part_beat", 0) > old[3].get("part_beat", 0) and res["score"] >= old[1]:
        cand.score, cand.issues, cand.metrics = res["score"], res["issues"], res["metrics"]
        log.append(f"Transition {idx + 1}: shifted the incoming song {-off:+.0f} ms to lock the beats")
    else:
        cand.nudge_ms, cand.score, cand.issues, cand.metrics = old


def _choose(tracks, transitions, idx, cands, cache, log, exclude=frozenset()) -> Transition:
    """Listen to the best-ranked candidates and keep the one that sounds best."""
    best: Transition | None = None
    pool = [c for c in _distinct(cands, MAX_TRIES * 3) if c.signature() not in exclude]
    for n, cand in enumerate(pool[:MAX_TRIES]):
        trial = transitions[:idx] + [cand]
        res = _listen(tracks, trial, idx, cache)
        cand.score, cand.issues, cand.metrics = res["score"], res["issues"], res["metrics"]
        _fine_align(tracks, trial, idx, cand, cache, log)
        if best is None or cand.score > best.score:
            best = cand
        if cand.score >= FIX_THRESHOLD:
            break
        log.append(f"Transition {idx + 1}: option {n + 1} ({cand.label}) scored {cand.score:.0f}, trying another")
    if best is None:
        raise ValueError(f"No valid transition between song {idx + 1} and {idx + 2}")
    return best


def create_mix(tracks: list[TrackAnalysis], settings: MixSettings, progress=None,
               cache: SourceCache | None = None, locked: dict[tuple[str, str], dict] | None = None
               ) -> tuple[list[TrackAnalysis], MixPlan]:
    """Order the songs, plan every transition and quality-check it. Returns (ordered tracks, plan).

    `locked` maps (from fingerprint, to fingerprint) -> transition dict the DJ locked; it is kept
    whenever those two songs are still next to each other and it still fits.
    """
    if len(tracks) < 2:
        raise ValueError("Add at least two songs to make a mix")
    cache = cache or SourceCache(size=3)
    locked = locked or {}
    order = order_tracks(tracks, settings)
    ordered = [tracks[i] for i in order]
    desired = desired_end_bars(ordered, settings)
    transitions: list[Transition] = []
    log: list[str] = []
    for i in range(len(ordered) - 1):
        if progress:
            progress(0.05 + 0.9 * i / (len(ordered) - 1), f"Planning transition {i + 1} of {len(ordered) - 1}")
        prev = transitions[i - 1] if i else None
        keep = locked.get((ordered[i].fingerprint, ordered[i + 1].fingerprint))
        if keep and keep["a_out_bar"] >= body_start_bar(prev) + 8:
            transitions.append(Transition.from_dict(keep))
            log.append(f"Transition {i + 1}: kept your locked transition")
            continue
        cands = candidates(ordered[i], ordered[i + 1], settings, prev, desired[i])
        transitions.append(_choose(ordered, transitions, i, cands, cache, log))
    plan = MixPlan([t.fingerprint for t in ordered], settings.to_dict(), transitions, log=log)
    plan.quality = overall(plan)
    plan.refresh_song_effects(ordered)
    if plan.song_effects:
        log.append(f"Added {len(plan.song_effects)} DJ effects inside the songs")
    if progress:
        progress(1.0, "Mix ready")
    return ordered, plan


def overall(plan: MixPlan) -> float | None:
    scores = [t.score for t in plan.transitions if t.score is not None]
    if not scores:
        return None
    # the weakest transition matters more than the average
    return round(0.7 * sum(scores) / len(scores) + 0.3 * min(scores), 1)


def regenerate(tracks: list[TrackAnalysis], plan: MixPlan, idx: int, cache: SourceCache | None = None,
               overrides: dict | None = None) -> MixPlan:
    """Replace transition idx with a different good option; repair later ones only if they became invalid."""
    cache = cache or SourceCache(size=3)
    settings = MixSettings.from_dict(plan.settings)
    trs = plan.transitions
    cur = trs[idx]
    if cur.locked:
        raise ValueError("This transition is locked. Unlock it to regenerate.")
    desired = desired_end_bars(tracks, settings)
    prev = trs[idx - 1] if idx else None
    cands = candidates(tracks[idx], tracks[idx + 1], settings, prev, desired[idx])
    overrides = overrides or {}
    if overrides.get("type"):
        cands = [c for c in cands if c.type == overrides["type"]]
    if overrides.get("bars"):
        cands = [c for c in cands if c.bars == int(overrides["bars"])] or cands
    if not cands:
        raise ValueError("No option fits that request between these songs")
    exclude = frozenset() if overrides else frozenset({cur.signature()})
    # walk further down the list each time the user asks again
    skip = (cur.variant + 1) if not overrides else 0
    pool = _distinct([c for c in cands if c.signature() not in exclude], 50)
    pool = pool[skip % max(len(pool), 1):] + pool[: skip % max(len(pool), 1)]
    log = plan.log
    new = _choose(tracks, trs, idx, pool, cache, log)
    new.variant = cur.variant + 1
    trs[idx] = new
    _repair_after(tracks, trs, idx, settings, cache, log)
    plan.quality = overall(plan)
    plan.refresh_song_effects(tracks)
    return plan


def _repair_after(tracks, trs, idx, settings, cache, log) -> None:
    """If changing transition idx moved song idx+1's body past its own out-point, re-plan the next one."""
    if idx + 1 >= len(trs):
        return
    nxt = trs[idx + 1]
    if nxt.a_out_bar >= body_start_bar(trs[idx]) + 8:
        # still valid; re-listen because its neighbour changed
        res = _listen(tracks, trs, idx + 1, cache)
        nxt.score, nxt.issues, nxt.metrics = res["score"], res["issues"], res["metrics"]
        return
    desired = desired_end_bars(tracks, settings)
    cands = candidates(tracks[idx + 1], tracks[idx + 2], settings, trs[idx], desired[idx + 1])
    trs[idx + 1] = _choose(tracks, trs, idx + 1, cands, cache, log)
    log.append(f"Transition {idx + 2} was re-planned because transition {idx + 1} changed")


def describe(tracks: list[TrackAnalysis], plan: MixPlan) -> dict:
    """Timeline-friendly description of the plan for the UI."""
    lay = layout(tracks, plan.transitions)
    songs = []
    for t, p in zip(tracks, lay.placements):
        songs.append({"fingerprint": t.fingerprint, "title": t.title, "bpm": t.bpm, "camelot": t.camelot,
                      "key": t.key, "energy": t.energy, "start": round(p.out_start, 3), "end": round(p.out_end, 3),
                      "src_start": round(p.chunks[0].src0, 3), "src_end": round(p.chunks[-1].src1, 3)})
    trs = []
    for i, (t, w) in enumerate(zip(plan.transitions, lay.windows)):
        d = t.to_dict()
        d.update(index=i, start=round(w.t0, 3), end=round(w.t1, 3), grade=grade(t.score),
                 from_title=tracks[i].title, to_title=tracks[i + 1].title)
        trs.append(d)
    fx = []
    for e in plan.song_effects:
        if not 0 <= e.track < len(tracks):
            continue
        t, pl = tracks[e.track], lay.placements[e.track]
        d = e.to_dict()
        d.update(start=round(pl.src_to_out(t.bar_time(e.bar - e.bars)), 3), at=round(pl.src_to_out(t.bar_time(e.bar)), 3),
                 song=t.title)
        fx.append(d)
    return {"duration": round(lay.duration, 2), "quality": plan.quality, "songs": songs, "transitions": trs,
            "effects": fx, "settings": plan.settings, "log": plan.log[-30:]}
