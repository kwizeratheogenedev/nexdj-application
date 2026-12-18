import { useCallback, useEffect, useRef, useState } from "react";
import { api, fmtTime, waitForJob } from "./api.js";
import Timeline from "./Timeline.jsx";
import { isDesktop, listenForDrops, pickFolder, pickSongs, revealFile } from "./desktop.js";

const DEFAULT_SETTINGS = {
  style: "club", energy: "gradual", transition_length: "auto", vocals: "auto",
  effects: "professional", song_effects: "1-3", target_minutes: null,
};

const ENERGY_LABELS = { low: "Low", gradual: "Gradual build", medium: "Medium", high: "High", maximum: "Maximum", wave: "Waves" };
const VOCAL_LABELS = { auto: "Automatic", avoid: "Avoid vocal clashes", instrumental: "Prefer instrumental blends", vocal: "Vocal-to-vocal OK" };
const EFFECT_LABELS = { minimal: "Minimal", professional: "Professional", creative: "Creative", heavy: "Heavy" };
const SONG_FX_LABELS = { off: "Off", few: "A few (every 3–5 min)", "1-3": "Every 1–3 minutes", lots: "Lots (every 45–90 s)" };
const LENGTH_LABELS = { auto: "Style default", short: "Short (8 bars)", medium: "Medium (16 bars)", long: "Long (32 bars)" };
const GRADE_CLASS = { Excellent: "g-ex", Good: "g-good", "Needs improvement": "g-warn", Poor: "g-bad" };

export default function ProjectView({ id, options, onBack }) {
  const [project, setProject] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);           // {kind, progress, message}
  const [advanced, setAdvanced] = useState(() => localStorage.getItem("nexdj.advanced") === "1");
  const [settings, setSettings] = useState(DEFAULT_SETTINGS);
  const [selected, setSelected] = useState(null);
  const [playhead, setPlayhead] = useState(0);
  const [exported, setExported] = useState(null);
  const [exportOpts, setExportOpts] = useState({ format: "mp3", bitrate: "320k" });
  const [dragOver, setDragOver] = useState(false);
  const audioRef = useRef(null);
  const previewRef = useRef(null);
  const [previewing, setPreviewing] = useState(null);

  const load = useCallback(async () => {
    try {
      const p = await api.project(id);
      setProject(p);
      return p;
    } catch (e) { setError(e.message); }
  }, [id]);

  useEffect(() => {
    load().then((p) => { if (p?.settings) setSettings({ ...DEFAULT_SETTINGS, ...p.settings }); });
  }, [load]);

  // keep refreshing while the engine works on this project (analysis runs in the background)
  const analyzing = project?.tracks.some((t) => t.status === "pending" || t.status === "analyzing");
  useEffect(() => {
    if (!analyzing && !project?.job) return;
    const t = setInterval(load, 1000);
    return () => clearInterval(t);
  }, [analyzing, project?.job, load]);

  useEffect(() => { localStorage.setItem("nexdj.advanced", advanced ? "1" : "0"); }, [advanced]);

  const run = async (kind, start) => {
    setError(null);
    setBusy({ kind, progress: 0, message: "Starting…" });
    try {
      const { job } = await start();
      const result = await waitForJob(job, (j) => setBusy({ kind, progress: j.progress, message: j.message }));
      await load();
      return result;
    } catch (e) {
      setError(e.message);
      await load();
    } finally {
      setBusy(null);
    }
  };

  // Desktop: songs stay where they are on disk (no copying); add them by path.
  const addPaths = async (paths) => {
    if (!paths.length) return;
    setError(null);
    try { setProject(await api.addPaths(id, paths)); } catch (e) { setError(e.message); }
  };
  useEffect(() => {
    let unlisten = () => {};
    listenForDrops(addPaths, setDragOver).then((u) => { unlisten = u; });
    return () => unlisten();
  }, [id]);

  const addFiles = async (files) => {
    const list = [...files].filter((f) => /\.(mp3|wav|flac|m4a|aac|ogg|opus|aiff?|wma)$/i.test(f.name));
    if (!list.length) { setError("Those files aren't audio files NexDJ can read."); return; }
    setError(null);
    setBusy({ kind: "upload", progress: 0, message: `Importing ${list.length} song${list.length > 1 ? "s" : ""}…` });
    try { setProject(await api.upload(id, list)); } catch (e) { setError(e.message); }
    setBusy(null);
  };

  const [pathInput, setPathInput] = useState("");
  const addPath = async (e) => {
    e.preventDefault();
    const path = pathInput.trim().replace(/^"|"$/g, "");
    if (!path) return;
    try { setProject(await api.addPaths(id, [path])); setPathInput(""); } catch (err) { setError(err.message); }
  };

  const createMix = (order) => run("mix", () => api.mix(id, settings, order)).then(() => setSelected(null));
  const regenerate = (idx, overrides) => run("regenerate", () => api.regenerate(id, idx, overrides));
  const render = () => run("render", () => api.render(id));
  const doExport = async () => {
    let opts = exportOpts;
    if (isDesktop) {
      const folder = await pickFolder("Save the mix in…");
      if (!folder) return;
      opts = { ...opts, folder };
    }
    const r = await run("export", () => api.exportMix(id, opts));
    if (r) setExported(r);
  };

  const toggleLock = async (idx, locked) => {
    try { setProject(await api.lock(id, idx, locked)); } catch (e) { setError(e.message); }
  };

  const preview = (t) => {
    const el = previewRef.current;
    if (previewing === t.index) { el.pause(); setPreviewing(null); return; }
    audioRef.current?.pause();
    el.src = api.previewUrl(id, t.index, `${t.a_out_bar}-${t.b_in_bar}-${t.type}-${t.bars}-${t.nudge_ms}-${t.variant}`);
    el.play().catch((e) => setError(`Preview failed: ${e.message}`));
    setPreviewing(t.index);
  };

  const seek = (sec) => {
    const el = audioRef.current;
    if (el && project?.render) { el.currentTime = sec; el.play(); }
  };

  if (!project) return <main className="project">{error ? <div className="error">{error}</div> : <p className="muted">Loading…</p>}</main>;

  const ready = project.tracks.filter((t) => t.status === "ready");
  const tl = project.timeline;
  const byFp = Object.fromEntries(project.tracks.map((t) => [t.fingerprint, t]));
  const working = !!busy || !!project.job;
  const renderVersion = project.render?.rendered ?? 0;
  const set = (k) => (e) => setSettings((s) => ({ ...s, [k]: e.target.value }));

  return (
    <main className="project">
      <div className="project-head">
        <button className="link" onClick={onBack}>← All mixes</button>
        <h1
          contentEditable suppressContentEditableWarning
          onBlur={async (e) => { const n = e.target.textContent.trim(); if (n && n !== project.name) setProject(await api.renameProject(id, n)); }}
        >{project.name}</h1>
        {tl?.quality != null && <span className={`quality ${tl.quality >= 85 ? "g-ex" : tl.quality >= 70 ? "g-good" : "g-warn"}`}>Mix quality {Math.round(tl.quality)}/100</span>}
        <label className="mode-toggle">
          <input type="checkbox" checked={advanced} onChange={(e) => setAdvanced(e.target.checked)} /> Advanced
        </label>
      </div>

      {error && <div className="error" onClick={() => setError(null)}>{error}</div>}
      {busy && (
        <div className="progress">
          <div className="bar" style={{ width: `${Math.round((busy.progress || 0) * 100)}%` }} />
          <span>{busy.message || busy.kind}</span>
        </div>
      )}

      <div className="columns">
        {/* ------------------------------------------------ songs */}
        <section className="panel songs">
          <h2>1 · Songs <span className="muted">({ready.length}/{project.tracks.length} ready)</span></h2>
          {isDesktop ? (
            <div className={`dropzone desktop ${dragOver ? "over" : ""}`}>
              <b>Drop songs or folders here</b>
              <div className="dz-buttons">
                <button disabled={working} onClick={async () => addPaths(await pickSongs())}>Add songs…</button>
                <button disabled={working} onClick={async () => { const f = await pickFolder("Add every song in a folder"); if (f) addPaths([f]); }}>Add a folder…</button>
              </div>
            </div>
          ) : (
          <label
            className={`dropzone ${dragOver ? "over" : ""}`}
            onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
            onDragLeave={() => setDragOver(false)}
            onDrop={(e) => { e.preventDefault(); setDragOver(false); addFiles(e.dataTransfer.files); }}
          >
            <input type="file" multiple accept="audio/*,.mp3,.wav,.flac,.m4a,.ogg" hidden onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} />
            <b>Drop songs here</b> or click to choose files
          </label>
          )}
          {advanced && !isDesktop && (
            <form className="path-add" onSubmit={addPath}>
              <input placeholder="…or paste a folder / file path on this computer" value={pathInput} onChange={(e) => setPathInput(e.target.value)} />
              <button disabled={!pathInput.trim()}>Add</button>
            </form>
          )}
          <p className="rights">Only use music you have the rights to use. Mixing does not remove copyright.</p>
          <ul className="track-list">
            {project.tracks.map((t) => (
              <li key={t.id} className={`track ${t.status}`}>
                <div className="t-title" title={t.path}>{t.title}</div>
                <div className="t-meta">
                  {t.status === "ready" && t.analysis ? (
                    advanced
                      ? <>{t.analysis.bpm} BPM · {t.analysis.camelot || "?"} · energy {Math.round(t.analysis.energy * 100)} · {fmtTime(t.analysis.duration)}</>
                      : <>Ready · {fmtTime(t.analysis.duration)}</>
                  ) : t.status === "error" ? <span className="danger">{t.error}</span>
                    : t.status === "analyzing" ? <span className="pulse">Analysing…</span> : "Waiting…"}
                </div>
                {advanced && t.analysis?.warnings?.length > 0 && <div className="t-warn">{t.analysis.warnings.join(" ")}</div>}
                <button className="x" title="Remove" disabled={working} onClick={async () => setProject(await api.removeTrack(id, t.id))}>×</button>
              </li>
            ))}
          </ul>
          {project.tracks.some((t) => t.status === "error") && <button className="link" onClick={async () => setProject(await api.retryAnalysis(id))}>Retry failed songs</button>}
        </section>

        {/* ------------------------------------------------ settings */}
        <section className="panel settings">
          <h2>2 · Mix style</h2>
          <div className="chips">
            {options.styles.map((s) => (
              <button key={s.id} className={`chip ${settings.style === s.id ? "on" : ""}`} onClick={() => setSettings((x) => ({ ...x, style: s.id }))}>{s.label}</button>
            ))}
          </div>
          <div className="field"><span>Energy</span>
            <select value={settings.energy} onChange={set("energy")}>{options.energy.map((e) => <option key={e} value={e}>{ENERGY_LABELS[e] || e}</option>)}</select>
          </div>
          <div className="field"><span>Target length</span>
            <select value={settings.target_minutes ?? ""} onChange={(e) => setSettings((s) => ({ ...s, target_minutes: e.target.value ? Number(e.target.value) : null }))}>
              <option value="">Full songs</option>
              {[15, 30, 45, 60, 90].map((m) => <option key={m} value={m}>{m} minutes</option>)}
            </select>
          </div>
          <div className="field"><span>DJ effects in songs</span>
            <select value={settings.song_effects} onChange={set("song_effects")}>{(options.song_effects || ["off", "few", "1-3", "lots"]).map((v) => <option key={v} value={v}>{SONG_FX_LABELS[v] || v}</option>)}</select>
          </div>
          {advanced && <>
            <div className="field"><span>Transition length</span>
              <select value={settings.transition_length} onChange={set("transition_length")}>{options.lengths.map((l) => <option key={l} value={l}>{LENGTH_LABELS[l]}</option>)}</select>
            </div>
            <div className="field"><span>Vocals</span>
              <select value={settings.vocals} onChange={set("vocals")}>{options.vocals.map((v) => <option key={v} value={v}>{VOCAL_LABELS[v]}</option>)}</select>
            </div>
            <div className="field"><span>Effects</span>
              <select value={settings.effects} onChange={set("effects")}>{options.effects.map((v) => <option key={v} value={v}>{EFFECT_LABELS[v]}</option>)}</select>
            </div>
          </>}
          <button className="primary big full" disabled={ready.length < 2 || working || analyzing} onClick={() => createMix()}>
            {analyzing ? "Analysing songs…" : tl ? "Re-create mix" : "Create mix"}
          </button>
          {ready.length < 2 && <p className="muted small">Add at least two songs.</p>}
        </section>
      </div>

      {/* ------------------------------------------------ timeline + review */}
      {tl && (
        <section className="panel review">
          <div className="review-head">
            <h2>3 · Review <span className="muted">{tl.songs.length} songs · {fmtTime(tl.duration)}</span></h2>
            <div className="player">
              {project.render ? (
                <audio ref={audioRef} controls preload="metadata" src={api.mixUrl(id, renderVersion)}
                  onTimeUpdate={(e) => setPlayhead(e.target.currentTime)} onPlay={() => { previewRef.current?.pause(); setPreviewing(null); }} />
              ) : (
                <button className="primary" disabled={working} onClick={render}>▶ Render full mix to listen</button>
              )}
            </div>
          </div>
          <Timeline id={id} timeline={tl} tracks={byFp} playhead={project.render ? playhead : null}
            selected={selected} onSelect={setSelected} onSeek={seek} />

          <div className="transitions">
            {tl.transitions.map((t) => (
              <div key={t.index} className={`tcard ${selected === t.index ? "sel" : ""}`} onClick={() => setSelected(t.index)}>
                <div className="tc-top">
                  <b>Transition {t.index + 1}</b>
                  <span className={`grade ${GRADE_CLASS[t.grade] || ""}`}>{t.grade}{t.score != null && ` · ${Math.round(t.score)}`}</span>
                  {t.locked && <span className="lock-badge">Locked</span>}
                </div>
                <div className="tc-songs">{t.from_title} → {t.to_title}</div>
                <div className="tc-type">{t.label}{t.bars ? ` · ${t.bars} bars` : ""} · at {fmtTime(t.start)}</div>
                <div className="tc-why">{t.reason}</div>
                {t.issues?.length > 0 && <ul className="issues">{t.issues.map((x, i) => <li key={i}>{x}</li>)}</ul>}
                {advanced && t.metrics && (
                  <div className="metrics">
                    {t.metrics.beat_offset_ms != null && <span>beat offset {t.metrics.beat_offset_ms} ms</span>}
                    {t.metrics.bass_overlap != null && <span>bass overlap {Math.round(t.metrics.bass_overlap * 100)}%</span>}
                    {t.metrics.vocal_overlap != null && <span>vocal overlap {Math.round(t.metrics.vocal_overlap * 100)}%</span>}
                    {t.stretch > 0.001 && <span>stretch {(t.stretch * 100).toFixed(1)}%</span>}
                    {t.nudge_ms ? <span>nudged {t.nudge_ms} ms</span> : null}
                  </div>
                )}
                <div className="tc-actions" onClick={(e) => e.stopPropagation()}>
                  <button onClick={() => preview(t)}>{previewing === t.index ? "■ Stop" : "▶ Preview"}</button>
                  <button disabled={working || t.locked} onClick={() => regenerate(t.index)}>↻ Regenerate</button>
                  {advanced && (
                    <select disabled={working || t.locked} value="" onChange={(e) => {
                      const [type, bars] = e.target.value.split(":");
                      regenerate(t.index, { type, bars: bars ? Number(bars) : null });
                    }}>
                      <option value="">Change to…</option>
                      {Object.entries(options.transition_types).map(([k, label]) => (
                        k === "echo_out" ? <option key={k} value={`${k}:`}>{label}</option> :
                          [8, 16, 32].map((b) => <option key={k + b} value={`${k}:${b}`}>{label} · {b} bars</option>)
                      ))}
                    </select>
                  )}
                  <button className={t.locked ? "on" : ""} onClick={() => toggleLock(t.index, !t.locked)}>{t.locked ? "🔒 Locked" : "🔓 Lock"}</button>
                </div>
              </div>
            ))}
          </div>

          {tl.effects?.length > 0 && (
            <details className="fx-list" open={advanced}>
              <summary>DJ effects in the songs ({tl.effects.length})</summary>
              <ul>
                {tl.effects.map((e, i) => (
                  <li key={i}>
                    <button className="linkish" disabled={!project.render} title={project.render ? "Play from just before this effect" : "Render the mix to listen"}
                      onClick={() => seek(Math.max(0, e.start - 4), true)}>▶ {fmtTime(e.at)}</button>
                    <b>{e.label}</b> <span className="muted">in {e.song}</span>
                    <div className="tc-why">{e.reason}</div>
                  </li>
                ))}
              </ul>
            </details>
          )}
          {advanced && (
            <OrderEditor tl={tl} byFp={byFp} disabled={working} onApply={(ids) => createMix(ids)} />
          )}
          {advanced && tl.log?.length > 0 && (
            <details className="log"><summary>What the AI fixed</summary><ul>{tl.log.map((l, i) => <li key={i}>{l}</li>)}</ul></details>
          )}
        </section>
      )}

      {/* ------------------------------------------------ export */}
      {tl && (
        <section className="panel export">
          <h2>4 · Export</h2>
          {!project.render ? <p className="muted">Render the mix first.</p> : (
            <div className="export-row">
              <select value={exportOpts.format} onChange={(e) => setExportOpts((o) => ({ ...o, format: e.target.value }))}>
                <option value="mp3">MP3</option><option value="wav">WAV (24-bit, lossless)</option>
              </select>
              {exportOpts.format === "mp3" && (
                <select value={exportOpts.bitrate} onChange={(e) => setExportOpts((o) => ({ ...o, bitrate: e.target.value }))}>
                  {["320k", "256k", "192k", "128k"].map((b) => <option key={b}>{b}</option>)}
                </select>
              )}
              <input placeholder={project.name} value={exportOpts.filename || ""} onChange={(e) => setExportOpts((o) => ({ ...o, filename: e.target.value }))} />
              <button className="primary" disabled={working} onClick={doExport}>{isDesktop ? "Export to folder…" : "Export"}</button>
              {exported?.download && <a className="download" href={api.fileUrl(exported.download)} download>⬇ Download {exported.file}</a>}
              {isDesktop && exported?.path && (
                <span className="saved">Saved {exported.file} <button className="link" onClick={() => revealFile(exported.path)}>Show in folder</button></span>
              )}
            </div>
          )}
        </section>
      )}
      <audio ref={previewRef} onEnded={() => setPreviewing(null)} hidden />
    </main>
  );
}

function OrderEditor({ tl, byFp, disabled, onApply }) {
  const [order, setOrder] = useState(() => tl.songs.map((s) => s.fingerprint));
  useEffect(() => { setOrder(tl.songs.map((s) => s.fingerprint)); }, [tl]);
  const move = (i, d) => setOrder((o) => { const n = [...o]; [n[i], n[i + d]] = [n[i + d], n[i]]; return n; });
  const changed = order.join() !== tl.songs.map((s) => s.fingerprint).join();
  const notInMix = Object.values(byFp).filter((t) => t.status === "ready" && !order.includes(t.fingerprint));
  return (
    <div className="order-editor">
      <h3>Song order</h3>
      <ol>
        {order.map((fp, i) => (
          <li key={fp}>
            <span>{byFp[fp]?.title || fp}</span>
            <button disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
            <button disabled={i === order.length - 1} onClick={() => move(i, 1)}>↓</button>
            <button disabled={order.length <= 2} onClick={() => setOrder((o) => o.filter((x) => x !== fp))}>Remove from mix</button>
          </li>
        ))}
      </ol>
      {notInMix.length > 0 && (
        <div className="not-in-mix">Not in mix: {notInMix.map((t) => (
          <button key={t.id} className="link" onClick={() => setOrder((o) => [...o, t.fingerprint])}>+ {t.title}</button>
        ))}</div>
      )}
      <button className="primary" disabled={!changed || disabled}
        onClick={() => onApply(order.map((fp) => byFp[fp].id))}>Re-mix in this order</button>
      <span className="muted small"> Locked transitions are kept where the same two songs stay together.</span>
    </div>
  );
}
