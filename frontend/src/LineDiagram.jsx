import React, { useMemo } from "react";
import { trainAt, delayColor, delayLabel } from "./cascade.js";

const GAP = 44;
const PAD_X = 60;
const LINE_Y = 90;
const DOT_R = 7;

export default function LineDiagram({ network, sim, clock, incidentIndex }) {
  const n = network ? network.stations.length : 0;
  const width = PAD_X * 2 + Math.max(0, n - 1) * GAP;
  const height = 260;

  const stationX = (i) => PAD_X + i * GAP;

  // Live train states at the current clock.
  const trainStates = useMemo(() => {
    if (!sim) return [];
    return sim.trains.map((tr) => ({ trainId: tr.trainId, ...trainAt(tr, clock) }));
  }, [sim, clock]);

  // Per-station "current delay" = delay of the most-delayed train sitting on it.
  const stationDelay = useMemo(() => {
    const arr = new Array(n).fill(null);
    for (const ts of trainStates) {
      const idx = Math.round(ts.pos);
      if (Math.abs(ts.pos - idx) < 0.5 && ts.delay > (arr[idx] ?? -1)) {
        arr[idx] = ts.delay;
      }
    }
    return arr;
  }, [trainStates, n]);

  if (!network) return <div className="diagram-loading">Loading network…</div>;

  return (
    <div className="diagram-scroll">
      <svg width={width} height={height} className="diagram-svg">
        {/* main line */}
        <line
          x1={stationX(0)}
          y1={LINE_Y}
          x2={stationX(n - 1)}
          y2={LINE_Y}
          stroke="#3a4a63"
          strokeWidth={6}
          strokeLinecap="round"
        />

        {/* stations */}
        {network.stations.map((st, i) => {
          const sd = stationDelay[i];
          const fill = sd != null && sd >= 30 ? delayColor(sd) : "#e5edf7";
          const isIncident = i === incidentIndex;
          return (
            <g key={st.id} transform={`translate(${stationX(i)}, ${LINE_Y})`}>
              {isIncident && (
                <circle r={DOT_R + 7} fill="none" stroke="#ef4444" strokeWidth={2} className="incident-ring" />
              )}
              <circle
                r={DOT_R}
                fill={fill}
                stroke="#1b2536"
                strokeWidth={2.5}
              />
              <text
                className="station-label"
                x={0}
                y={26}
                transform="rotate(55)"
                textAnchor="start"
              >
                {st.name}
              </text>
            </g>
          );
        })}

        {/* trains */}
        {trainStates.map((ts) => {
          if (ts.done && ts.delay < 30) return null;
          const x = stationX(ts.pos);
          const color = delayColor(ts.delay);
          const delayed = ts.delay >= 30;
          return (
            <g key={ts.trainId} transform={`translate(${x}, ${LINE_Y})`}>
              {delayed && <circle r={13} fill={color} opacity={0.25} className="train-glow" />}
              <rect x={-9} y={-9} width={18} height={18} rx={4} fill={color} stroke="#0b1220" strokeWidth={2} />
              <text className="train-id" y={4} textAnchor="middle">
                {ts.trainId}
              </text>
              {delayed && (
                <text className="train-delay" y={-18} textAnchor="middle" fill={color}>
                  {delayLabel(ts.delay)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
