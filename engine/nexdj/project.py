"""Projects on disk: one folder per mix with project.json, uploaded media and renders."""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from .paths import data_dir

_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def _lock(pid: str) -> threading.RLock:
    with _locks_guard:
        return _locks.setdefault(pid, threading.RLock())


def projects_dir() -> Path:
    p = data_dir() / "projects"
    p.mkdir(parents=True, exist_ok=True)
    return p


def safe_name(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:150] or "file"


class ProjectStore:
    def path(self, pid: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{12}", pid):
            raise KeyError(pid)
        return projects_dir() / pid

    def create(self, name: str) -> dict:
        pid = uuid.uuid4().hex[:12]
        d = self.path(pid)
        (d / "media").mkdir(parents=True)
        (d / "renders").mkdir()
        proj = {"id": pid, "name": name.strip() or "Untitled mix", "created": time.time(), "updated": time.time(),
                "tracks": [], "settings": None, "plan": None, "render": None}
        self.save(proj)
        return proj

    def list(self) -> list[dict]:
        out = []
        for f in projects_dir().glob("*/project.json"):
            try:
                p = json.loads(f.read_text("utf-8"))
                out.append({"id": p["id"], "name": p["name"], "updated": p.get("updated"), "tracks": len(p["tracks"]),
                            "quality": (p.get("plan") or {}).get("quality"), "rendered": bool(p.get("render"))})
            except (OSError, ValueError, KeyError):
                continue
        return sorted(out, key=lambda p: -(p["updated"] or 0))

    def load(self, pid: str) -> dict:
        f = self.path(pid) / "project.json"
        if not f.exists():
            raise KeyError(pid)
        return json.loads(f.read_text("utf-8"))

    def save(self, proj: dict) -> None:
        proj["updated"] = time.time()
        d = self.path(proj["id"])
        tmp = d / "project.json.tmp"
        tmp.write_text(json.dumps(proj, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(d / "project.json")

    def update(self, pid: str, fn) -> dict:
        """Load, modify with fn(project), save — atomically with respect to other threads."""
        with _lock(pid):
            proj = self.load(pid)
            fn(proj)
            self.save(proj)
            return proj

    def delete(self, pid: str) -> None:
        with _lock(pid):
            shutil.rmtree(self.path(pid), ignore_errors=True)
