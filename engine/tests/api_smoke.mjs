// End-to-end smoke test against a running engine: node tests/api_smoke.mjs <song> <song> [...]
const API = process.env.NEXDJ_API || "http://127.0.0.1:8765";
const songs = process.argv.slice(2);
if (songs.length < 2) throw new Error("pass at least two song paths");

async function call(method, path, body) {
  const r = await fetch(API + path, {
    method,
    headers: body ? { "content-type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await r.text();
  if (!r.ok) throw new Error(`${method} ${path} -> ${r.status} ${text}`);
  return text ? JSON.parse(text) : null;
}
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
async function job(j) {
  for (;;) {
    const s = await call("GET", `/api/jobs/${j.id}`);
    if (s.status === "done") return s.result;
    if (s.status === "error") throw new Error(`job ${s.kind} failed: ${s.error}`);
    await wait(500);
  }
}

const t0 = Date.now();
const lap = (m) => console.log(`${((Date.now() - t0) / 1000).toFixed(1)}s  ${m}`);
console.log(await call("GET", "/api/health"));
let p = await call("POST", "/api/projects", { name: "Smoke test mix" });
lap(`project ${p.id}`);
p = await call("POST", `/api/projects/${p.id}/tracks/paths`, { paths: songs });
for (;;) {
  p = await call("GET", `/api/projects/${p.id}`);
  if (p.tracks.every((t) => t.status === "ready" || t.status === "error")) break;
  await wait(1000);
}
lap("analysed: " + p.tracks.map((t) => `${t.title.slice(0, 20)} ${t.analysis?.bpm ?? t.error}`).join(" | "));
await job((await call("POST", `/api/projects/${p.id}/mix`, { settings: { style: "afrobeats", energy: "gradual" } })).job);
p = await call("GET", `/api/projects/${p.id}`);
lap(`mix quality ${p.timeline.quality}, ${(p.timeline.duration / 60).toFixed(1)} min`);
for (const t of p.timeline.transitions) console.log(`   T${t.index + 1} ${t.label} ${t.bars} bars ${t.score} ${t.grade} — ${t.reason}`);
const before = JSON.stringify(p.timeline.transitions[0]);
const rg = await job((await call("POST", `/api/projects/${p.id}/transitions/0/regenerate`, {})).job);
p = await call("GET", `/api/projects/${p.id}`);
lap(`regenerated T1 -> ${p.timeline.transitions[0].label} ${p.timeline.transitions[0].bars} bars, score ${rg.score}; changed=${before !== JSON.stringify(p.timeline.transitions[0])}`);
await call("POST", `/api/projects/${p.id}/transitions/0/lock`, { locked: true });
const prev = await fetch(`${API}/api/projects/${p.id}/transitions/0/preview`);
lap(`preview ${prev.status} ${prev.headers.get("content-type")} ${(await prev.arrayBuffer()).byteLength} bytes`);
const r = await job((await call("POST", `/api/projects/${p.id}/render`)).job);
lap(`rendered ${JSON.stringify(r)}`);
const mp3 = await fetch(`${API}/api/projects/${p.id}/audio/mix.mp3`, { headers: { range: "bytes=0-99" } });
lap(`mix.mp3 range request -> ${mp3.status}`);
const ex = await job((await call("POST", `/api/projects/${p.id}/export`, { format: "mp3", bitrate: "320k" })).job);
lap(`exported ${ex.path}`);
const tl = await call("GET", `/api/projects/${p.id}/tracklist`);
console.log(tl.text);
