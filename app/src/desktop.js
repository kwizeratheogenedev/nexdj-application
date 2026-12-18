// Desktop (Tauri) integrations. Every function is safe to call in the browser build,
// where it reports "not available" and the UI falls back to web behaviour.
export const isDesktop = typeof window !== "undefined" && !!window.__TAURI_INTERNALS__;

const AUDIO_EXTS = ["mp3", "wav", "flac", "m4a", "aac", "ogg", "opus", "aiff", "aif", "wma"];

export async function pickSongs() {
  const { open } = await import("@tauri-apps/plugin-dialog");
  const res = await open({ multiple: true, title: "Add songs", filters: [{ name: "Audio", extensions: AUDIO_EXTS }] });
  return res ? (Array.isArray(res) ? res : [res]) : [];
}

export async function pickFolder(title = "Choose a folder") {
  const { open } = await import("@tauri-apps/plugin-dialog");
  const res = await open({ directory: true, multiple: false, title });
  return typeof res === "string" ? res : null;
}

export async function revealFile(path) {
  const { revealItemInDir } = await import("@tauri-apps/plugin-opener");
  await revealItemInDir(path);
}

/** Native file drop: calls onPaths(paths) with absolute paths; onHover(bool) for highlighting. */
export async function listenForDrops(onPaths, onHover) {
  if (!isDesktop) return () => {};
  const { getCurrentWebview } = await import("@tauri-apps/api/webview");
  return getCurrentWebview().onDragDropEvent((e) => {
    const p = e.payload;
    if (p.type === "over" || p.type === "enter") onHover?.(true);
    else if (p.type === "leave") onHover?.(false);
    else if (p.type === "drop") { onHover?.(false); if (p.paths?.length) onPaths(p.paths); }
  });
}

export async function engineStatus() {
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke("engine_status");
}

export async function restartEngine() {
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke("restart_engine");
}
