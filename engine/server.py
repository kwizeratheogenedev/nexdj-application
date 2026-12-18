"""Start the NexDJ engine: python server.py [--port 8765] [--parent-pid PID]

In the desktop app the Tauri shell starts this (bundled by PyInstaller) and passes its own
process id, so the engine exits by itself if the app ever disappears without cleaning up.
"""
import argparse
import multiprocessing
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


def watch_parent(pid: int) -> None:
    """Exit as soon as process `pid` ends."""
    def wait():
        if os.name == "nt":
            import ctypes
            SYNCHRONIZE = 0x00100000
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(SYNCHRONIZE, False, pid)
            if not h:
                os._exit(0)  # parent already gone
            k32.WaitForSingleObject(h, 0xFFFFFFFF)
        else:
            import time
            while True:
                try:
                    os.kill(pid, 0)
                except OSError:
                    break
                time.sleep(1)
        os._exit(0)
    threading.Thread(target=wait, daemon=True, name="parent-watch").start()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--parent-pid", type=int, default=None)
    ap.add_argument("--analyze", metavar="FILE", help="diagnostic: analyse one file in-process and print the result")
    args = ap.parse_args()

    if args.analyze:
        import faulthandler
        import json
        faulthandler.enable()
        from nexdj.analysis.analyzer import analyze_file
        a = analyze_file(args.analyze, lambda p, m: print(f"  {p * 100:5.1f}% {m}", flush=True))
        print(json.dumps(a.summary(), indent=1, ensure_ascii=False))
        return

    from nexdj.paths import data_dir
    # Numba (used by librosa) caches compiled code; keep it in our data folder, never the install folder.
    os.environ.setdefault("NUMBA_CACHE_DIR", str(data_dir() / "numba-cache"))
    if args.parent_pid:
        watch_parent(args.parent_pid)

    import uvicorn
    from nexdj.server.app import app
    print(f"NexDJ engine starting on 127.0.0.1:{args.port} (data: {data_dir()})", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")


if __name__ == "__main__":
    multiprocessing.freeze_support()  # required for the analysis worker processes in the bundled build
    main()
