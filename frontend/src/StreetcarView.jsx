import React, { useEffect, useRef, useState } from "react";
import { Legend } from "./ui.jsx";
import { fetchStreetcarNetwork, fetchStreetcarLive } from "./api.js";

const GAP = 34;
const PAD_X = 40;
const LINE_Y = 120;
const POLL_MS = 15000;

const SEV_COLOR = { ok: "#22c55e", close: "#eab308", bunched: "#ef4444" };

export default function StreetcarView() {
  const [network, setNetwork] = useState(null);
  const [snap, setSnap] = useState(null);
  const [error, setError] = useState(null);

  // Smoothly-eased display positions keyed by vehicle id.
  const displayRef = useRef(new Map()); // id -> {pos}
  const targetRef = useRef(new Map()); // id -> vehicle
  const [, force] = useState(0);
  const rafRef = useRef(null);

  useEffect(() => {
    fetchStreetcarNetwork().then(setNetwork).catch((e) => setError(String(e)));
  }, []);

  useEffect(() => {
    let active = true;
    const tick = () => {
      fetchStreetcarLive()
        .then((s) => {
          if (!active) return;
          setSnap(s);
          const t = new Map();
          for (const v of s.vehicles) t.set(v.vehicle_id, v);
          targetRef.current = t;
          // seed any new vehicles at their reported position
          for (const v of s.vehicles) {
            if (!displayRef.current.has(v.vehicle_id)) {
              displayRef.current.set(v.vehicle_id, { pos: v.pos });
            }
          }
          // drop vehicles no longer present
          for (const id of [...displayRef.current.keys()]) {
            if (!t.has(id)) displayRef.current.delete(id);
          }
        })
        .catch(() => {});
    };
    tick();
    const id = setInterval(tick, POLL_MS);
    return () => {
      active = false;
      clearInterval(id);
    };
  }, []);

  // Ease displayed positions toward the latest targets.
  useEffect(() => {
    const step = () => {
      const disp = displayRef.current;
      const tgt = targetRef.current;
      for (const [id, v] of tgt) {
        const cur = disp.get(id) || { pos: v.pos };
        cur.pos += (v.pos - cur.pos) * 0.08; // exponential smoothing
        disp.set(id, cur);
      }
      force((x) => (x + 1) % 1000000);
      rafRef.current = requestAnimationFrame(step);
    };
    rafRef.current = requestAnimationFrame(step);
    return () => cancelAnimationFrame(rafRef.current);
  }, []);

  if (error) return <div className="error">⚠ {error}</div>;
  if (!network) return <div className="diagram-loading">Loading 504 King…</div>;

  const n = network.stations.length;
  const width = PAD_X * 2 + (n - 1) * GAP;
  const height = 240;
  const stationX = (i) => PAD_X + i * GAP;
  const stale = snap && !snap.feed_ok;

  const disp = displayRef.current;
  const tgt = targetRef.current;

  return (
    <>
      <div className="view-head">
        <p className="subtitle">
          <b>Real live vehicles.</b> Every dot is an actual 504 King streetcar right
          now (GPS from TTC's feed). Cars riding close together are <b>bunched</b> —
          the same headway instability the subway model simulates, happening for real.
        </p>
        <div className={`live-badge ${snap?.feed_ok ? "ok" : "off"}`}>
          <span className="dot" />
          {snap ? `${snap.vehicle_count} cars · ${snap.bunched_count} bunched` : "connecting…"}
        </div>
      </div>

      <section className="panel diagram-panel">
        <div className="diagram-header">
          <Legend labels={[["#22c55e", "normal spacing"], ["#eab308", "closing up"], ["#ef4444", "bunched"]]} />
          <div className="clock">
            ▲ westbound · ▼ eastbound {stale ? "· feed stale" : ""}
          </div>
        </div>

        <div className="diagram-scroll">
          <svg width={width} height={height} className="diagram-svg">
            <line x1={stationX(0)} y1={LINE_Y} x2={stationX(n - 1)} y2={LINE_Y}
                  stroke="#c8342b" strokeWidth={6} strokeLinecap="round" opacity={0.55} />

            {network.stations.map((st, i) => (
              <g key={st.id} transform={`translate(${stationX(i)}, ${LINE_Y})`}>
                <circle r={3.5} fill="#20304d" stroke="#54627d" strokeWidth={1.5} />
                {(i === 0 || i === n - 1 || i % 5 === 0) && (
                  <text className="station-label sc" x={0} y={30} transform="rotate(55)" textAnchor="start">
                    {shorten(st.name)}
                  </text>
                )}
              </g>
            ))}

            {[...tgt.values()].map((v) => {
              const d = disp.get(v.vehicle_id) || { pos: v.pos };
              const x = stationX(Math.max(0, Math.min(n - 1, d.pos)));
              const up = v.direction === 0;
              const y = LINE_Y + (up ? -16 : 16);
              const color = SEV_COLOR[v.severity] || "#22c55e";
              const bunched = v.severity === "bunched";
              const tri = up ? "0,-7 7,6 -7,6" : "0,7 7,-6 -7,-6";
              return (
                <g key={v.vehicle_id} transform={`translate(${x}, ${y})`}>
                  {bunched && <circle r={12} fill={color} opacity={0.25} className="train-glow" />}
                  <polygon points={tri} fill={color} stroke="#0b1220" strokeWidth={1.5}>
                    <title>{`Car ${v.vehicle_id} · ${up ? "WB" : "EB"} · gap ahead ${v.gap_ahead_min ?? "—"} min · ${v.severity}`}</title>
                  </polygon>
                </g>
              );
            })}
          </svg>
        </div>

        {snap && (
          <div className="sc-stats">
            <span><b>{snap.vehicle_count}</b> cars live</span>
            <span className="sc-bunched"><b>{snap.bunched_count}</b> bunched</span>
            <span className="muted">route {snap.route} · {snap.route_name} · updates every {POLL_MS / 1000}s</span>
          </div>
        )}
      </section>

      <section className="panel">
        <p className="live-note">
          Bunching here is measured, not simulated: for each direction we sort cars
          by position and flag any gap well below the median spacing. This is the
          real-world counterpart to the subway cascade model — watch two dots merge
          and a big gap open up behind them.
        </p>
      </section>
    </>
  );
}

function shorten(name) {
  return name
    .replace(/ (Ave|St|Rd|Blvd) (West|East)?/gi, "")
    .replace(/ at .*/i, "")
    .replace(" Station", "")
    .slice(0, 20);
}
