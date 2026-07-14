import React, { useEffect, useRef, useState, useCallback } from "react";
import LineDiagram from "./LineDiagram.jsx";
import { Legend } from "./ui.jsx";
import { buildTrajectories } from "./cascade.js";
import {
  fetchNetwork,
  fetchLiveCascades,
  fetchStatus,
  postSimulate,
} from "./api.js";

const DEFAULT_PLAYBACK_S = 16;

export default function CascadeView() {
  const [network, setNetwork] = useState(null);
  const [cascade, setCascade] = useState(null);
  const [sim, setSim] = useState(null);

  const [stationIndex, setStationIndex] = useState(10);
  const [delayMinutes, setDelayMinutes] = useState(5);

  const [clock, setClock] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);

  const [live, setLive] = useState([]);
  const [status, setStatus] = useState(null);
  const [error, setError] = useState(null);

  const rafRef = useRef(null);
  const lastTsRef = useRef(null);

  useEffect(() => {
    fetchNetwork()
      .then((n) => {
        setNetwork(n);
        setStationIndex(Math.min(10, n.stations.length - 1));
      })
      .catch((e) => setError(String(e)));
  }, []);

  useEffect(() => {
    let active = true;
    const tick = () => {
      fetchLiveCascades().then((l) => active && setLive(l)).catch(() => {});
      fetchStatus().then((s) => active && setStatus(s)).catch(() => {});
    };
    tick();
    const id = setInterval(tick, 30000);
    return () => {
      active = false;
      clearInterval(id);
    };
  }, []);

  const loadCascade = useCallback((c) => {
    const traj = buildTrajectories(c);
    setCascade(c);
    setSim(traj);
    setClock(traj.tMin);
    setPlaying(true);
  }, []);

  const runSimulate = useCallback(async () => {
    setError(null);
    try {
      const c = await postSimulate({ stationIndex, delayMinutes });
      loadCascade(c);
    } catch (e) {
      setError(String(e));
    }
  }, [stationIndex, delayMinutes, loadCascade]);

  useEffect(() => {
    if (!playing || !sim) return;
    const dur = sim.tMax - sim.tMin || 1;
    const simPerReal = (dur / DEFAULT_PLAYBACK_S) * speed;
    const step = (ts) => {
      if (lastTsRef.current == null) lastTsRef.current = ts;
      const dt = (ts - lastTsRef.current) / 1000;
      lastTsRef.current = ts;
      setClock((c) => {
        const next = c + dt * simPerReal;
        if (next >= sim.tMax) {
          setPlaying(false);
          return sim.tMax;
        }
        return next;
      });
      rafRef.current = requestAnimationFrame(step);
    };
    rafRef.current = requestAnimationFrame(step);
    return () => {
      cancelAnimationFrame(rafRef.current);
      lastTsRef.current = null;
    };
  }, [playing, sim, speed]);

  const restart = () => {
    if (!sim) return;
    setClock(sim.tMin);
    setPlaying(true);
  };

  const progress = sim ? (clock - sim.tMin) / (sim.tMax - sim.tMin || 1) : 0;
  const clockMin = sim ? (clock - sim.tMin) / 60 : 0;

  const liveReal = live.filter((l) => ["live", "live-alert"].includes(l.cascade.source));
  const liveDemo = live.filter((l) => l.cascade.source === "demo-live");

  return (
    <>
      <div className="view-head">
        <p className="subtitle">
          A hypothetical or live delay on the Yonge–University subway, propagated
          through following trains via the calibrated bunching/recovery model.
        </p>
        <LiveBadge status={status} liveReal={liveReal.length} />
      </div>

      {error && <div className="error">⚠ {error}</div>}

      <section className="panel controls">
        <div className="control">
          <label>Delay at station</label>
          <select value={stationIndex} onChange={(e) => setStationIndex(Number(e.target.value))}>
            {network?.stations.map((s) => (
              <option key={s.id} value={s.index}>
                {s.index}. {s.name}
              </option>
            ))}
          </select>
        </div>
        <div className="control">
          <label>Delay: <b>{delayMinutes} min</b></label>
          <input type="range" min={1} max={20} step={1} value={delayMinutes}
                 onChange={(e) => setDelayMinutes(Number(e.target.value))} />
        </div>
        <button className="btn primary" onClick={runSimulate} disabled={!network}>
          ▶ Simulate a delay
        </button>
      </section>

      <section className="panel diagram-panel">
        <div className="diagram-header">
          <Legend />
          {cascade && <div className="clock">t = {clockMin.toFixed(1)} min since incident</div>}
        </div>

        <LineDiagram network={network} sim={sim} clock={clock}
                     incidentIndex={cascade ? cascade.initial_station_index : -1} />

        {sim && (
          <div className="transport">
            <button className="btn" onClick={() => setPlaying((p) => !p)}>
              {playing ? "⏸ Pause" : "▶ Play"}
            </button>
            <button className="btn" onClick={restart}>⟲ Restart</button>
            <input className="scrubber" type="range" min={sim.tMin} max={sim.tMax} step={1}
                   value={clock} onChange={(e) => { setPlaying(false); setClock(Number(e.target.value)); }} />
            <label className="speed">
              speed {speed}×
              <input type="range" min={0.25} max={4} step={0.25} value={speed}
                     onChange={(e) => setSpeed(Number(e.target.value))} />
            </label>
          </div>
        )}

        {sim && (
          <div className="progressbar">
            <div className="progressfill" style={{ width: `${progress * 100}%` }} />
          </div>
        )}
      </section>

      {cascade && <Stats cascade={cascade} />}

      <section className="panel live-panel">
        <h2>Live subway feed</h2>
        {liveReal.length > 0 ? (
          <>
            <p className="live-note real">🔴 {liveReal.length} real Line 1 disruption(s) detected right now.</p>
            <CascadeList items={liveReal} onSelect={loadCascade} />
          </>
        ) : (
          <p className="live-note">
            No real Line 1 disruptions in the feed right now. TTC's public GTFS-RT
            has no per-train subway data; disruptions only surface via the service
            alerts feed (parsed here). Showing a labeled demo below.
          </p>
        )}
        {liveDemo.length > 0 && (
          <>
            <p className="live-note demo">🟠 Demo (synthesized) cascade:</p>
            <CascadeList items={liveDemo} onSelect={loadCascade} />
          </>
        )}
      </section>
    </>
  );
}

function LiveBadge({ status, liveReal }) {
  const ok = status?.feed_ok;
  return (
    <div className={`live-badge ${ok ? "ok" : "off"}`}>
      <span className="dot" />
      {ok ? (liveReal > 0 ? "LIVE · delays" : "LIVE · clear") : "feed offline"}
      {status && <span className="badge-sub">{status.total_trip_updates} trips polled</span>}
    </div>
  );
}

function Stats({ cascade }) {
  return (
    <section className="panel stats">
      <div className="stat">
        <div className="stat-value">{cascade.initial_delay_minutes.toFixed(0)} min</div>
        <div className="stat-label">initial delay @ {cascade.initial_station_name}</div>
      </div>
      <div className="stat">
        <div className="stat-value">{cascade.num_trains_affected}</div>
        <div className="stat-label">trains affected</div>
      </div>
      <div className="stat">
        <div className="stat-value">{cascade.max_downstream_delay_minutes.toFixed(1)} min</div>
        <div className="stat-label">peak downstream delay</div>
      </div>
      <div className="stat">
        <div className="stat-value">{cascade.source}</div>
        <div className="stat-label">source</div>
      </div>
    </section>
  );
}

function CascadeList({ items, onSelect }) {
  return (
    <ul className="cascade-list">
      {items.map((l, i) => (
        <li key={l.trip_id + i}>
          <button className="cascade-item" onClick={() => onSelect(l.cascade)}>
            <b>{l.detected_delay_minutes.toFixed(1)} min</b> delay at{" "}
            {l.cascade.initial_station_name} — {l.cascade.num_trains_affected} trains,
            peak {l.cascade.max_downstream_delay_minutes.toFixed(1)} min downstream
            <span className="cascade-load">load ▸</span>
          </button>
        </li>
      ))}
    </ul>
  );
}
