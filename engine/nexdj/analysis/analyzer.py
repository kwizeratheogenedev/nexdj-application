"""Track analysis: tempo, beat grid, bars, phrases, key, energy, loudness, structure, vocals."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

import librosa
import numpy as np
import pyloudnorm

from ..audio.io import SAMPLE_RATE, decode
from .key import detect_key

ANALYSIS_VERSION = 6
ANALYSIS_SR = 22050
HOP = 512
PHRASE_BARS = 8
TARGET_LUFS = -14.0
MIN_BPM, MAX_BPM = 70.0, 180.0
HALF_BEAT_KICK_RATIO = 2.5


@dataclass
class TrackAnalysis:
    fingerprint: str
    path: str
    title: str
    duration: float
    bpm: float
    beats: list[float]              # seconds, every detected beat
    downbeat_phase: int             # index of the first beat that starts a bar
    phrase_offset_bar: int          # bars are grouped in phrases of 8 starting at this bar
    key: str
    camelot: str
    key_confidence: float
    lufs: float
    gain_db: float                  # gain that brings the track to TARGET_LUFS
    energy: float                   # 0..1, comparable across tracks
    bar_energy: list[float]         # 0..1 per bar, relative within the track
    bar_vocal: list[float]          # 0..1 per bar, likelihood of lead vocals
    intro_end_bar: int
    outro_start_bar: int
    peaks: list[float]              # waveform overview, 0..1
    version: int = ANALYSIS_VERSION
    warnings: list[str] = field(default_factory=list)

    # ---- derived helpers -------------------------------------------------
    @property
    def bar_starts(self) -> list[float]:
        return self.beats[self.downbeat_phase::4]

    @property
    def n_bars(self) -> int:
        return max(0, len(self.bar_starts) - 1)

    def bar_time(self, bar: int) -> float:
        starts = self.bar_starts
        if 0 <= bar < len(starts):
            return starts[bar]
        beat_len = 60.0 / self.bpm
        if bar < 0:
            return starts[0] + bar * 4 * beat_len
        return starts[-1] + (bar - len(starts) + 1) * 4 * beat_len

    def is_phrase_start(self, bar: int) -> bool:
        return (bar - self.phrase_offset_bar) % PHRASE_BARS == 0

    def phrase_starts(self) -> list[int]:
        return [b for b in range(self.n_bars + 1) if self.is_phrase_start(b)]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "TrackAnalysis":
        return cls(**d)

    def summary(self) -> dict:
        d = self.to_dict()
        for k in ("beats", "bar_energy", "bar_vocal", "peaks"):
            d.pop(k)
        d["n_bars"] = self.n_bars
        return d


def fingerprint(path: str | os.PathLike) -> str:
    """Fast content fingerprint: size + first/last MiB. Stable across renames/moves."""
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(p, "rb") as f:
        h.update(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(-(1 << 20), os.SEEK_END)
            h.update(f.read(1 << 20))
    return h.hexdigest()[:20]


def _fold_tempo(beats: np.ndarray, bpm: float) -> tuple[np.ndarray, float]:
    """Bring half/double-time detections into the DJ range by inserting/removing beats."""
    while bpm < MIN_BPM and len(beats) > 2:
        mids = (beats[:-1] + beats[1:]) / 2
        beats = np.sort(np.concatenate([beats, mids]))
        bpm *= 2
    while bpm >= MAX_BPM and len(beats) > 4:
        beats = beats[::2]
        bpm /= 2
    return beats, bpm


def _smooth_beats(beats: np.ndarray, half: int = 8) -> np.ndarray:
    """Remove frame-quantisation jitter: each beat is re-estimated from a line through its neighbours.

    Follows slow tempo drift (live drummers) but snaps a steady track onto an exact grid.
    """
    n = len(beats)
    out = np.empty(n)
    idx = np.arange(n)
    for i in range(n):
        a, b = max(0, i - half), min(n, i + half + 1)
        k, c = np.polyfit(idx[a:b], beats[a:b], 1)
        resid = beats[a:b] - (k * idx[a:b] + c)
        good = np.abs(resid) < 0.25 * k  # ignore beats the tracker put off-grid
        if good.sum() >= 4 and not good.all():
            k, c = np.polyfit(idx[a:b][good], beats[a:b][good], 1)
        out[i] = k * i + c
    return out


def _extend_grid(beats: np.ndarray, duration: float) -> np.ndarray:
    """Continue the beat grid through beat-less intros/outros so bar maths works everywhere."""
    period_start = float(np.median(np.diff(beats[:9])))
    period_end = float(np.median(np.diff(beats[-9:])))
    head = beats[0] - period_start * np.arange(int(beats[0] / period_start), 0, -1)
    tail = beats[-1] + period_end * np.arange(1, int((duration - beats[-1]) / period_end) + 1)
    return np.concatenate([head[head >= 0], beats, tail[tail < duration]])


def _bar_reduce(values: np.ndarray, frame_times: np.ndarray, bar_starts: np.ndarray, fn=np.mean) -> np.ndarray:
    idx = np.searchsorted(frame_times, bar_starts)
    out = []
    for a, b in zip(idx[:-1], idx[1:]):
        seg = values[a:max(b, a + 1)]
        out.append(float(fn(seg)) if seg.size else 0.0)
    return np.array(out)


def analyze_file(path: str | os.PathLike, progress=None) -> TrackAnalysis:
    def step(p: float, msg: str):
        if progress:
            progress(p, msg)

    path = Path(path)
    warnings: list[str] = []
    step(0.02, "Decoding")
    stereo = decode(path, SAMPLE_RATE)
    duration = len(stereo) / SAMPLE_RATE
    if duration < 20:
        raise ValueError(f"{path.name} is too short ({duration:.1f}s) to mix")

    # ---- loudness (full-rate stereo) -------------------------------------
    step(0.10, "Measuring loudness")
    meter = pyloudnorm.Meter(SAMPLE_RATE)
    lufs = float(meter.integrated_loudness(stereo.astype(np.float64)))
    if not np.isfinite(lufs):
        lufs = -60.0
    gain_db = float(np.clip(TARGET_LUFS - lufs, -12, 12))

    y = librosa.resample(stereo.mean(axis=1), orig_sr=SAMPLE_RATE, target_sr=ANALYSIS_SR, res_type="soxr_hq")
    rms_all = float(np.sqrt(np.mean(y ** 2))) or 1e-9
    y_norm = y * (0.1 / rms_all)

    # ---- beats ----------------------------------------------------------
    step(0.20, "Tracking beats")
    S = np.abs(librosa.stft(y_norm, n_fft=2048, hop_length=HOP))
    mel = librosa.feature.melspectrogram(S=S ** 2, sr=ANALYSIS_SR, n_mels=96)
    mel_db = librosa.power_to_db(mel)
    onset = librosa.onset.onset_strength(S=mel_db, sr=ANALYSIS_SR, hop_length=HOP)
    _, beat_frames = librosa.beat.beat_track(onset_envelope=onset, sr=ANALYSIS_SR, hop_length=HOP, units="frames")
    beats = librosa.frames_to_time(beat_frames, sr=ANALYSIS_SR, hop_length=HOP)
    if len(beats) < 32:
        raise ValueError(f"Could not find a steady beat in {path.name}")
    beats = _smooth_beats(beats)
    bpm = 60.0 / float(np.median(np.diff(beats)))
    beats, bpm = _fold_tempo(beats, bpm)
    bpm = 60.0 / float(np.polyfit(np.arange(len(beats)), beats, 1)[0]) if np.std(np.diff(beats)) / np.mean(np.diff(beats)) < 0.05 else bpm
    ibi = np.diff(beats)
    if np.std(ibi) / np.mean(ibi) > 0.08:
        warnings.append("Tempo is unsteady (live recording or tempo changes); transitions may drift.")

    # ---- downbeat phase from low-frequency onsets (kick / bass) ----------
    low_bins = librosa.mel_frequencies(n_mels=96, fmax=ANALYSIS_SR / 2) < 160
    low_onset = librosa.onset.onset_strength(S=mel_db[low_bins], sr=ANALYSIS_SR, hop_length=HOP)
    def at(env, times):
        f = np.clip(librosa.time_to_frames(times, sr=ANALYSIS_SR, hop_length=HOP), 0, len(env) - 1)
        # max over +-1 frame so tiny timing differences don't matter
        return np.maximum.reduce([env[np.clip(f + d, 0, len(env) - 1)] for d in (-1, 0, 1)])

    # Trackers sometimes lock onto off-beats (hi-hats). Kicks/bass sit on the beat:
    # if they are much stronger half-way between our beats, shift the grid by half a beat.
    # Only a big ratio counts: afrobeats / bongo flava kicks are syncopated (ratio ~1.6-1.9 on
    # correctly tracked songs, with the claps on our beats), while a grid locked to hi-hats
    # over a four-on-the-floor kick reads ~5.
    half = 30.0 / bpm
    if at(low_onset, beats + half).mean() > HALF_BEAT_KICK_RATIO * at(low_onset, beats).mean():
        beats = beats + half
        warnings.append("Beat grid shifted half a beat to follow the kick drum.")
    beats = _extend_grid(beats, duration)
    strength = at(low_onset, beats) + 0.5 * at(onset, beats)
    phase = int(np.argmax([strength[p::4].mean() for p in range(4)]))
    bar_starts = beats[phase::4]

    # ---- per-bar energy -------------------------------------------------
    step(0.35, "Measuring energy")
    frame_t = librosa.frames_to_time(np.arange(S.shape[1]), sr=ANALYSIS_SR, hop_length=HOP)
    rms = librosa.feature.rms(S=S, frame_length=2048)[0]
    bar_rms_db = 20 * np.log10(_bar_reduce(rms, frame_t, bar_starts) + 1e-6)
    top = np.percentile(bar_rms_db, 90)
    bar_energy = np.clip((bar_rms_db - (top - 15)) / 15, 0, 1)

    centroid = librosa.feature.spectral_centroid(S=S, sr=ANALYSIS_SR)[0]
    density = float(np.mean(onset))
    brightness = float(np.median(centroid))
    energy = float(np.clip(
        0.40 * np.clip((bpm - 85) / 50, 0, 1)
        + 0.35 * np.clip((density - 0.8) / 1.6, 0, 1)
        + 0.25 * np.clip((brightness - 1200) / 2300, 0, 1), 0, 1))

    # ---- phrase alignment: boundaries where the energy changes most -----
    if len(bar_energy) > PHRASE_BARS * 2:
        change = np.abs(np.diff(bar_energy, prepend=bar_energy[0]))
        phrase_offset = int(np.argmax([change[o::PHRASE_BARS].mean() for o in range(PHRASE_BARS)]))
    else:
        phrase_offset = 0

    # ---- key --------------------------------------------------------------
    step(0.50, "Detecting key")
    S4 = np.abs(librosa.stft(y_norm, n_fft=4096, hop_length=2048))
    harm, _ = librosa.decompose.hpss(S4, margin=3.0)
    chroma = librosa.feature.chroma_stft(S=harm ** 2, sr=ANALYSIS_SR, n_fft=4096, tuning=0.0)
    key, camelot, key_conf = detect_key(chroma.mean(axis=1))
    if key_conf < 0.15:
        warnings.append("Key is uncertain.")

    # ---- vocals: non-repeating foreground in the voice band (REPET-SIM) --
    step(0.70, "Finding vocals")
    vocal = _vocal_curve(S4, bar_starts)

    # ---- structure ----------------------------------------------------------
    smooth = np.convolve(bar_energy, np.ones(4) / 4, mode="same") if len(bar_energy) >= 4 else bar_energy
    body = np.median(smooth[len(smooth) // 4: 3 * len(smooth) // 4]) if len(smooth) else 0
    loud = np.where(smooth >= 0.8 * body)[0]
    intro_end = int(loud[0]) if loud.size else 0
    outro_start = int(loud[-1]) + 1 if loud.size else len(bar_energy)

    step(0.92, "Drawing waveform")
    peaks = _peaks(y, 1200)

    step(1.0, "Done")
    return TrackAnalysis(
        fingerprint=fingerprint(path), path=str(path), title=path.stem, duration=round(duration, 3),
        bpm=round(bpm, 2), beats=[round(float(b), 4) for b in beats], downbeat_phase=phase,
        phrase_offset_bar=phrase_offset, key=key, camelot=camelot, key_confidence=round(key_conf, 3),
        lufs=round(lufs, 2), gain_db=round(gain_db, 2), energy=round(energy, 3),
        bar_energy=[round(float(v), 3) for v in bar_energy], bar_vocal=[round(float(v), 3) for v in vocal],
        intro_end_bar=intro_end, outro_start_bar=outro_start, peaks=peaks, warnings=warnings,
    )


def _vocal_curve(S_full: np.ndarray, bar_starts: np.ndarray) -> np.ndarray:
    n_fft, hop = 4096, 2048
    freqs = librosa.fft_frequencies(sr=ANALYSIS_SR, n_fft=n_fft)
    keep = freqs < 4000
    total = S_full.sum(axis=0) + 1e-9
    # Average blocks of 5 frames (~0.46 s) so the self-similarity search stays fast.
    block = 5
    n = (S_full.shape[1] // block) * block
    S = S_full[keep, :n].reshape(int(keep.sum()), -1, block).mean(axis=2)
    total = total[:n].reshape(-1, block).mean(axis=1)
    hop = hop * block
    freqs = freqs[keep]
    width = max(3, int(librosa.time_to_frames(4.0, sr=ANALYSIS_SR, hop_length=hop)))
    S_bg = librosa.decompose.nn_filter(S, aggregate=np.median, metric="cosine", width=width)
    S_bg = np.minimum(S, S_bg)
    mask = librosa.util.softmask(S - S_bg, 2.0 * S_bg, power=2)
    band = (freqs > 300) & (freqs < 3400)
    fg = (mask[band] * S[band]).sum(axis=0)
    ratio = fg / total
    t = librosa.frames_to_time(np.arange(S.shape[1]), sr=ANALYSIS_SR, hop_length=hop)
    per_bar = _bar_reduce(ratio, t, bar_starts)
    if per_bar.size == 0:
        return per_bar
    lo, hi = np.percentile(per_bar, 15), np.percentile(per_bar, 95)
    return np.clip((per_bar - lo) / max(hi - lo, 1e-6), 0, 1)


def _peaks(y: np.ndarray, n: int) -> list[float]:
    n = min(n, len(y))
    chunks = np.array_split(np.abs(y), n)
    p = np.array([c.max() if c.size else 0 for c in chunks])
    p = p / (p.max() or 1)
    return [round(float(v), 3) for v in p]


class AnalysisCache:
    """JSON cache keyed by file fingerprint, so re-importing a song is instant."""

    def __init__(self, directory: str | os.PathLike):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def get(self, path: str | os.PathLike) -> TrackAnalysis | None:
        f = self.dir / f"{fingerprint(path)}.json"
        if not f.exists():
            return None
        try:
            d = json.loads(f.read_text("utf-8"))
            if d.get("version") != ANALYSIS_VERSION:
                return None
            d["path"] = str(path)
            d["title"] = Path(path).stem
            return TrackAnalysis.from_dict(d)
        except (ValueError, TypeError):
            return None

    def put(self, a: TrackAnalysis) -> None:
        (self.dir / f"{a.fingerprint}.json").write_text(json.dumps(a.to_dict()), "utf-8")

    def analyze(self, path: str | os.PathLike, progress=None) -> TrackAnalysis:
        cached = self.get(path)
        if cached:
            if progress:
                progress(1.0, "Cached")
            return cached
        a = analyze_file(path, progress)
        self.put(a)
        return a
