import React from "react";

export function Legend({ labels }) {
  const items = labels || [
    ["#22c55e", "on time"],
    ["#eab308", "1–3 min"],
    ["#f97316", "3–6 min"],
    ["#ef4444", "6+ min"],
  ];
  return (
    <div className="legend">
      {items.map(([c, l]) => (
        <span key={l} className="legend-item">
          <span className="swatch" style={{ background: c }} /> {l}
        </span>
      ))}
    </div>
  );
}
