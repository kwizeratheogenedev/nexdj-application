# NexDJ Music — Roadmap (each milestone is testable on its own)

| # | Milestone | Test |
|---|---|---|
| M1 | Engine: decode + analysis (BPM, beats, bars, phrases, key, energy, LUFS, intro/outro, vocals) | `python cli.py analyze song.mp3` prints sensible values |
| M2 | Ordering + transition planner + renderer (EQ bass swap, filter, echo out, crossfade) | `python cli.py mix song1 song2 ... -o mix.wav` produces a listenable beat-matched mix |
| M3 | Quality engine: per-transition scores + auto-fix | CLI prints "Mix quality 87/100" and each transition's issues |
| M4 | Local API with background jobs | `curl 127.0.0.1:8765/api/health` |
| M5 | UI: projects, import, analysis status, settings, Create Mix, timeline, player, regenerate/lock transition, export WAV/MP3 | MVP success criteria 1–13 in the browser |
| M6 | Real-music test pass across Afrobeats, Rumba, Amapiano, House, Hip-Hop; tune rules | listening notes per genre |
| M7 | Transition editing (length, type, manual cue points), undo/redo, presets | edit a transition, re-render only that window |
| M8 | Tauri desktop build with bundled engine + LGPL FFmpeg; Windows installer | install on a clean Windows PC |
| M9 | Demucs stems: real vocal detection, vocal-over-instrumental and drum transitions | vocal clashes drop on test set |
| M10 | Better stretch (Signalsmith) and neural beat tracker evaluation | A/B listening |
| M11 | Pro mode: two decks, cue points, loops, manual EQ/crossfader | live playback |
| M12 | Accounts, licensing, payments, updates (only after the MVP is genuinely useful) | — |

Status: M1–M5 built 2026-12-11. M8 built 2026-12-11: Tauri shell, PyInstaller engine, NSIS installer.
The installer bundles an LGPL v3 FFmpeg (BtbN build) with its licence and source notice.
Still open for M8: code signing, and a check on a clean PC.
M6 started 2026-12-18 (rumba + bongo flava tested and listened to; DJ effects inside songs added, see docs/M6_NOTES.md); still needs listening
notes and Amapiano / House / Hip-Hop songs.
M7 built 2026-12-21: transition editor (type, length, cue points, beat nudge), undo/redo, user presets,
and partial re-render after an edit (identical to a full render up to the splice; the rest differs only
by per-song sample rounding, >45 dB SNR in the test).
