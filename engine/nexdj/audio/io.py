"""Audio input/output through FFmpeg and libsndfile.

All engine audio is float32, shape (samples, 2), at SAMPLE_RATE.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

SAMPLE_RATE = 44100
CHANNELS = 2

SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif", ".wma"}

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AudioError(RuntimeError):
    pass


def ffmpeg_path() -> str:
    exe = os.environ.get("NEXDJ_FFMPEG")
    if not exe and getattr(sys, "frozen", False):
        bundled = Path(sys.executable).parent / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        exe = str(bundled) if bundled.exists() else None
    exe = exe or shutil.which("ffmpeg")
    if not exe:
        raise AudioError("FFmpeg was not found. Install it or set NEXDJ_FFMPEG to its path.")
    return exe


def _run(args: list[str], stdin: bytes | None = None) -> bytes:
    proc = subprocess.run(
        [ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-nostdin", *args],
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_NO_WINDOW,
    )
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise AudioError(f"FFmpeg failed: {msg[-1] if msg else 'unknown error'}")
    return proc.stdout


def decode(path: str | os.PathLike, sr: int = SAMPLE_RATE, mono: bool = False) -> np.ndarray:
    """Decode any FFmpeg-readable file to float32. Stereo -> (n, 2); mono -> (n,)."""
    path = Path(path)
    if not path.is_file():
        raise AudioError(f"File not found: {path}")
    ch = 1 if mono else CHANNELS
    raw = _run(["-i", str(path), "-vn", "-map", "0:a:0", "-ac", str(ch), "-ar", str(sr), "-f", "f32le", "pipe:1"])
    audio = np.frombuffer(raw, dtype=np.float32)
    if audio.size == 0:
        raise AudioError(f"No audio could be decoded from {path.name}")
    return audio.copy() if mono else audio.reshape(-1, ch).copy()


# FFmpeg's atempo drops the first half of its 2048-sample analysis window, so its output starts
# ~1024 input samples late (content arrives ~23 ms early). Measured with click tracks at ratios
# 0.88-1.12: shift = 1024 / ratio output samples within +-1 ms. Feeding exactly this much lead-in
# audio puts the real start back at output sample 0.
ATEMPO_LEAD = 1024


def time_stretch(audio: np.ndarray, ratio: float, out_len: int, sr: int = SAMPLE_RATE,
                 lead: int = 0) -> np.ndarray:
    """Change tempo by `ratio` (>1 = faster) without changing pitch, then force exact length.

    Uses FFmpeg's `atempo` (WSOLA). `lead` = samples of audio before the real start that the
    caller included (up to ATEMPO_LEAD; silence is added for the rest), which removes atempo's
    timing shift. Exact output length lets beats land sample-accurately.
    """
    if out_len <= 0:
        return np.zeros((0, CHANNELS), np.float32)
    lead = int(min(max(lead, 0), len(audio)))
    if abs(ratio - 1.0) < 1e-4:
        out = audio[lead:]
    else:
        if lead > ATEMPO_LEAD:
            audio, lead = audio[lead - ATEMPO_LEAD:], ATEMPO_LEAD
        if lead < ATEMPO_LEAD:
            audio = np.concatenate([np.zeros((ATEMPO_LEAD - lead, audio.shape[1]), np.float32),
                                    audio.astype(np.float32)])
        filters = []
        r = ratio
        while r > 2.0:  # atempo accepts 0.5..100 but quality is best near 1; chain for extremes
            filters.append("atempo=2.0")
            r /= 2.0
        while r < 0.5:
            filters.append("atempo=0.5")
            r /= 0.5
        filters.append(f"atempo={r:.6f}")
        raw = _run(
            ["-f", "f32le", "-ac", str(CHANNELS), "-ar", str(sr), "-i", "pipe:0",
             "-af", ",".join(filters), "-f", "f32le", "pipe:1"],
            stdin=np.ascontiguousarray(audio, dtype=np.float32).tobytes(),
        )
        out = np.frombuffer(raw, dtype=np.float32).reshape(-1, CHANNELS)
    return fit_length(out, out_len)


def fit_length(audio: np.ndarray, n: int) -> np.ndarray:
    if len(audio) == n:
        return np.ascontiguousarray(audio, dtype=np.float32)
    if len(audio) > n:
        return np.ascontiguousarray(audio[:n], dtype=np.float32)
    pad = np.zeros((n - len(audio), audio.shape[1]), np.float32)
    return np.concatenate([audio.astype(np.float32), pad])


def encode_mp3(wav_path: str | os.PathLike, mp3_path: str | os.PathLike, bitrate: str = "320k",
               metadata: dict[str, str] | None = None) -> None:
    args = ["-y", "-i", str(wav_path), "-codec:a", "libmp3lame", "-b:a", bitrate]
    for k, v in (metadata or {}).items():
        args += ["-metadata", f"{k}={v}"]
    _run([*args, str(mp3_path)])


def write_wav(path: str | os.PathLike, audio: np.ndarray, sr: int = SAMPLE_RATE, subtype: str = "PCM_24") -> None:
    sf.write(str(path), audio, sr, subtype=subtype)
