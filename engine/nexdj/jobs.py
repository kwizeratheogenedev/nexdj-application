"""Background jobs with progress, so the UI stays responsive during long audio work."""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Job:
    id: str
    kind: str
    project_id: str | None
    status: str = "queued"          # queued | running | done | error
    progress: float = 0.0
    message: str = ""
    result: Any = None
    error: str | None = None
    created: float = field(default_factory=time.time)
    finished: float | None = None

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("id", "kind", "project_id", "status", "progress", "message",
                                              "result", "error", "created", "finished")}


class JobManager:
    def __init__(self, workers: int = 2):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="nexdj-job")
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def submit(self, kind: str, fn: Callable[[Callable[[float, str], None]], Any], project_id: str | None = None) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, project_id=project_id)
        with self._lock:
            self._jobs[job.id] = job
            self._trim()

        def progress(p: float, msg: str = ""):
            job.progress = float(max(job.progress, min(p, 1.0)))
            if msg:
                job.message = msg

        def run():
            job.status = "running"
            try:
                job.result = fn(progress)
                job.progress = 1.0
                job.status = "done"
            except Exception as e:  # report every failure to the UI instead of dying silently
                job.error = str(e) or e.__class__.__name__
                job.status = "error"
                traceback.print_exc()
            finally:
                job.finished = time.time()

        self._pool.submit(run)
        return job

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def active(self, project_id: str, kind: str | None = None) -> Job | None:
        for j in self._jobs.values():
            if j.project_id == project_id and j.status in ("queued", "running") and (kind is None or j.kind == kind):
                return j
        return None

    def _trim(self, keep: int = 200):
        if len(self._jobs) > keep:
            done = sorted((j for j in self._jobs.values() if j.finished), key=lambda j: j.finished)
            for j in done[: len(self._jobs) - keep]:
                self._jobs.pop(j.id, None)
