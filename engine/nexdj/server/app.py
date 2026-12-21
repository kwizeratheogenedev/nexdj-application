"""Local HTTP API for the NexDJ UI. Binds to 127.0.0.1 only."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import __version__
from ..analysis.analyzer import AnalysisCache, TrackAnalysis
from ..audio.io import SUPPORTED_EXTENSIONS, encode_mp3, write_wav
from ..jobs import JobManager
from ..mixing.mixer import MixPlan, create_mix, describe, edit_transition, overall, regenerate, render_key
from ..mixing.styles import ENERGY_CURVES, SONG_FX_GAPS, STYLES, TYPE_LABELS, MixSettings
from ..paths import data_dir
from ..project import ProjectStore, safe_name
from ..quality.checker import grade
from ..render.renderer import SourceCache, render_mix, render_transition, update_mix

app = FastAPI(title="NexDJ Music engine", version=__version__)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^(http://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|https?://tauri\.localhost)$",
    allow_methods=["*"], allow_headers=["*"],
)

store = ProjectStore()
jobs = JobManager(workers=2)
cache = AnalysisCache(data_dir() / "analysis")
sources = SourceCache(size=4)


# ---------------------------------------------------------------- helpers
def _project(pid: str) -> dict:
    try:
        return store.load(pid)
    except KeyError:
        raise HTTPException(404, "Project not found")


def _analysis(fp: str) -> TrackAnalysis:
    f = cache.dir / f"{fp}.json"
    if not f.exists():
        raise HTTPException(409, "A song has not been analysed yet")
    return TrackAnalysis.from_dict(json.loads(f.read_text("utf-8")))


def _ordered_tracks(proj: dict) -> list[TrackAnalysis]:
    paths = {t["fingerprint"]: t["path"] for t in proj["tracks"]}
    out = []
    for fp in proj["plan"]["order"]:
        a = _analysis(fp)
        a.path = paths.get(fp, a.path)
        out.append(a)
    return out


def _view(proj: dict) -> dict:
    """Project as the UI wants it (analysis summaries + timeline)."""
    v = dict(proj)
    v["tracks"] = []
    for t in proj["tracks"]:
        row = dict(t)
        f = cache.dir / f"{t['fingerprint']}.json" if t.get("fingerprint") else None
        if t.get("status") == "ready" and f and f.exists():
            a = TrackAnalysis.from_dict(json.loads(f.read_text("utf-8")))
            row["analysis"] = a.summary()
        v["tracks"].append(row)
    if proj.get("plan"):
        try:
            v["timeline"] = describe(_ordered_tracks(proj), MixPlan.from_dict(proj["plan"]))
        except HTTPException:
            v["timeline"] = None
    job = jobs.active(proj["id"])
    v["job"] = job.to_dict() if job else None
    h = v.pop("history", None) or {}
    v["history"] = {"undo": h["undo"][-1]["label"] if h.get("undo") else None,
                    "redo": h["redo"][-1]["label"] if h.get("redo") else None}
    if v.get("render") and proj.get("plan"):
        key = v["render"].get("key")
        v["render"] = dict(v["render"], stale=bool(key) and key != render_key(MixPlan.from_dict(proj["plan"])))
    return v


def _invalidate_render(proj: dict) -> None:
    proj["render"] = None


HISTORY_MAX = 30


def _set_plan(proj: dict, plan: dict, label: str, settings: dict | None = None) -> None:
    """Change the project's plan and remember the old one for undo.

    The rendered audio is kept: the view marks it out of date, and the next render only
    redoes the part that changed (or nothing, if an undo brings back the rendered plan).
    """
    h = proj.get("history") or {"undo": [], "redo": []}
    if proj.get("plan"):
        h["undo"] = (h.get("undo", []) + [{"label": label, "plan": proj["plan"], "settings": proj.get("settings")}])[-HISTORY_MAX:]
    h["redo"] = []
    proj["history"] = h
    proj["plan"] = plan
    if settings is not None:
        proj["settings"] = settings


# ---------------------------------------------------------------- meta
@app.get("/api/health")
def health():
    return {"ok": True, "version": __version__, "data_dir": str(data_dir())}


@app.get("/api/options")
def options():
    return {
        "styles": [{"id": k, "label": v.label, "bars": v.bars} for k, v in STYLES.items()],
        "energy": list(ENERGY_CURVES),
        "vocals": ["auto", "avoid", "instrumental", "vocal"],
        "effects": ["minimal", "professional", "creative", "heavy"],
        "song_effects": list(SONG_FX_GAPS),
        "lengths": ["auto", "short", "medium", "long"],
        "transition_types": TYPE_LABELS,
        "formats": list(sorted(e.lstrip(".") for e in SUPPORTED_EXTENSIONS)),
    }


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    j = jobs.get(job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return j.to_dict()


# ---------------------------------------------------------------- projects
class NewProject(BaseModel):
    name: str = "Untitled mix"


@app.get("/api/projects")
def list_projects():
    return store.list()


@app.post("/api/projects")
def new_project(body: NewProject):
    return _view(store.create(body.name))


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _view(_project(pid))


@app.patch("/api/projects/{pid}")
def rename_project(pid: str, body: NewProject):
    _project(pid)
    return _view(store.update(pid, lambda p: p.update(name=body.name.strip() or p["name"])))


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _project(pid)
    store.delete(pid)
    return {"ok": True}


# ---------------------------------------------------------------- tracks
def _add_track(proj: dict, path: Path, title: str | None = None) -> dict:
    row = {"id": hashlib.sha1(f"{path}{time.time()}".encode()).hexdigest()[:10], "path": str(path),
           "title": title or path.stem, "status": "pending", "fingerprint": None, "error": None}
    proj["tracks"].append(row)
    return row


class AddPaths(BaseModel):
    paths: list[str]


@app.post("/api/projects/{pid}/tracks/paths")
def add_tracks_by_path(pid: str, body: AddPaths):
    """Desktop build: add files already on disk (no copying)."""
    _project(pid)
    files = []
    for p in body.paths:
        path = Path(p)
        if path.is_dir():
            files += sorted(f for f in path.iterdir() if f.suffix.lower() in SUPPORTED_EXTENSIONS)
        elif path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
            files.append(path)
    if not files:
        raise HTTPException(400, "No supported audio files found")
    store.update(pid, lambda proj: [_add_track(proj, f) for f in files])
    return _start_analysis(pid)


@app.post("/api/projects/{pid}/tracks/upload")
async def upload_tracks(pid: str, files: list[UploadFile] = File(...)):
    """Browser build: copy uploaded files into the project's media folder."""
    _project(pid)
    media = store.path(pid) / "media"
    saved = []
    for f in files:
        name = safe_name(Path(f.filename or "song").name)
        if Path(name).suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        dest = media / name
        i = 1
        while dest.exists():
            dest = media / f"{Path(name).stem} ({i}){Path(name).suffix}"
            i += 1
        with open(dest, "wb") as out:
            shutil.copyfileobj(f.file, out, 1 << 20)
        saved.append(dest)
    if not saved:
        raise HTTPException(400, "No supported audio files in the upload")
    store.update(pid, lambda proj: [_add_track(proj, f) for f in saved])
    return _start_analysis(pid)


@app.delete("/api/projects/{pid}/tracks/{tid}")
def remove_track(pid: str, tid: str):
    def fn(proj):
        before = len(proj["tracks"])
        removed = [t for t in proj["tracks"] if t["id"] == tid]
        proj["tracks"] = [t for t in proj["tracks"] if t["id"] != tid]
        if len(proj["tracks"]) == before:
            raise HTTPException(404, "Song not in project")
        if proj.get("plan") and removed and removed[0].get("fingerprint") in proj["plan"]["order"]:
            proj["plan"] = None
            proj["history"] = None
            _invalidate_render(proj)
        media = store.path(pid) / "media"
        for t in removed:
            p = Path(t["path"])
            if p.parent == media and p.exists():
                p.unlink()
    return _view(store.update(pid, fn))


def _analyze_one(path: str) -> dict:
    """Runs in a worker process."""
    from ..analysis.analyzer import AnalysisCache as _C
    from ..paths import data_dir as _d
    return _C(_d() / "analysis").analyze(path).summary()


_process_pool: ProcessPoolExecutor | None = None


def _pool() -> ProcessPoolExecutor:
    global _process_pool
    if _process_pool is None:
        _reset_pool()
    return _process_pool


def _reset_pool(workers: int | None = None) -> None:
    global _process_pool
    if _process_pool is not None:
        _process_pool.shutdown(wait=False, cancel_futures=True)
    n = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
    _process_pool = ProcessPoolExecutor(max_workers=n, initializer=_worker_init, initargs=(os.getpid(),))


def _worker_init(engine_pid: int) -> None:
    """Analysis workers exit by themselves if the engine process disappears (e.g. it was killed)."""
    import threading

    def wait():
        if os.name == "nt":
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x00100000, False, engine_pid)  # SYNCHRONIZE
            if h:
                k32.WaitForSingleObject(h, 0xFFFFFFFF)
        else:
            import time
            while os.getppid() == engine_pid:
                time.sleep(1)
        os._exit(0)
    threading.Thread(target=wait, daemon=True).start()


def _start_analysis(pid: str) -> dict:
    existing = jobs.active(pid, "analyze")
    if existing:
        return _view(_project(pid))

    def work(progress):
        while True:
            proj = store.load(pid)
            todo = [t for t in proj["tracks"] if t["status"] in ("pending",)]
            if not todo:
                break
            for t in todo:
                hit = cache.get(t["path"]) if Path(t["path"]).exists() else None
                if hit:
                    _set_track(pid, t["id"], status="ready", fingerprint=hit.fingerprint, title=t["title"])
            todo = [t for t in store.load(pid)["tracks"] if t["status"] == "pending"]
            if not todo:
                continue
            for t in todo:
                _set_track(pid, t["id"], status="analyzing")
            done = 0
            for attempt in range(2):
                retry = []
                try:
                    futures = {_pool().submit(_analyze_one, t["path"]): t for t in todo}
                except BrokenProcessPool:
                    _reset_pool()
                    futures = {_pool().submit(_analyze_one, t["path"]): t for t in todo}
                for fut in as_completed(futures):
                    t = futures[fut]
                    try:
                        s = fut.result()
                        _set_track(pid, t["id"], status="ready", fingerprint=s["fingerprint"])
                        done += 1
                    except BrokenProcessPool:
                        retry.append(t)  # a worker crashed; the whole pool is unusable now
                    except Exception as e:
                        _set_track(pid, t["id"], status="error", error=str(e))
                        done += 1
                    progress(done / len(todo), f"Analysed {done} of {len(todo)} songs")
                if not retry:
                    break
                _reset_pool()
                # second attempt runs one song at a time, so one bad file can't take others down
                todo = retry
                if attempt == 0:
                    _reset_pool(workers=1)
            for t in retry:
                _set_track(pid, t["id"], status="error", error="The analyser crashed on this file")
        return {"ok": True}

    def guarded(progress):
        try:
            return work(progress)
        except Exception as e:
            def fail(proj):
                for t in proj["tracks"]:
                    if t["status"] in ("analyzing", "pending"):
                        t.update(status="error", error=f"Analysis stopped: {e}")
            store.update(pid, fail)
            raise

    jobs.submit("analyze", guarded, pid)
    return _view(_project(pid))


def _set_track(pid: str, tid: str, **fields):
    def fn(proj):
        for t in proj["tracks"]:
            if t["id"] == tid:
                t.update(fields)
    store.update(pid, fn)


@app.post("/api/projects/{pid}/analyze")
def reanalyze(pid: str):
    def fn(proj):
        for t in proj["tracks"]:
            if t["status"] == "error":
                t.update(status="pending", error=None)
    store.update(pid, fn)
    return _start_analysis(pid)


@app.get("/api/projects/{pid}/tracks/{tid}/peaks")
def track_peaks(pid: str, tid: str):
    proj = _project(pid)
    t = next((t for t in proj["tracks"] if t["id"] == tid), None)
    if not t or not t.get("fingerprint"):
        raise HTTPException(404, "Song not analysed")
    a = _analysis(t["fingerprint"])
    return {"peaks": a.peaks, "duration": a.duration, "bar_energy": a.bar_energy, "bar_vocal": a.bar_vocal}


# ---------------------------------------------------------------- mixing
class MixRequest(BaseModel):
    settings: dict = {}
    order: list[str] | None = None   # track ids in the DJ's order (implies keep_order)


@app.post("/api/projects/{pid}/mix")
def make_mix(pid: str, body: MixRequest):
    proj = _project(pid)
    if jobs.active(pid):
        raise HTTPException(409, "Something is already running for this project")
    try:
        settings = MixSettings.from_dict(body.settings)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e))
    ready = [t for t in proj["tracks"] if t["status"] == "ready"]
    if body.order:
        by_id = {t["id"]: t for t in ready}
        ready = [by_id[i] for i in body.order if i in by_id]
        settings.keep_order = True
    if len(ready) < 2:
        raise HTTPException(400, "At least two analysed songs are needed")
    locked = {}
    if proj.get("plan"):
        order = proj["plan"]["order"]
        for i, tr in enumerate(proj["plan"]["transitions"]):
            if tr.get("locked") and i + 1 < len(order):
                locked[(order[i], order[i + 1])] = tr

    def work(progress):
        tracks = []
        for t in ready:
            a = _analysis(t["fingerprint"])
            a.path = t["path"]
            tracks.append(a)
        _, plan = create_mix(tracks, settings, progress, sources, locked)

        def save(p):
            _set_plan(p, plan.to_dict(), "Re-create mix" if p.get("plan") else "Create mix", settings.to_dict())
        store.update(pid, save)
        return {"quality": plan.quality}

    job = jobs.submit("mix", work, pid)
    return {"job": job.to_dict()}


class RegenRequest(BaseModel):
    type: str | None = None
    bars: int | None = None


@app.post("/api/projects/{pid}/transitions/{idx}/regenerate")
def regen_transition(pid: str, idx: int, body: RegenRequest | None = None):
    proj = _project(pid)
    if not proj.get("plan"):
        raise HTTPException(400, "Create a mix first")
    if not 0 <= idx < len(proj["plan"]["transitions"]):
        raise HTTPException(404, "No such transition")
    if jobs.active(pid):
        raise HTTPException(409, "Something is already running for this project")
    overrides = {k: v for k, v in (body.model_dump() if body else {}).items() if v}

    def work(progress):
        progress(0.1, f"Regenerating transition {idx + 1}")
        p = store.load(pid)
        tracks = _ordered_tracks(p)
        plan = regenerate(tracks, MixPlan.from_dict(p["plan"]), idx, sources, overrides)

        store.update(pid, lambda pp: _set_plan(pp, plan.to_dict(), f"Regenerate transition {idx + 1}"))
        t = plan.transitions[idx]
        return {"score": t.score, "grade": grade(t.score)}

    try:
        job = jobs.submit("regenerate", work, pid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"job": job.to_dict()}


class EditRequest(BaseModel):
    type: str | None = None
    bars: int | None = None
    a_out_bar: int | None = None
    b_in_bar: int | None = None
    nudge_ms: float | None = None    # sent as null = line the beats up automatically


@app.post("/api/projects/{pid}/transitions/{idx}/edit")
def edit_transition_api(pid: str, idx: int, body: EditRequest):
    """Set a transition by hand: type, length, where A leaves, where B comes in, beat nudge."""
    proj = _project(pid)
    if not proj.get("plan"):
        raise HTTPException(400, "Create a mix first")
    if not 0 <= idx < len(proj["plan"]["transitions"]):
        raise HTTPException(404, "No such transition")
    if jobs.active(pid):
        raise HTTPException(409, "Something is already running for this project")
    edit = body.model_dump(exclude_unset=True)
    edit = {k: v for k, v in edit.items() if v is not None or k == "nudge_ms"}
    # check it now, so a bad request gets a clear answer instead of a failed job
    tracks = _ordered_tracks(proj)
    try:
        from ..mixing.plan import build_transition
        cur = MixPlan.from_dict(proj["plan"]).transitions
        t = cur[idx]
        ttype = edit.get("type") or t.type
        bars = edit.get("bars") or t.bars or MixSettings.from_dict(proj["plan"]["settings"]).bars
        build_transition(tracks[idx], tracks[idx + 1], cur[idx - 1] if idx else None, ttype, int(bars),
                         int(edit.get("a_out_bar", t.a_out_bar)), int(edit.get("b_in_bar", t.b_in_bar)),
                         float(edit.get("nudge_ms") or 0.0))
    except ValueError as e:
        raise HTTPException(400, str(e))

    def work(progress):
        progress(0.1, f"Applying your transition {idx + 1}")
        p = store.load(pid)
        plan = edit_transition(_ordered_tracks(p), MixPlan.from_dict(p["plan"]), idx, edit, sources)
        store.update(pid, lambda pp: _set_plan(pp, plan.to_dict(), f"Edit transition {idx + 1}"))
        t = plan.transitions[idx]
        return {"score": t.score, "grade": grade(t.score)}

    return {"job": jobs.submit("edit", work, pid).to_dict()}


def _step_history(pid: str, frm: str, to: str) -> dict:
    if jobs.active(pid):
        raise HTTPException(409, "Something is already running for this project")

    def fn(p):
        h = p.get("history") or {}
        if not h.get(frm):
            raise HTTPException(400, f"Nothing to {frm}")
        e = h[frm].pop()
        h.setdefault(to, []).append({"label": e["label"], "plan": p["plan"], "settings": p.get("settings")})
        p["plan"], p["settings"] = e["plan"], e["settings"]
        p["history"] = h
    return _view(store.update(pid, fn))


@app.post("/api/projects/{pid}/undo")
def undo(pid: str):
    _project(pid)
    return _step_history(pid, "undo", "redo")


@app.post("/api/projects/{pid}/redo")
def redo(pid: str):
    _project(pid)
    return _step_history(pid, "redo", "undo")


class LockRequest(BaseModel):
    locked: bool


@app.post("/api/projects/{pid}/transitions/{idx}/lock")
def lock_transition(pid: str, idx: int, body: LockRequest):
    def fn(p):
        if not p.get("plan") or not 0 <= idx < len(p["plan"]["transitions"]):
            raise HTTPException(404, "No such transition")
        plan = json.loads(json.dumps(p["plan"]))
        plan["transitions"][idx]["locked"] = body.locked
        _set_plan(p, plan, f"{'Lock' if body.locked else 'Unlock'} transition {idx + 1}")
    return _view(store.update(pid, fn))


@app.get("/api/projects/{pid}/transitions/{idx}/preview")
def preview_transition(pid: str, idx: int):
    """A short WAV of just this transition (8 s before to 8 s after)."""
    proj = _project(pid)
    if not proj.get("plan"):
        raise HTTPException(400, "Create a mix first")
    plan = MixPlan.from_dict(proj["plan"])
    if not 0 <= idx < len(plan.transitions):
        raise HTTPException(404, "No such transition")
    t = plan.transitions[idx]
    key = hashlib.sha1(json.dumps([plan.order[idx], plan.order[idx + 1], t.to_dict(),
                                   [x.to_dict() for x in plan.transitions[:idx]]], sort_keys=True).encode()).hexdigest()[:16]
    out = store.path(pid) / "renders" / f"preview-{idx}-{key}.wav"
    if not out.exists():
        for old in out.parent.glob(f"preview-{idx}-*.wav"):
            old.unlink(missing_ok=True)
        ta = render_transition(_ordered_tracks(proj), plan.transitions, idx, pad=8.0, cache=sources)
        from ..render.dsp import Limiter
        write_wav(out, Limiter().process(ta.mix))
    return FileResponse(out, media_type="audio/wav")


# ---------------------------------------------------------------- render / export
@app.post("/api/projects/{pid}/render")
def render(pid: str):
    proj = _project(pid)
    if not proj.get("plan"):
        raise HTTPException(400, "Create a mix first")
    if jobs.active(pid):
        raise HTTPException(409, "Something is already running for this project")

    def work(progress):
        p = store.load(pid)
        tracks = _ordered_tracks(p)
        plan = MixPlan.from_dict(p["plan"])
        rdir = store.path(pid) / "renders"
        wav = rdir / "mix.wav"
        rendered_plan = rdir / "rendered_plan.json"
        partial = None
        if p.get("render") and wav.exists() and rendered_plan.exists():
            old = MixPlan.from_dict(json.loads(rendered_plan.read_text("utf-8")))
            if old.order == plan.order:
                rendered_plan.unlink()  # if this is interrupted, the next render is a full one
                partial = update_mix(tracks, old.transitions, old.song_effects, plan.transitions, plan.song_effects,
                                     wav, lambda x, m: progress(x * 0.85, m), SourceCache(size=2))
                if partial is None:
                    progress(0.0, "Rendering the whole mix")
        if partial is None:
            rendered_plan.unlink(missing_ok=True)
            render_mix(tracks, plan.transitions, wav, lambda x, m: progress(x * 0.85, m), SourceCache(size=2),
                       song_effects=plan.song_effects)
        if partial is None or partial.get("changed") or not (rdir / "mix.mp3").exists():
            progress(0.9, "Making preview MP3")
            encode_mp3(wav, rdir / "mix.mp3", bitrate="192k")
        rendered_plan.write_text(json.dumps(plan.to_dict()), "utf-8")
        info = {"wav": "mix.wav", "mp3": "mix.mp3", "rendered": time.time(), "quality": overall(plan),
                "key": render_key(plan), "partial": partial}
        store.update(pid, lambda pp: pp.update(render=info))
        return info

    return {"job": jobs.submit("render", work, pid).to_dict()}


@app.get("/api/projects/{pid}/audio/{name}")
def mix_audio(pid: str, name: str):
    if name not in ("mix.mp3", "mix.wav"):
        raise HTTPException(404)
    f = store.path(pid) / "renders" / name
    if not f.exists():
        raise HTTPException(404, "Render the mix first")
    return FileResponse(f, media_type="audio/mpeg" if name.endswith("mp3") else "audio/wav")


class ExportRequest(BaseModel):
    format: str = "mp3"          # mp3 | wav
    bitrate: str = "320k"
    filename: str | None = None
    folder: str | None = None    # desktop build: write straight into this folder


@app.post("/api/projects/{pid}/export")
def export(pid: str, body: ExportRequest):
    proj = _project(pid)
    if not proj.get("render"):
        raise HTTPException(400, "Render the mix first")
    if _view(proj)["render"].get("stale"):
        raise HTTPException(400, "The mix changed since it was rendered. Update the audio first.")
    if body.format not in ("mp3", "wav"):
        raise HTTPException(400, "Format must be mp3 or wav")
    if body.bitrate not in ("128k", "192k", "256k", "320k"):
        raise HTTPException(400, "Unsupported bitrate")
    base = safe_name(body.filename or proj["name"])
    rdir = store.path(pid) / "renders"
    dest_dir = Path(body.folder) if body.folder else rdir / "exports"
    if body.folder and not dest_dir.is_dir():
        raise HTTPException(400, "Export folder does not exist")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{base}.{body.format}"

    def work(progress):
        progress(0.1, "Exporting")
        if body.format == "wav":
            shutil.copyfile(rdir / "mix.wav", dest)
        else:
            tracks = _ordered_tracks(store.load(pid))
            encode_mp3(rdir / "mix.wav", dest, body.bitrate,
                       {"title": proj["name"], "comment": "Mixed with NexDJ Music",
                        "description": " / ".join(t.title for t in tracks)})
        return {"path": str(dest), "file": dest.name, "download": None if body.folder else
                f"/api/projects/{pid}/exports/{dest.name}"}

    return {"job": jobs.submit("export", work, pid).to_dict()}


@app.get("/api/projects/{pid}/exports/{name}")
def download_export(pid: str, name: str):
    f = store.path(pid) / "renders" / "exports" / safe_name(name)
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(f, filename=f.name)


@app.get("/api/projects/{pid}/tracklist")
def tracklist(pid: str):
    proj = _project(pid)
    if not proj.get("plan"):
        raise HTTPException(400, "Create a mix first")
    d = describe(_ordered_tracks(proj), MixPlan.from_dict(proj["plan"]))
    lines = [f"{int(s['start'] // 60):02d}:{int(s['start'] % 60):02d}  {s['title']}" for s in d["songs"]]
    return {"text": "\n".join(lines)}


# ---------------------------------------------------------------- presets (your own saved settings)
def _presets_file() -> Path:
    return data_dir() / "presets.json"


def _load_presets() -> list[dict]:
    try:
        return json.loads(_presets_file().read_text("utf-8"))
    except (OSError, ValueError):
        return []


class PresetRequest(BaseModel):
    settings: dict


@app.get("/api/presets")
def list_presets():
    return _load_presets()


@app.put("/api/presets/{name}")
def save_preset(name: str, body: PresetRequest):
    name = name.strip()[:60]
    if not name:
        raise HTTPException(400, "Give the preset a name")
    try:
        settings = MixSettings.from_dict(body.settings).to_dict()
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e))
    settings.pop("keep_order", None)
    settings.pop("extra", None)
    presets = [p for p in _load_presets() if p["name"] != name] + [{"name": name, "settings": settings}]
    tmp = _presets_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(presets, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(_presets_file())
    return presets


@app.delete("/api/presets/{name}")
def delete_preset(name: str):
    presets = [p for p in _load_presets() if p["name"] != name]
    tmp = _presets_file().with_suffix(".tmp")
    tmp.write_text(json.dumps(presets, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(_presets_file())
    return presets
