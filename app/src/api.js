// Thin client for the local NexDJ engine.
// The desktop shell injects the engine's port; the browser build uses the default port.
export const API = window.__NEXDJ_API__ || import.meta.env.VITE_NEXDJ_API || "http://127.0.0.1:8765";

async function request(method, path, body, isForm = false) {
  let res;
  try {
    res = await fetch(API + path, {
      method,
      headers: body && !isForm ? { "content-type": "application/json" } : undefined,
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
    });
  } catch {
    throw new Error("Can't reach the NexDJ engine. Is it running?");
  }
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) throw new Error(data?.detail?.toString() || `Request failed (${res.status})`);
  return data;
}

export const api = {
  health: () => request("GET", "/api/health"),
  options: () => request("GET", "/api/options"),
  projects: () => request("GET", "/api/projects"),
  createProject: (name) => request("POST", "/api/projects", { name }),
  project: (id) => request("GET", `/api/projects/${id}`),
  renameProject: (id, name) => request("PATCH", `/api/projects/${id}`, { name }),
  deleteProject: (id) => request("DELETE", `/api/projects/${id}`),
  upload: (id, files) => {
    const fd = new FormData();
    for (const f of files) fd.append("files", f, f.name);
    return request("POST", `/api/projects/${id}/tracks/upload`, fd, true);
  },
  addPaths: (id, paths) => request("POST", `/api/projects/${id}/tracks/paths`, { paths }),
  removeTrack: (id, tid) => request("DELETE", `/api/projects/${id}/tracks/${tid}`),
  retryAnalysis: (id) => request("POST", `/api/projects/${id}/analyze`),
  mix: (id, settings, order) => request("POST", `/api/projects/${id}/mix`, { settings, order }),
  regenerate: (id, idx, overrides = {}) => request("POST", `/api/projects/${id}/transitions/${idx}/regenerate`, overrides),
  lock: (id, idx, locked) => request("POST", `/api/projects/${id}/transitions/${idx}/lock`, { locked }),
  editTransition: (id, idx, edit) => request("POST", `/api/projects/${id}/transitions/${idx}/edit`, edit),
  undo: (id) => request("POST", `/api/projects/${id}/undo`),
  redo: (id) => request("POST", `/api/projects/${id}/redo`),
  presets: () => request("GET", "/api/presets"),
  savePreset: (name, settings) => request("PUT", `/api/presets/${encodeURIComponent(name)}`, { settings }),
  deletePreset: (name) => request("DELETE", `/api/presets/${encodeURIComponent(name)}`),
  render: (id) => request("POST", `/api/projects/${id}/render`),
  exportMix: (id, opts) => request("POST", `/api/projects/${id}/export`, opts),
  job: (jobId) => request("GET", `/api/jobs/${jobId}`),
  previewUrl: (id, idx, v) => `${API}/api/projects/${id}/transitions/${idx}/preview?v=${encodeURIComponent(v)}`,
  mixUrl: (id, v) => `${API}/api/projects/${id}/audio/mix.mp3?v=${v}`,
  fileUrl: (path) => API + path,
};

// Poll a job until it finishes. onProgress receives the job object.
export async function waitForJob(job, onProgress) {
  for (;;) {
    const j = await api.job(job.id);
    onProgress?.(j);
    if (j.status === "done") return j.result;
    if (j.status === "error") throw new Error(j.error || "Job failed");
    await new Promise((r) => setTimeout(r, 400));
  }
}

export function fmtTime(s) {
  if (s == null || !isFinite(s)) return "–";
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
}
