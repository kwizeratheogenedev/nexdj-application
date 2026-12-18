import { useEffect, useState } from "react";
import { api } from "./api.js";

export default function Dashboard({ onOpen }) {
  const [projects, setProjects] = useState(null);
  const [name, setName] = useState("");
  const [error, setError] = useState(null);

  const load = () => api.projects().then(setProjects).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  const create = async (e) => {
    e.preventDefault();
    try {
      const p = await api.createProject(name || `Mix ${new Date().toLocaleDateString()}`);
      onOpen(p.id);
    } catch (err) { setError(err.message); }
  };

  const remove = async (p) => {
    if (!confirm(`Delete "${p.name}"? Songs you uploaded into it and its renders are removed. This cannot be undone.`)) return;
    await api.deleteProject(p.id);
    load();
  };

  return (
    <main className="dashboard">
      <section className="hero">
        <h1>Turn a folder of songs into a DJ mix.</h1>
        <p>Add songs, pick a style, and NexDJ analyses, orders, beatmatches and blends them — then listens back and fixes weak transitions.</p>
        <form className="new-mix" onSubmit={create}>
          <input placeholder="Name your mix (optional)" value={name} onChange={(e) => setName(e.target.value)} />
          <button className="primary big">+ New mix</button>
        </form>
      </section>
      {error && <div className="error">{error}</div>}
      <section>
        <h2>Recent mixes</h2>
        {projects === null ? <p className="muted">Loading…</p> : projects.length === 0 ? (
          <p className="muted">No mixes yet.</p>
        ) : (
          <div className="project-grid">
            {projects.map((p) => (
              <div key={p.id} className="project-card" onClick={() => onOpen(p.id)}>
                <div className="pc-name">{p.name}</div>
                <div className="pc-meta">
                  {p.tracks} songs
                  {p.quality != null && <> · quality {Math.round(p.quality)}</>}
                  {p.rendered && <> · rendered</>}
                </div>
                <div className="pc-date">{p.updated ? new Date(p.updated * 1000).toLocaleString() : ""}</div>
                <button className="link danger" onClick={(e) => { e.stopPropagation(); remove(p); }}>Delete</button>
              </div>
            ))}
          </div>
        )}
      </section>
    </main>
  );
}
