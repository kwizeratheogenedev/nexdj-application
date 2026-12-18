"""Mix settings and style presets.

A style is a set of musical preferences, not hard-coded behaviour: the planner
scores every candidate transition and the style only shifts those scores.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

TRANSITION_TYPES = ("eq_blend", "filter", "crossfade", "echo_out")

TYPE_LABELS = {
    "eq_blend": "EQ blend (bass swap)",
    "filter": "Filter sweep",
    "crossfade": "Crossfade",
    "echo_out": "Echo out + drop",
}


@dataclass
class StylePreset:
    label: str
    bars: int                       # default overlap length
    type_weights: dict[str, float]  # preference 0..1 per transition type
    max_stretch: float              # largest tempo change we accept for beatmatching (fraction)


STYLES: dict[str, StylePreset] = {
    "smooth":      StylePreset("Smooth", 16, {"eq_blend": 1.0, "crossfade": 0.6, "filter": 0.4, "echo_out": 0.1}, 0.06),
    "club":        StylePreset("Club", 16, {"eq_blend": 1.0, "filter": 0.6, "crossfade": 0.2, "echo_out": 0.3}, 0.07),
    "high_energy": StylePreset("High Energy", 8, {"filter": 1.0, "eq_blend": 0.7, "echo_out": 0.6, "crossfade": 0.1}, 0.08),
    "afrobeat":    StylePreset("Afrobeat", 16, {"eq_blend": 1.0, "crossfade": 0.5, "filter": 0.4, "echo_out": 0.2}, 0.06),
    "afrobeats":   StylePreset("Afrobeats", 16, {"eq_blend": 1.0, "filter": 0.5, "crossfade": 0.4, "echo_out": 0.3}, 0.06),
    "amapiano":    StylePreset("Amapiano", 32, {"eq_blend": 1.0, "filter": 0.5, "crossfade": 0.3, "echo_out": 0.1}, 0.05),
    "rumba":       StylePreset("Congolese Rumba", 8, {"crossfade": 1.0, "eq_blend": 0.8, "echo_out": 0.3, "filter": 0.2}, 0.05),
    "hip_hop":     StylePreset("Hip-Hop", 8, {"echo_out": 0.9, "filter": 0.8, "eq_blend": 0.7, "crossfade": 0.3}, 0.07),
    "house":       StylePreset("House", 32, {"eq_blend": 1.0, "filter": 0.7, "crossfade": 0.2, "echo_out": 0.2}, 0.06),
    "dance":       StylePreset("Dance", 16, {"eq_blend": 1.0, "filter": 0.8, "echo_out": 0.3, "crossfade": 0.2}, 0.07),
    "chill":       StylePreset("Chill", 16, {"crossfade": 1.0, "eq_blend": 0.9, "filter": 0.3, "echo_out": 0.1}, 0.05),
    "old_school":  StylePreset("Old School", 16, {"eq_blend": 1.0, "crossfade": 0.8, "echo_out": 0.4, "filter": 0.2}, 0.06),
}

EFFECT_LEVELS = {
    # multiplier applied to the "effect" transition types (filter, echo_out)
    "minimal": 0.0,
    "professional": 1.0,
    "creative": 1.5,
    "heavy": 2.2,
}

LENGTH_BARS = {"short": 8, "medium": 16, "long": 32}

# DJ effects inside songs: how often (seconds between DJ moments; a transition counts as one)
SONG_FX_GAPS: dict[str, tuple[float, float] | None] = {
    "off": None,
    "few": (180.0, 300.0),     # every 3-5 minutes
    "1-3": (60.0, 180.0),      # every 1-3 minutes
    "lots": (45.0, 90.0),      # every 45-90 seconds
}
SONG_FX_LABELS = {
    "echo_throw": "Echo throw",
    "filter_build": "Filter build",
    "beat_roll": "Beat roll",
    "lowpass_dip": "Breakdown dip",
}
# which in-song effects suit each style (0 = never)
SONG_FX_STYLE = {
    "smooth":      {"echo_throw": 0.9, "lowpass_dip": 0.8, "filter_build": 0.4, "beat_roll": 0.1},
    "club":        {"filter_build": 1.0, "beat_roll": 0.8, "lowpass_dip": 0.7, "echo_throw": 0.6},
    "high_energy": {"beat_roll": 1.0, "filter_build": 1.0, "echo_throw": 0.6, "lowpass_dip": 0.5},
    "afrobeat":    {"echo_throw": 1.0, "lowpass_dip": 0.7, "filter_build": 0.5, "beat_roll": 0.4},
    "afrobeats":   {"echo_throw": 1.0, "filter_build": 0.7, "lowpass_dip": 0.7, "beat_roll": 0.5},
    "amapiano":    {"lowpass_dip": 1.0, "echo_throw": 0.8, "filter_build": 0.6, "beat_roll": 0.3},
    "rumba":       {"echo_throw": 1.0, "lowpass_dip": 0.6, "filter_build": 0.4, "beat_roll": 0.2},
    "hip_hop":     {"echo_throw": 1.0, "beat_roll": 0.9, "lowpass_dip": 0.5, "filter_build": 0.4},
    "house":       {"filter_build": 1.0, "beat_roll": 0.8, "lowpass_dip": 0.8, "echo_throw": 0.5},
    "dance":       {"filter_build": 1.0, "beat_roll": 0.9, "lowpass_dip": 0.6, "echo_throw": 0.5},
    "chill":       {"echo_throw": 0.7, "lowpass_dip": 0.9, "filter_build": 0.2, "beat_roll": 0.0},
    "old_school":  {"echo_throw": 1.0, "beat_roll": 0.7, "filter_build": 0.5, "lowpass_dip": 0.5},
}

ENERGY_CURVES = ("low", "gradual", "medium", "high", "maximum", "wave")
VOCAL_MODES = ("auto", "avoid", "instrumental", "vocal")


@dataclass
class MixSettings:
    style: str = "club"
    energy: str = "gradual"
    transition_length: str | int = "auto"   # auto | short | medium | long | <bars>
    vocals: str = "auto"
    effects: str = "professional"
    song_effects: str = "1-3"               # DJ effects inside songs: off | few | 1-3 | lots
    target_minutes: float | None = None
    keep_order: bool = False
    extra: dict = field(default_factory=dict)

    def validate(self) -> "MixSettings":
        if self.style not in STYLES:
            raise ValueError(f"Unknown style '{self.style}'")
        if self.energy not in ENERGY_CURVES:
            raise ValueError(f"Unknown energy '{self.energy}'")
        if self.vocals not in VOCAL_MODES:
            raise ValueError(f"Unknown vocal mode '{self.vocals}'")
        if self.effects not in EFFECT_LEVELS:
            raise ValueError(f"Unknown effects level '{self.effects}'")
        if self.song_effects not in SONG_FX_GAPS:
            raise ValueError(f"Unknown song effects setting '{self.song_effects}'")
        tl = self.transition_length
        if not (tl == "auto" or tl in LENGTH_BARS or (isinstance(tl, int) and 1 <= tl <= 64)):
            raise ValueError(f"Bad transition length '{tl}'")
        if self.target_minutes is not None and not (1 <= float(self.target_minutes) <= 600):
            raise ValueError("Target duration must be between 1 and 600 minutes")
        return self

    @property
    def preset(self) -> StylePreset:
        return STYLES[self.style]

    @property
    def bars(self) -> int:
        tl = self.transition_length
        if tl == "auto":
            return self.preset.bars
        if isinstance(tl, int):
            return tl
        return LENGTH_BARS[tl]

    def type_weight(self, ttype: str) -> float:
        w = self.preset.type_weights.get(ttype, 0.0)
        if ttype in ("filter", "echo_out"):
            w *= EFFECT_LEVELS[self.effects]
        return min(w, 1.5)

    def song_fx_weights(self) -> dict[str, float]:
        return dict(SONG_FX_STYLE.get(self.style, SONG_FX_STYLE["club"]))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "MixSettings":
        d = dict(d or {})
        known = {k: d.pop(k) for k in list(d) if k in cls.__dataclass_fields__}
        if isinstance(known.get("transition_length"), str) and known["transition_length"].isdigit():
            known["transition_length"] = int(known["transition_length"])
        return cls(**known).validate()
