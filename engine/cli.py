"""NexDJ command line.

    python cli.py analyze song.mp3 [...]
    python cli.py mix song1.mp3 song2.mp3 ... -o mix.wav [--style club] [--energy gradual] [--mp3]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from nexdj.analysis.analyzer import AnalysisCache  # noqa: E402
from nexdj.audio.io import encode_mp3  # noqa: E402
from nexdj.mixing.mixer import create_mix, describe  # noqa: E402
from nexdj.mixing.styles import STYLES, MixSettings  # noqa: E402
from nexdj.paths import data_dir  # noqa: E402
from nexdj.render.renderer import render_mix  # noqa: E402


def _progress(p, msg):
    print(f"  [{p * 100:5.1f}%] {msg}", flush=True)


def cmd_analyze(args):
    cache = AnalysisCache(data_dir() / "analysis")
    for f in args.files:
        t = time.time()
        a = cache.analyze(f)
        print(json.dumps(a.summary(), indent=2, ensure_ascii=False))
        print(f"  ({time.time() - t:.1f}s)")


def cmd_mix(args):
    cache = AnalysisCache(data_dir() / "analysis")
    tracks = []
    for f in args.files:
        print(f"Analysing {Path(f).name}")
        tracks.append(cache.analyze(f))
    settings = MixSettings(style=args.style, energy=args.energy, vocals=args.vocals, effects=args.effects,
                           transition_length=int(args.bars) if args.bars and args.bars.isdigit() else (args.bars or "auto"),
                           target_minutes=args.minutes, keep_order=args.keep_order).validate()
    t = time.time()
    ordered, plan = create_mix(tracks, settings, _progress)
    d = describe(ordered, plan)
    print(f"\nPlanned in {time.time() - t:.1f}s — Mix quality {d['quality']}/100, {d['duration'] / 60:.1f} min")
    for s in d["songs"]:
        print(f"  {s['start'] / 60:5.2f}m  {s['title'][:40]:40s} {s['bpm']:6.1f} BPM  {s['camelot']:>3}")
    for tr in d["transitions"]:
        print(f"\n  T{tr['index'] + 1} @ {tr['start'] / 60:.2f}m  {tr['label']} {tr['bars']} bars — "
              f"{tr['score']} ({tr['grade']})\n     why: {tr['reason']}")
        for issue in tr["issues"]:
            print(f"     ! {issue}")
    out = Path(args.out)
    t = time.time()
    render_mix(ordered, plan.transitions, out.with_suffix(".wav"), _progress, song_effects=plan.song_effects)
    print(f"Rendered {out.with_suffix('.wav')} in {time.time() - t:.1f}s")
    if args.mp3:
        encode_mp3(out.with_suffix(".wav"), out.with_suffix(".mp3"))
        print(f"Wrote {out.with_suffix('.mp3')}")
    with open(out.with_suffix(".plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan.to_dict(), f, indent=1)


def main():
    p = argparse.ArgumentParser(prog="nexdj")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze")
    a.add_argument("files", nargs="+")
    a.set_defaults(fn=cmd_analyze)
    m = sub.add_parser("mix")
    m.add_argument("files", nargs="+")
    m.add_argument("-o", "--out", default="mix.wav")
    m.add_argument("--style", default="club", choices=sorted(STYLES))
    m.add_argument("--energy", default="gradual")
    m.add_argument("--vocals", default="auto")
    m.add_argument("--effects", default="professional")
    m.add_argument("--bars", default=None)
    m.add_argument("--minutes", type=float, default=None)
    m.add_argument("--keep-order", action="store_true")
    m.add_argument("--mp3", action="store_true")
    m.set_defaults(fn=cmd_mix)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    main()
