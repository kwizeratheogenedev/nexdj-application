# NexDJ Music

AI DJ production assistant: turn a folder of songs into a finished, beat-matched DJ mix,
then review, fix and export it.

**Upload → Analyse → Choose style → AI mix → AI quality check → Review → Export**

Everything runs locally on your computer. There are no cloud costs.

## Run it (Windows)

Requires Python 3.12, Node 20+ and FFmpeg on PATH.

```powershell
.\start.ps1
```

Or start the two parts by hand:

```powershell
.venv\Scripts\python.exe engine\server.py      # engine on http://127.0.0.1:8765
npm --prefix app run dev                         # UI on http://localhost:5190
```

### Desktop app (Tauri)

```powershell
npm --prefix app run desktop:dev                 # desktop window, engine runs from source (.venv)
```

Build the Windows installer:

```powershell
.venv\Scripts\python.exe scripts\build_engine.py --ffmpeg vendor\ffmpeg-lgpl\ffmpeg.exe    # package engine + FFmpeg
npm --prefix app run desktop:build                                                      # -> app\src-tauri\target\release\bundle\nsis\
```

`vendor\ffmpeg-lgpl\` (git-ignored) holds the LGPL v3 FFmpeg from
[BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds) (`ffmpeg-master-latest-win64-lgpl.zip`,
checksum-verified). If it is missing, download that zip again and copy `bin\ffmpeg.exe` and
`LICENSE.txt` there. The build writes `FFMPEG-NOTICE.txt` (version, commit, source links) and
`FFMPEG-LICENSE.txt` next to the engine. `build_engine.py` refuses a GPL FFmpeg build unless you
pass `--allow-gpl-ffmpeg`, and a build made that way is for internal testing only. The installed app starts its engine on a free local
port, keeps your songs where they are on disk (no copying), and stores projects and the analysis
cache in `%LOCALAPPDATA%\rw.nexdj.music\data`. Logs for support: `%LOCALAPPDATA%\rw.nexdj.music\logs\`
(`engine.log` = audio engine, `shell.log` = app start/exit). The engine and all its worker processes
are tied to the app (Windows job object + parent watch), so closing or crashing the app never leaves
anything running.

Command line, no UI needed:

```powershell
cd engine
..\.venv\Scripts\python.exe cli.py mix song1.mp3 song2.mp3 song3.mp3 -o ..\test-output\mix --style afrobeats --mp3
```

Tests:

```powershell
cd engine; ..\.venv\Scripts\python.exe -m pytest -q          # synthetic songs: tempo, downbeats, beat alignment, regenerate
node tests\api_smoke.mjs <song> <song> ...                    # full API flow against a running engine
```

Data (analysis cache, projects, renders) lives in `.data/` when running from source.

## What works (MVP, v0.1)

- Import songs (drag-and-drop upload, or a folder/file path in Advanced mode).
- Analysis, cached per file: BPM, beat grid (de-jittered, off-beat corrected), bars,
  8-bar phrases, key (Camelot), loudness (LUFS), energy, intro/outro, and vocal
  likelihood per bar. Songs are analysed in parallel.
- 12 styles, energy curves, transition length, vocal behaviour, effects level, target duration.
- Song ordering by tempo, key and energy journey.
- Transitions: EQ blend with bass swap, filter sweep, crossfade, and echo out + drop.
  Each one is placed on phrase boundaries and comes with a written reason.
- DJ effects inside the songs (setting "DJ effects in songs", default every 1–3 minutes): echo throw, filter build, beat roll and breakdown dip, placed on phrase starts away from transitions and chosen to suit the spot (echo on a line ending, rolls where no vocal is cut) and the style.
- Beatmatching: the incoming song is time-stretched so it locks to the outgoing
  song's bars, then glides back to its own tempo.
- AI quality check: every transition is rendered and measured for beat offset,
  bass clash, vocal clash, loudness dips and jumps, key clash, tempo stretch and
  clipping. Weak transitions are replaced automatically, and drifting beats are
  nudged into place.
- Review: timeline with waveforms, a grade and score per transition, preview a single
  transition, regenerate, change type or length, lock, reorder, remove songs.
- Transition editor: set the type, the length in bars, where song A starts leaving and where
  song B comes in (bar by bar or phrase by phrase), and a beat nudge in ms (or automatic).
  Your transition is checked, scored and locked; a later transition is re-planned only if the
  edit runs into it (never if it is locked).
- Undo / redo for every change to the mix (Ctrl+Z, Ctrl+Y), kept with the project.
- Presets: save your own mix settings under a name and reuse them in any project.
- Full render (24-bit WAV, peak limited) and export to WAV or MP3 (128–320k). After an edit,
  "Update audio" re-renders only the part of the mix that changed and splices it into the file.

See `docs/TECH_STACK.md` (licences), `docs/ARCHITECTURE.md`, `docs/ROADMAP.md` and `docs/M6_NOTES.md`
(real-music test pass; re-run with `scripts\eval_genres.py`).

## Known limits (next milestones)

- Vocal detection is a heuristic. Demucs stems (M9) will make it reliable.
- The beat tracker is librosa's. Downbeats (beat 1 of the bar) are often uncertain; see `docs/M6_NOTES.md`.
- The beat-offset check reports when it can't judge a transition (dense or sparse rhythm) instead of guessing.
- The time-stretcher is FFmpeg `atempo`. Signalsmith Stretch is planned for higher quality.
- The installer is not code-signed yet, so Windows SmartScreen warns on first run.
- The installer is 121 MB (about 425 MB once installed); it can be trimmed later.
- Users must only mix music they have the rights to use. The app does not change copyright.
