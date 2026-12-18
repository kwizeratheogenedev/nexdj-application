"""M6 evaluation: run the engine over real songs per genre and measure where it fails.

    python scripts/eval_genres.py sets.json --out test-output/m6/baseline [--render] [--workers 3]

sets.json: {"rumba": {"style": "rumba", "files": ["a.wav", ...]}, "bongo": {...}}

For every song it checks the analyser's beat grid against the audio *independently*:
  - grid_drift_ms: per 16-beat window, how far (ms) the onsets sit from our grid (median / p90)
  - drift_windows: share of windows where the music is >25 ms off our grid
  - beat_salience: onset strength on our beats vs half-way between them (<1.15 = weak/maybe off-beat)
  - downbeat_margin: how clearly one of the 4 bar phases wins (1.0 = no preference)
Then it builds one mix per genre and records each transition's score, type, issues and metrics.
Writes report.md and results.json in --out.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))

SR = 22050
HOP = 128  # 5.8 ms resolution for the grid check


def _cache():
    from nexdj.analysis.analyzer import AnalysisCache
    from nexdj.paths import data_dir
    return AnalysisCache(data_dir() / "analysis")


def analyse(path: str) -> dict:
    t = time.time()
    a = _cache().analyze(path)
    return {"path": path, "seconds": round(time.time() - t, 1)}


def grid_check(a) -> dict:
    import librosa
    from nexdj.audio.io import SAMPLE_RATE, decode
    y = decode(a.path, SAMPLE_RATE).mean(axis=1)
    y = librosa.resample(y, orig_sr=SAMPLE_RATE, target_sr=SR, res_type="soxr_hq")
    env = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP)
    env = env / (env.mean() + 1e-9)
    beats = np.array(a.beats)
    fr = lambda t: np.clip(np.round(t * SR / HOP).astype(int), 0, len(env) - 1)  # noqa: E731
    max_lag = int(0.07 * SR / HOP)
    offsets = []
    for i in range(0, len(beats) - 16, 8):
        seg = beats[i:i + 16]
        base = fr(seg)
        scores = [env[np.clip(base + l, 0, len(env) - 1)].sum() for l in range(-max_lag, max_lag + 1)]
        if max(scores) < 16 * 1.2:  # no clear onsets here (breakdown / intro)
            continue
        offsets.append((int(np.argmax(scores)) - max_lag) * HOP / SR * 1000)
    offsets = np.abs(np.array(offsets)) if offsets else np.array([0.0])
    period = 60.0 / a.bpm
    on = env[fr(beats)].mean()
    off = env[fr(beats + period / 2)].mean()
    strength = env[fr(beats)]
    phases = sorted([strength[p::4].mean() for p in range(4)], reverse=True)
    return {
        "grid_drift_ms_median": round(float(np.median(offsets)), 1),
        "grid_drift_ms_p90": round(float(np.percentile(offsets, 90)), 1),
        "drift_windows": round(float((offsets > 25).mean()), 3),
        "beat_salience": round(float(on / (off + 1e-9)), 2),
        "downbeat_margin": round(float(phases[0] / (phases[1] + 1e-9)), 2),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sets")
    ap.add_argument("--out", required=True)
    ap.add_argument("--render", action="store_true", help="also render each genre mix to MP3 for listening")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    sets = json.loads(Path(args.sets).read_text("utf-8"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    files = sorted({f for s in sets.values() for f in s["files"]})
    t0 = time.time()
    with ProcessPoolExecutor(args.workers) as ex:
        timings = {r["path"]: r["seconds"] for r in ex.map(analyse, files)}
    print(f"analysed {len(files)} songs in {time.time() - t0:.0f}s", flush=True)

    from nexdj.mixing.mixer import create_mix, describe
    from nexdj.mixing.styles import MixSettings
    cache = _cache()
    results = {"sets": {}}
    for name, s in sets.items():
        tracks = [cache.analyze(f) for f in s["files"]]
        songs = []
        for a in tracks:
            g = grid_check(a)
            songs.append({"title": a.title, "bpm": a.bpm, "key": a.key, "camelot": a.camelot,
                          "key_conf": a.key_confidence, "energy": a.energy, "lufs": a.lufs,
                          "n_bars": a.n_bars, "intro_end": a.intro_end_bar, "outro_start": a.outro_start_bar,
                          "vocal_mean": round(float(np.mean(a.bar_vocal)), 2) if a.bar_vocal else 0,
                          "warnings": a.warnings, "analysis_s": timings.get(a.path), **g})
            print(f"  {name:6s} {a.title[:38]:38s} {a.bpm:6.1f}  drift {g['grid_drift_ms_median']:5.1f}/"
                  f"{g['grid_drift_ms_p90']:5.1f} ms  sal {g['beat_salience']:.2f}  db {g['downbeat_margin']:.2f}",
                  flush=True)
        settings = MixSettings(style=s.get("style", "club")).validate()
        t = time.time()
        ordered, plan = create_mix(tracks, settings)
        d = describe(ordered, plan)
        trs = [{k: tr.get(k) for k in ("type", "bars", "score", "grade", "issues", "metrics", "reason",
                                         "from_title", "to_title", "nudge_ms")} for tr in d["transitions"]]
        mix = {"quality": d["quality"], "minutes": round(d["duration"] / 60, 1),
               "plan_seconds": round(time.time() - t, 1), "order": [x["title"] for x in d["songs"]],
               "transitions": trs, "log": d["log"]}
        print(f"  {name}: mix quality {d['quality']}, {len(trs)} transitions, {mix['minutes']} min", flush=True)
        if args.render:
            from nexdj.audio.io import encode_mp3
            from nexdj.render.renderer import render_mix
            wav = out / f"{name}.wav"
            render_mix(ordered, plan.transitions, wav, song_effects=plan.song_effects)
            encode_mp3(wav, out / f"{name}.mp3")
            wav.unlink()
            mix["mp3"] = str(out / f"{name}.mp3")
        results["sets"][name] = {"style": s.get("style"), "songs": songs, "mix": mix}

    (out / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), "utf-8")
    (out / "report.md").write_text(report(results), "utf-8")
    print(f"wrote {out / 'report.md'}")


def report(r: dict) -> str:
    L = ["# M6 evaluation\n"]
    for name, s in r["sets"].items():
        songs, mix = s["songs"], s["mix"]
        L.append(f"## {name} (style {s['style']}): mix quality {mix['quality']}, {mix['minutes']} min\n")
        L.append("| Song | BPM | Key | conf | drift med/p90 ms | off-grid windows | salience | downbeat | warnings |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for g in songs:
            L.append(f"| {g['title'][:40]} | {g['bpm']} | {g['camelot']} | {g['key_conf']} | "
                     f"{g['grid_drift_ms_median']}/{g['grid_drift_ms_p90']} | {g['drift_windows']:.0%} | "
                     f"{g['beat_salience']} | {g['downbeat_margin']} | {'; '.join(g['warnings'])} |")
        L.append("\n| # | Type | Bars | Score | Issues |")
        L.append("|---|---|---|---|---|")
        for i, t in enumerate(mix["transitions"], 1):
            L.append(f"| T{i} | {t['type']} | {t['bars']} | {t['score']} | {'; '.join(t['issues'])} |")
        scores = [t["score"] for t in mix["transitions"]]
        if scores:
            L.append(f"\nTransitions: mean {np.mean(scores):.1f}, min {min(scores):.1f}, "
                     f"below 78: {sum(x < 78 for x in scores)}; types: "
                     + ", ".join(f"{k} {v}" for k, v in sorted(_count(t['type'] for t in mix['transitions']).items())))
        L.append("")
    return "\n".join(L)


def _count(it):
    c = {}
    for x in it:
        c[x] = c.get(x, 0) + 1
    return c


if __name__ == "__main__":
    main()
