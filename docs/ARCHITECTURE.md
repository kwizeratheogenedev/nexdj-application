# NexDJ Music — Architecture

```
nexdj Music/
├─ engine/                 Python package "nexdj" (all audio work, runs locally)
│  ├─ nexdj/
│  │  ├─ audio/            decode (ffmpeg), WAV/MP3 write, time-stretch
│  │  ├─ analysis/         BPM, beats, down-beats, phrases, key, energy, loudness,
│  │  │                    intro/outro, vocal-likelihood, waveform peaks
│  │  ├─ mixing/           styles (presets), song ordering, transition planner
│  │  ├─ render/           DSP (3-band EQ, filters, echo, limiter) + streaming renderer
│  │  ├─ quality/          transition scoring, problem detection, auto-fix loop
│  │  ├─ project.py        project storage (JSON on disk)
│  │  ├─ jobs.py           background job runner with progress
│  │  └─ server/app.py     FastAPI on 127.0.0.1:8765
│  ├─ cli.py               command-line mixer (no UI needed)
│  └─ tests/
├─ app/                    React + Vite UI (later wrapped in Tauri)
└─ docs/
```

Every box is a separate module with plain-data inputs and outputs (dataclasses
serialised to JSON), so any part — beat tracker, stretcher, renderer — can be
swapped without touching the others.

## Data flow

```
audio files ──► Analysis Engine ──► TrackAnalysis (JSON, cached by file fingerprint)
                                          │
MixSettings (style, energy, length…) ─────┤
                                          ▼
                          Ordering ──► Transition Planner ──► MixPlan
                                          ▲        │
                         Quality Engine ──┘        ▼   (score each transition,
                         (auto-fix: try        Renderer    replace weak ones
                          alternatives)            │       with better candidates)
                                                   ▼
                                     mix.wav (24-bit) ──► mix.mp3 preview / export
```

## Audio-processing pipeline (per track)
1. **Decode** with FFmpeg → float32, 44.1 kHz, stereo.
2. **Analyse** a 22.05 kHz mono copy: onset envelope → beat tracking → tempo
   from median beat interval; bar phase from low-band onsets; 8-bar phrases.
3. **Key**: harmonic part (HPSS) → CQT chroma → Krumhansl–Schmuckler → Camelot.
4. **Energy**: per-bar RMS + onset density + brightness → 0–1 curve and a track score.
5. **Loudness**: integrated LUFS → per-track gain so every song hits −14 LUFS.
6. **Structure**: intro end / outro start from the bar-energy curve; vocal
   likelihood per bar from harmonic energy in the voice band (replaced by Demucs
   stems in a later milestone).

## AI mixing pipeline
1. **Order**: target energy curve from the chosen energy setting; greedy pick
   minimising BPM distance (half/double aware) + Camelot key distance + energy
   error, then 2-opt improvement.
2. **Plan each transition** (A → B): enumerate candidate (A out-phrase, B in-phrase,
   type, length) combinations; score each with musical rules (vocal overlap,
   energy, key, tempo stretch amount, target duration) and keep a written
   **reason** for the choice.
3. **Tempo**: A always plays at its own tempo; B is stretched to lock to A's
   beats during the overlap (exact fit between detected down-beats), then glides
   back to its own tempo over 16 beats.
4. **Render**: chunks are stretched with FFmpeg `atempo`, placed sample-exact,
   automated with 3-band EQ (bass swap), filter sweeps, echo, volume curves; a
   streaming writer + peak limiter writes the master WAV without holding a
   whole 90-minute mix in memory.
5. **Quality check**: each transition is rendered alone, deck by deck, and
   measured: beat offset (onset cross-correlation), bass overlap, vocal overlap,
   loudness jump, key clash, tempo stretch, clipping. Weak ones (< 70) are
   replaced by the next-best candidate automatically. The user sees a score per
   transition and can regenerate, lock or edit any one of them.

6. **Editing (M7)**: `edit_transition` builds exactly the transition the DJ asked for
   (`plan.build_transition`, checked against `plan.edit_limits`), scores it, and locks it.
   Effects inside the songs are kept where they still fit; only gaps the edit opened are filled.
   Every plan change goes through the server's history (undo/redo, last 30 steps).
7. **Partial re-render (M7)**: the render remembers the plan it was made from
   (`renders/rendered_plan.json` + a render key). `renderer.update_mix` compares old and new
   plans, renders only the songs around the change starting on the limiter's 10 s block grid
   (with 10 s of warm-up, so the join is sample-identical), and rejoins the old file — moved by
   the change in length — with a 50 ms crossfade 1 s before the next unchanged transition,
   where one song plays alone at its own tempo. Anything else falls back to a full render.

## UI architecture
React SPA talking to the local engine over HTTP (`/api/...`). Screens:
Dashboard (projects) → Project (songs + analysis status, mix settings, timeline,
transition list with scores, player, export). Simple mode hides BPM/key/EQ
details; Advanced mode shows them.

In the desktop build Tauri starts the engine sidecar and opens the same UI.
