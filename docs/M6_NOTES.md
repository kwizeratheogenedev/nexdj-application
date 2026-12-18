# M6 — real-music test pass (2026-12-18)

Run it again with:

```powershell
.venv\Scripts\python.exe scripts\eval_genres.py test-output\m6\sets.json --out test-output\m6\<name> --render
```

`sets.json` lists songs per genre and the style to mix them with. The script checks every song's
beat grid against the audio on its own (not with the analyser's own numbers), builds one mix
per genre, and writes `report.md`, `results.json` and (with `--render`) an MP3 per genre.

## Test set

| Genre | Songs | Source |
|---|---|---|
| Congolese rumba | 19 (Koffi Olomidé / Cindy Le Cœur), 109–130 BPM | SONGCRAFT_AI project originals |
| Bongo Flava / Afro | 4 (Diamond Platnumz, Zuchu), 91–118 BPM | Downloads |
| Amapiano, House, Hip-Hop | **not tested** — only 30-second clips on this PC | need full songs |

## Results

| | Rumba before | Rumba after | Bongo before | Bongo after |
|---|---|---|---|---|
| Mix quality | 83.0 | **89.8** | 85.2 | **92.4** |
| Mean / worst transition | 85.0 / 78.4 | 92.5 / 83.6 | 87.7 / 79.5 | 93.3 / 90.3 |
| Measured beat offsets | up to 44 ms | all within ±12 ms | — | 0 ms |
| Songs on a half-beat-wrong grid | 0 | 0 | 2 | 0 |

## What was wrong and what changed

1. **Every time-stretched transition was ~22 ms early.** FFmpeg's `atempo` drops half of its
   2048-sample window at the start, so stretched audio comes out 1024/ratio samples early.
   Measured with click tracks at ratios 0.88–1.12; `time_stretch` now feeds 1024 samples of real
   lead-in (`ATEMPO_LEAD`), leaving < 1.2 ms error. (`audio/io.py`, `render/renderer.py`)
2. **The beat-alignment check could not measure rumba or afro music** and drove fine alignment to
   shift songs by up to 76 ms the wrong way. It correlated song A's rhythm against song B's, and
   two different syncopated patterns line up best at the wrong place; it also read the fading
   song's noise. The new check measures each song on its own against song A's real beat
   positions, only over the bars where that song is audible, with a short (23 ms) onset window
   whose timing doesn't depend on what else is playing. It reports an uncertainty; fine alignment
   only acts when it is sharp. Validated with known answers: a song mixed into filtered copies of
   itself (truth 0 ms, and +20 ms injected) — correct within 6 ms in 70 of 72 cases — and a 3%
   faster copy with injected shifts. (`quality/checker.py`)
3. **Afro / bongo kicks moved the grid half a beat off.** The "kicks are between our beats, so
   shift the grid" rule fired on syncopated afro kicks (ratio 1.6–1.9) while claps sat on the
   real beats. Threshold raised to 2.5 (a hi-hat-locked grid over four-on-the-floor reads ~5).
   Analysis version 6. (`analysis/analyzer.py`)
4. **Echo-outs cut singers mid-line.** The planner's penalty for cutting during vocals was too
   weak; raised from 0.4 to 1.0. (`mixing/plan.py`)
5. **"Volume jumps" were false alarms.** The check compared the blend with the median of the
   seconds around it, usually a quiet outro/intro. It now compares with the loud parts of the
   surrounding music (90th percentile; 25th for dips). Per-second levels confirmed the mix never
   rose above the songs' own normal level.
6. **Each render left its temporary file behind** (hundreds of MB each): Windows can't delete a
   file that is still memory-mapped. The mapping is now closed first.

## Listening notes — for a person to fill in

I can measure but not listen. Mixes to check: `test-output\m6\final\rumba.mp3` (114 min) and
`bongo.mp3` (20 min). For each transition: do the beats sit together, is the bass muddy, does a
vocal get cut, is the level steady, does it sound like a DJ did it?

| Mix | Transition | Sounds right? | Notes |
|---|---|---|---|
| | | | |

## Still open

- **Downbeats are close to a coin toss** in most songs (the strongest bar phase wins by only
  1.0–1.2×). Beats line up, but a transition can start on beat 3 of a bar instead of beat 1.
  Needs listening to confirm, then a better downbeat feature (chord changes, M9 drum stems).
- **Analysis can place the same song's grid differently** (a 3%-faster copy of CHANGAMKA was
  placed 64 ms differently). Fine alignment now measures and corrects this when the rhythm is
  clear, but not on songs like NA PEMA where the measurement is uncertain.
- **Rumba crossfades still overlap bass lines** (4 of 17 have 22–42% bass overlap). The rumba
  style prefers plain crossfades; an EQ bass swap would be cleaner but changes the style's feel.
  Decide after listening.
- Amapiano, House and Hip-Hop are untested.

## Added after listening: DJ effects inside the songs

Request after the first listen: "add more DJ effects between 1 and 3 minutes". The mixer now
places effects inside each song so a DJ moment (effect or transition) happens every 1–3 minutes.

- Code: `engine/nexdj/mixing/moments.py` (placement), `engine/nexdj/render/dsp.py`
  (`echo_throw`, `filter_build`, `beat_roll`, `lowpass_dip`), applied per deck in `renderer.build_deck`.
- Each effect ends on a phrase start (the "drop"), stays 8 bars from transitions and song
  edges, and keeps at least ¾ of the minimum gap before the next transition.
- The type is picked for the spot: echo throw where a vocal line ends, beat roll only where no
  vocal is cut, filter build / dip where energy rises after. Styles weight the types (rumba
  favours echo throws and dips; house favours builds and rolls). Placement is deterministic.
- Setting `song_effects`: `off`, `few` (3–5 min), `1-3` (default), `lots` (45–90 s).
- Results: bongo 7 effects + 3 transitions in 20:24; rumba 45 effects + 18 transitions in
  114:16. Mix quality scores unchanged (89.8 / 92.4); audio before the first effect is
  bit-identical to the version without effects.
- Listening sheet with every effect time: `test-output/m6/with-effects/LISTENING.md`.
