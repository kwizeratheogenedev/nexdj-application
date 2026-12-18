# NexDJ Music — Technology Stack (MVP)

Decision date: 2026-12-11. Rule: $0 to start, everything runs on the user's computer,
every dependency must be usable in a paid commercial product.

## Chosen stack

| Layer | Choice | License | Why |
|---|---|---|---|
| Analysis + mixing engine | **Python 3.12** | PSF | The best open audio-analysis ecosystem is in Python. |
| Numerics / DSP | **NumPy**, **SciPy** | BSD-3 | Filters (Butterworth, Linkwitz-Riley crossovers), FFT, signal tools. Fast, vectorised. |
| Beat tracking, onsets, chroma | **librosa** | ISC | Mature, permissive, CPU-only, Windows/macOS/Linux. |
| Loudness (EBU R128 / LUFS) | **pyloudnorm** | MIT | Standard ITU-R BS.1770 loudness, tiny. |
| WAV read/write | **soundfile** (libsndfile) | BSD-3 (+ libsndfile LGPL-2.1, dynamically linked) | Fast 24-bit / float WAV I/O. |
| Decode any format, time-stretch, MP3 export | **FFmpeg** CLI (`atempo`, `libmp3lame`) | LGPL v3 (bundled BtbN `lgpl` build, unmodified, run as a separate program) | Reads MP3/M4A/FLAC/OGG/WAV; `atempo` is a good WSOLA time-stretcher for the ±8% range DJs use. |
| Local API | **FastAPI** + **uvicorn** | MIT / BSD-3 | The UI talks to the engine over `127.0.0.1` HTTP; jobs run in the background. |
| UI | **React** + **Vite** | MIT | Fast to build, same skills as the rest of our projects. Waveforms are drawn on `<canvas>` ourselves (no extra library). |
| Desktop shell (Milestone 8) | **Tauri 2** with the engine as a bundled sidecar (PyInstaller) | MIT / Apache-2.0 | ~10 MB shell instead of Electron's ~150 MB; Rust toolchain already works on this machine; Windows first, macOS/Linux from the same code. |

### Key detection
Our own Krumhansl–Schmuckler implementation on librosa chroma (≈60 lines, no
license risk). Output in Camelot notation (8A, 9B, …) because that is what DJs read.

### Down-beats / phrases
librosa gives beats but not bar starts. We find the bar phase with the
strongest low-frequency (kick/bass) onsets, then group bars into 8-bar phrases.
Good enough for 4/4 dance music; Milestone 9 evaluates a neural tracker.

## Evaluated and rejected (for now)

| Library | License | Verdict |
|---|---|---|
| Essentia | AGPL-3 (commercial license sold separately) | Excellent, but AGPL would force us to open our app source. Avoid unless we buy a license. |
| madmom | Code BSD, **models CC BY-NC-SA** | Pre-trained models are non-commercial. Not usable in a paid product. |
| aubio | GPL-3 | Copyleft. Avoid. |
| Rubber Band | GPL-2 or paid commercial license | Best time-stretch quality, but GPL. Revisit with a paid license, or use Signalsmith Stretch (MIT). |
| Mixxx | GPL-2 | Useful reference for ideas only; never copy code. |
| Electron | MIT | Works, but much heavier than Tauri. |

## Planned additions (later milestones)

| Need | Candidate | License | Notes |
|---|---|---|---|
| Stems (vocals/drums/bass/other) | **Demucs v4 (htdemucs)** + PyTorch | MIT / BSD | Runs on CPU (slower than real time on weak machines) — run once per track, cache result. Unlocks true vocal detection and stem transitions. |
| Better time-stretch | **Signalsmith Stretch** | MIT | Higher quality than `atempo`, needs a small native binding. |
| Better beats/down-beats | **beat_this** (CPJKU) | Code MIT — **check weights license before adopting** | Neural beat + down-beat tracker. |

## Licensing obligations to remember
- The FFmpeg on this dev machine (gyan.dev "full" build) is **GPL**. For the
  shipped app we must bundle an **LGPL** build (e.g. BtbN `lgpl` builds) — it
  still contains `atempo` and `libmp3lame`.
- libsndfile / soxr (via soundfile / librosa) are LGPL and dynamically linked —
  allowed; ship their license texts.
- Keep a `THIRD_PARTY_LICENSES` file before the first public release.
