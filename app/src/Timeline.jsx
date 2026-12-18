import { useEffect, useRef, useState } from "react";
import { api, fmtTime } from "./api.js";

const LANE_H = 56;
const TOP = 22;
const COLORS = ["#7c5cff", "#21c7a8"];
const GRADE_FILL = {
  Excellent: "rgba(46, 204, 113, 0.22)", Good: "rgba(52, 152, 219, 0.22)",
  "Needs improvement": "rgba(241, 196, 15, 0.28)", Poor: "rgba(231, 76, 60, 0.3)",
};

// Waveform peaks per track id, fetched once.
const peakCache = new Map();

export default function Timeline({ id, timeline, tracks, playhead, selected, onSelect, onSeek }) {
  const canvasRef = useRef(null);
  const wrapRef = useRef(null);
  const [width, setWidth] = useState(900);
  const [, bump] = useState(0);

  useEffect(() => {
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(320, Math.floor(e.contentRect.width))));
    ro.observe(wrapRef.current);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    for (const s of timeline.songs) {
      const t = tracks[s.fingerprint];
      if (!t || peakCache.has(t.fingerprint)) continue;
      peakCache.set(t.fingerprint, null);
      fetch(`${api.fileUrl(`/api/projects/${id}/tracks/${t.id}/peaks`)}`)
        .then((r) => r.json()).then((d) => { peakCache.set(t.fingerprint, d); bump((x) => x + 1); })
        .catch(() => peakCache.delete(t.fingerprint));
    }
  }, [timeline, tracks, id]);

  const height = TOP + LANE_H * 2 + 14;
  const scale = width / Math.max(timeline.duration, 1);

  useEffect(() => {
    const c = canvasRef.current;
    const dpr = window.devicePixelRatio || 1;
    c.width = width * dpr;
    c.height = height * dpr;
    const g = c.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, width, height);

    // minute ruler
    g.fillStyle = "#8a8fa3";
    g.font = "11px system-ui";
    const step = timeline.duration > 1800 ? 300 : timeline.duration > 600 ? 120 : 60;
    for (let s = 0; s <= timeline.duration; s += step) {
      const x = s * scale;
      g.fillRect(x, 14, 1, 5);
      g.fillText(fmtTime(s), x + 3, 12);
    }

    // transitions (behind songs)
    for (const t of timeline.transitions) {
      const x0 = t.start * scale, x1 = Math.max(t.end * scale, x0 + 3);
      g.fillStyle = GRADE_FILL[t.grade] || "rgba(255,255,255,0.1)";
      g.fillRect(x0, TOP - 2, x1 - x0, LANE_H * 2 + 4);
      if (selected === t.index) {
        g.strokeStyle = "#fff";
        g.lineWidth = 2;
        g.strokeRect(x0 + 1, TOP - 1, x1 - x0 - 2, LANE_H * 2 + 2);
      }
    }

    // songs with waveforms
    timeline.songs.forEach((s, i) => {
      const lane = i % 2;
      const y = TOP + lane * LANE_H;
      const x0 = s.start * scale, x1 = s.end * scale;
      g.fillStyle = COLORS[lane] + "33";
      g.fillRect(x0, y + 2, x1 - x0, LANE_H - 4);
      const pk = peakCache.get(s.fingerprint);
      if (pk?.peaks?.length) {
        g.fillStyle = COLORS[lane] + "cc";
        const n = pk.peaks.length;
        const mid = y + LANE_H / 2;
        for (let x = Math.floor(x0); x < x1; x++) {
          const srcT = s.src_start + ((x - x0) / Math.max(x1 - x0, 1)) * (s.src_end - s.src_start);
          const v = pk.peaks[Math.min(n - 1, Math.floor((srcT / pk.duration) * n))] || 0;
          const h = v * (LANE_H / 2 - 6);
          g.fillRect(x, mid - h, 1, h * 2);
        }
      }
      g.fillStyle = "#fff";
      g.font = "600 12px system-ui";
      g.save();
      g.beginPath();
      g.rect(x0, y, x1 - x0, LANE_H);
      g.clip();
      g.fillText(`${i + 1}. ${s.title}`, x0 + 6, y + 16);
      g.restore();
    });

    // in-song DJ effects: a small marker where each one lands
    g.font = "10px system-ui";
    for (const e of timeline.effects || []) {
      const x = e.at * scale, x0 = e.start * scale;
      g.fillStyle = "rgba(255, 200, 87, 0.35)";
      g.fillRect(x0, TOP + LANE_H * 2 + 2, Math.max(x - x0, 2), 4);
      g.fillStyle = "#ffc857";
      g.beginPath();
      g.moveTo(x, TOP + LANE_H * 2 + 1);
      g.lineTo(x + 4, TOP + LANE_H * 2 + 5);
      g.lineTo(x, TOP + LANE_H * 2 + 9);
      g.lineTo(x - 4, TOP + LANE_H * 2 + 5);
      g.fill();
    }

    if (playhead != null) {
      g.fillStyle = "#ff4d6d";
      g.fillRect(playhead * scale, 0, 2, height);
    }
  }, [timeline, width, height, scale, playhead, selected]);

  const click = (e) => {
    const rect = canvasRef.current.getBoundingClientRect();
    const sec = (e.clientX - rect.left) / scale;
    const hit = timeline.transitions.find((t) => sec >= t.start - 2 && sec <= Math.max(t.end, t.start + 4) + 2);
    if (hit) onSelect(hit.index);
    onSeek(sec);
  };

  return (
    <div className="timeline" ref={wrapRef}>
      <canvas ref={canvasRef} style={{ width, height }} onClick={click} />
    </div>
  );
}
