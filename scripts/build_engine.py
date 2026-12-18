"""Package the engine with PyInstaller and stage it (plus FFmpeg) for the desktop installer.

    python scripts/build_engine.py --ffmpeg C:/path/to/lgpl/ffmpeg.exe
    python scripts/build_engine.py --allow-gpl-ffmpeg        # internal test builds only

Output: app/src-tauri/stage/engine/{nexdj-engine.exe, _internal/, ffmpeg.exe}
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
STAGE = ROOT / "app" / "src-tauri" / "stage" / "engine"
WORK = ROOT / "build" / "pyinstaller"


def ffmpeg_info(exe: str) -> str:
    out = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True, check=True).stdout
    return out


def write_notice(ffmpeg: str, info: str, licence: str):
    """LGPL obligations: say what is bundled, ship the licence text, point to the exact source."""
    version = info.splitlines()[0]
    commit = re.search(r"-g([0-9a-f]{7,40})", version)
    lic = next((p for p in (Path(ffmpeg).parent / "LICENSE.txt", Path(ffmpeg).parent.parent / "LICENSE.txt")
                if p.exists()), None)
    if lic:
        shutil.copy2(lic, STAGE / "FFMPEG-LICENSE.txt")
    elif "GPL" not in licence.split()[0]:
        print("WARNING: no LICENSE.txt found next to this FFmpeg build; add the licence text by hand.")
    lines = [
        "NexDJ Music includes FFmpeg (ffmpeg.exe), an unmodified, separate program that the app runs",
        "to decode and encode audio. NexDJ Music is not part of FFmpeg and FFmpeg is not linked into it.",
        "",
        f"Licence: {licence}" + (" (full text in FFMPEG-LICENSE.txt)" if lic else ""),
        f"Build:   {version}",
        "",
        "Source code for this exact build:",
        "  FFmpeg:  https://git.ffmpeg.org/ffmpeg.git"
        + (f" (commit {commit.group(1)})" if commit else ""),
        "  Build scripts and the bundled third-party libraries: https://github.com/BtbN/FFmpeg-Builds",
        "  FFmpeg legal information: https://ffmpeg.org/legal.html",
        "",
        "You may replace ffmpeg.exe in this folder with your own build of FFmpeg.",
    ]
    (STAGE / "FFMPEG-NOTICE.txt").write_text("\n".join(lines) + "\n", "utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", help="ffmpeg executable to bundle (should be an LGPL build)")
    ap.add_argument("--allow-gpl-ffmpeg", action="store_true",
                    help="allow a GPL FFmpeg build (internal testing only, never distribute)")
    args = ap.parse_args()

    ffmpeg = args.ffmpeg or shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("No FFmpeg found. Pass --ffmpeg path/to/ffmpeg.exe")
    info = ffmpeg_info(ffmpeg)
    gpl = "--enable-gpl" in info
    if "--enable-nonfree" in info:
        sys.exit("This FFmpeg build is 'nonfree' and may not be redistributed at all.")
    if "atempo" not in subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True).stdout:
        sys.exit("This FFmpeg build has no 'atempo' filter.")
    if gpl and not args.allow_gpl_ffmpeg:
        sys.exit("This FFmpeg build is GPL. Use an LGPL build for anything you distribute, "
                 "or pass --allow-gpl-ffmpeg for an internal test build.")

    print("Running PyInstaller…", flush=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(WORK / "dist"), "--workpath", str(WORK / "work"),
                    str(ENGINE / "nexdj-engine.spec")], cwd=ENGINE, check=True)

    if STAGE.exists():
        shutil.rmtree(STAGE)
    shutil.copytree(WORK / "dist" / "nexdj-engine", STAGE)
    shutil.copy2(ffmpeg, STAGE / Path(ffmpeg).name.lower())
    licence = "GPL - INTERNAL TEST BUILD, DO NOT DISTRIBUTE" if gpl else (
        "LGPL v3 or later" if "--enable-version3" in info else "LGPL v2.1 or later")
    write_notice(ffmpeg, info, licence)
    size = sum(f.stat().st_size for f in STAGE.rglob("*") if f.is_file()) / 1e6
    print(f"Staged engine at {STAGE} ({size:.0f} MB, FFmpeg: {licence})")


if __name__ == "__main__":
    main()
