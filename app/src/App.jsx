import { useEffect, useState } from "react";
import { api } from "./api.js";
import { engineStatus, isDesktop, restartEngine } from "./desktop.js";
import Dashboard from "./Dashboard.jsx";
import ProjectView from "./ProjectView.jsx";

export default function App() {
  const [engine, setEngine] = useState(null); // null = checking, false = offline
  const [options, setOptions] = useState(null);
  const [offlineFor, setOfflineFor] = useState(0);
  const [projectId, setProjectId] = useState(() => new URLSearchParams(location.search).get("p"));

  useEffect(() => {
    let stop = false;
    const check = async () => {
      try {
        await api.health();
        const o = await api.options();
        if (!stop) { setEngine(true); setOptions(o); setOfflineFor(0); }
      } catch {
        if (!stop) { setEngine(false); setOfflineFor((n) => n + 1); setTimeout(check, 1500); }
      }
    };
    check();
    return () => { stop = true; };
  }, []);

  const open = (id) => {
    setProjectId(id);
    const url = new URL(location.href);
    if (id) url.searchParams.set("p", id); else url.searchParams.delete("p");
    history.replaceState(null, "", url);
  };

  return (
    <div className="app">
      <header className="topbar">
        <button className="brand" onClick={() => open(null)} title="All mixes">
          <span className="logo">◉</span> NexDJ <b>Music</b>
        </button>
        <span className={`engine ${engine ? "on" : engine === false && (!isDesktop || offlineFor > 20) ? "off" : ""}`}>
          {engine ? "Engine ready"
            : isDesktop ? (offlineFor > 20 ? "The audio engine is not responding" : "Starting the audio engine…")
            : engine === false ? "Engine offline — start engine/server.py" : "Connecting…"}
        </span>
      </header>
      {isDesktop && !engine && offlineFor > 20 && <EngineTrouble />}
      {engine && options && (projectId
        ? <ProjectView id={projectId} options={options} onBack={() => open(null)} />
        : <Dashboard onOpen={open} />)}
    </div>
  );
}

function EngineTrouble() {
  const [info, setInfo] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { engineStatus().then(setInfo).catch(() => {}); }, []);
  return (
    <main className="dashboard">
      <div className="error">
        NexDJ's audio engine didn't start. {info && !info.running && "It stopped unexpectedly. "}
        Try restarting it. If that keeps failing, send us the log file: <code>{info?.log}</code>
      </div>
      <button className="primary" disabled={busy} onClick={async () => { setBusy(true); try { await restartEngine(); } finally { setTimeout(() => setBusy(false), 5000); } }}>
        {busy ? "Restarting…" : "Restart engine"}
      </button>
    </main>
  );
}
