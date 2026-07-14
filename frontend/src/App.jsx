import React, { useState } from "react";
import CascadeView from "./CascadeView.jsx";
import StreetcarView from "./StreetcarView.jsx";

const TABS = [
  { id: "cascade", label: "Subway cascade · Line 1", sub: "model + simulation" },
  { id: "streetcar", label: "Live streetcar · 504 King", sub: "real GPS · live bunching" },
];

export default function App() {
  const [mode, setMode] = useState("cascade");

  return (
    <div className="app">
      <header className="header">
        <div>
          <h1>Transit Delay Cascade Simulator</h1>
          <p className="subtitle">
            How one delay ripples into downstream bunching across a TTC line —
            modeled for the subway, observed live on the streetcars.
          </p>
        </div>
      </header>

      <nav className="tabs">
        {TABS.map((t) => (
          <button
            key={t.id}
            className={`tab ${mode === t.id ? "active" : ""}`}
            onClick={() => setMode(t.id)}
          >
            <span className="tab-label">{t.label}</span>
            <span className="tab-sub">{t.sub}</span>
          </button>
        ))}
      </nav>

      {mode === "cascade" ? <CascadeView /> : <StreetcarView />}

      <footer className="footer">
        Subway model: networkx line graph + min-plus bunching/recovery cascade,
        calibrated against 2025 TTC subway delay history. Streetcar mode: live
        GTFS-RT vehicle positions, bunching measured from real spacing. Contains
        information licensed under the Open Government Licence – Toronto.
      </footer>
    </div>
  );
}
