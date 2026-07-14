# Transit Delay Cascade Simulator — TTC Line 1

**Watch how a single delayed train ripples into downstream bunching across an entire subway line.**

When one train is held up, the delay doesn't stay with that train. It compresses the gap to the train behind, forcing *that* train to slow to keep safe spacing, which compresses the gap to the train behind *it* — a cascade. Meanwhile schedule padding lets each train claw back a little time at every station. The interplay of these two forces (**bunching** vs **recovery**) is what actually determines how far a delay spreads. This project models that dynamic for TTC Line 1 (Yonge–University) and animates it.

![Cascade animation](docs/cascade-animation.png)

---

## Why this is interesting

Delay propagation and bus/train *bunching* are a well-studied phenomenon in transit-systems research (headway instability, the "bus bunching" problem). Agencies model it internally, but **there is no public tool that visualizes it for the TTC.** Real-time apps tell you *"the next train is 4 minutes away."* None of them show you *"this delay at Bloor is about to bunch the next two trains and won't fully clear until St George."*

This project is about modeling the **system dynamics of a line**, not just reporting a single vehicle's delay.

---

## How the model works

Three layers, each independently verifiable (run the commands in [Setup](#setup)):

### 1. Network graph (`gtfs_loader.py` + `network_model.py`)
Parses the **static TTC GTFS feed** (`stops.txt`, `routes.txt`, `trips.txt`, `stop_times.txt`) into a directed `networkx` graph of Line 1:

- **Stations** in travel order — 38 nodes, from Finch → downtown → Vaughan (Line 1 is a U today, not the old 16-stop Yonge line).
- **Scheduled travel time** on each segment, derived from consecutive `stop_times` arrivals (~1–5 min/segment, ~76 min end-to-end — matches reality).
- **Scheduled headway** at each station during the AM rush window.

### 2. Cascade engine (`simulator.py`) — pure Python, zero web/pandas deps
`simulate_cascade(network, initial_delay_event)` runs a **min-plus (max-plus) schedule model**, the standard way transit researchers model headway-based propagation. For train `j` arriving at station `i`:

```
own      = max(0, delay[j][i-1] - recovery_per_segment)   # recovery / schedule padding
tentative = scheduled[j][i] + own
forced    = actual[j-1][i] + min_headway                  # bunching: can't crowd the train ahead
actual[j][i] = max(tentative, forced)
```

- **Recovery**: each train can shave `recovery_per_segment` off an existing delay per segment (schedule slack). Small delays are fully absorbed → no cascade.
- **Bunching**: a following train must stay at least `min_headway` behind the one ahead. The threshold for a cascade falls out of the math: a follower is only held up once the lead train's delay exceeds `nominal_headway − min_headway`.

The result is a time-series of `(train, station, delay)` — exactly what the frontend animates.

### 3. Calibration against real history (`calibrate.py`)
This is what makes it *modeling* rather than *made-up math*. Parameters are anchored to the **2025 [TTC Subway Delay Data](https://open.toronto.ca/dataset/ttc-subway-delay-data/)** (7,397 Line 1 incidents):

| Parameter | Value | Grounded in |
|---|---|---|
| `nominal_headway` | 240 s (4 min) | Median real *effective headway* = `Min Gap − Min Delay` |
| `min_headway` | 120 s (2 min) | 10th-percentile effective headway (tightest observed spacing) |
| `recovery_per_segment` | 15 s | 12% of mean 123 s inter-station runtime (≈ standard schedule padding) |

**Validation:** with these parameters the model bunches ~2.3 following trains for the average incident, versus a mean of ~2.2 incidents per real clustered delay sequence — the same order of magnitude. (The model tends to run slightly higher, which is expected: TTC only logs a follow-on incident when it independently crosses the reporting threshold, so the historical data *under-*counts short-lived bunching. This is documented honestly in `calibrate.py`.)

---

## Three modes

### 1. Manual subway simulation (`POST /api/simulate`)
The reliable demo path. Pick a station and a delay; watch the cascade play out on the Line 1 schematic.

### 2. Live streetcar bunching — **real GPS data** (`GET /api/streetcar/live`)
![Live 504 King streetcars](docs/streetcar-live.png)

This is the part that runs on genuinely live data. TTC's public feed *does* publish full **vehicle positions for streetcars** (504 King, etc.). `streetcar.py` polls that feed, projects every car's GPS onto the route's stop sequence, and detects **bunching** by measuring the real gap between consecutive cars per direction — a gap well below the median spacing = bunched. Every triangle on the map is an actual streetcar's current position; the ones flagged red are riding each other's bumpers *right now*. Streetcar bunching is the textbook example of the exact headway instability the subway model simulates, so this is the "watch it happen for real" counterpart to the simulation.

### 3. Live subway alerts (`GET /api/live-cascades`, `GET /api/subway-alerts`)
`realtime.py` polls both the GTFS-RT **trip-updates** feed and the **service-alerts** feed every 60 s. Trip updates don't include the subway, but subway *disruptions* surface as text alerts — we parse Line 1 delay/no-service alerts, locate them to a station by name-matching, estimate a delay magnitude from the alert's `effect`, and feed that into the cascade simulator (tagged `source="live-alert"`).

> **Honest limitation:** TTC's public GTFS-RT trip-updates feed is **surface-only** — subway trains don't appear and no per-train delay numbers exist. So real-time subway cascades are only as good as the sparse alerts feed, and are usually empty when the subway is running fine. When nothing real is available, a clearly-labeled **`demo-live`** cascade (sampled from the real historical delay distribution) keeps the panel populated for demos — never mislabeled as a real detection. **The streetcar mode is where you see continuous, unambiguously real live data.**

---

## Architecture

```
┌──────────────┐   static GTFS zip        ┌────────────────────┐
│ Toronto Open │ ───────────────────────▶ │ gtfs_loader.py     │
│ Data (GTFS)  │                          │  → network_model   │ (networkx graph)
└──────────────┘                          └─────────┬──────────┘
┌──────────────┐   2025 delay CSV                   │
│ Open Data    │ ─────────────▶ calibrate.py ──tunes─┤
│ (delay hist) │                                    ▼
└──────────────┘                          ┌────────────────────┐
┌──────────────┐   GTFS-RT protobuf       │ simulator.py       │
│ TTC bustime  │ ──▶ realtime.py ────────▶ │  (pure cascade)    │
│ (live feed)  │     (60s background)     └─────────┬──────────┘
└──────────────┘                                    │
                                          ┌──────────▼──────────┐   REST/JSON   ┌──────────────┐
                                          │ main.py (FastAPI)   │ ────────────▶ │ React + Vite │
                                          │ /network /simulate  │               │ SVG line viz │
                                          │ /live-cascades      │               │ + animation  │
                                          └─────────────────────┘               └──────────────┘
```

- **`simulator.py` is deliberately independent** of FastAPI, Pydantic, networkx and pandas so it can be tested standalone (`python -m backend.test_simulator`).

---

## Setup

Requires Python 3.11+ and Node 18+.

### Backend
```bash
cd "Transit cascade sim"
python -m venv .venv
.venv\Scripts\activate            # Windows  (source .venv/bin/activate on macOS/Linux)
pip install -r backend/requirements.txt

# 1. Download datasets (GTFS + delay history) — ~35 MB
python -m backend.download_data

# 2. Verify each stage independently:
python -m backend.gtfs_loader       # prints the 38-station Line 1 schedule
python -m backend.network_model     # prints the networkx graph
python -m backend.test_simulator    # 5-min delay cascade sanity test
python -m backend.calibrate         # calibration report vs real history
python -m backend.realtime          # one live poll against the TTC feed

# 3. Run the API:
uvicorn backend.main:app --reload --port 8000
```

### Frontend
```bash
cd frontend
npm install
npm run dev        # http://localhost:5173  (proxies /api → :8000)
```

---

## API

| Method | Endpoint | Description |
|---|---|---|
| `GET`  | `/api/network` | Line 1 station graph (nodes, segments, travel times) |
| `POST` | `/api/simulate` | `{station_index, delay_minutes, num_following_trains}` → predicted cascade |
| `GET`  | `/api/live-cascades` | Cascades from the live poller (real / `live-alert` / `demo-live`) |
| `GET`  | `/api/subway-alerts` | Parsed live Line 1 service alerts |
| `GET`  | `/api/streetcar/network` | 504 King stop graph |
| `GET`  | `/api/streetcar/live` | **Live 504 King vehicle positions + bunching flags** |
| `GET`  | `/api/status` | Poller health + feed transparency |
| `GET`  | `/api/health` | Liveness |

---

## Deployment

- **Backend** → Render (`render.yaml` included) or Railway (`Procfile` included). Build step runs `download_data`; start runs `uvicorn`.
- **Frontend** → Vercel (`frontend/vercel.json`). Set `VITE_API_BASE` to the deployed backend URL at build time.

---

## Model limitations (read this — honesty = credibility)

This is a schematic dynamical model, not a signalling simulator. Known simplifications:

1. **Single direction, single line.** Models one direction of Line 1. No interlining, no Line 1/2 interchange effects, no short-turns.
2. **No single-tracking / maintenance.** Reduced-capacity operations (weekend single-tracking) are not modeled.
3. **Constant dispatch headway.** Uses one calibrated `nominal_headway`; real headways vary by time of day and location.
4. **Recovery is linear & uniform.** Real schedule padding is lumpy (concentrated at terminals/timepoints); we spread it evenly per segment.
5. **`min_headway` is inferred**, not published — anchored to the tightest observed operational gaps, not TTC's true signal-block capacity.
6. **No passenger-load feedback.** In reality a delayed train picks up more riders → longer dwells → *worse* bunching (a positive feedback loop). We don't model dwell growth, so the model is, if anything, conservative.
7. **Live subway data is unavailable** in TTC's public feed (see [Three modes](#three-modes)); only the sparse alerts feed exposes subway disruptions.
8. **Streetcar positions are projected** onto a 1-D stop sequence by nearest-stop; bunching is inferred from spacing, not from official headway targets. It's a faithful *measurement* of real spacing, not TTC's internal service metric.

---

## Project layout

```
backend/
  main.py           FastAPI app + background poller
  gtfs_loader.py    static GTFS → ordered stations, travel times, headways
  network_model.py  networkx line graph
  simulator.py      pure-Python cascade engine (min-plus bunching/recovery)
  realtime.py       GTFS-RT trip-updates + service-alerts polling → live cascades
  streetcar.py      live streetcar vehicle tracking + real bunching detection
  calibrate.py      tunes params against 2025 TTC delay history
  models.py         Pydantic API models
  test_simulator.py standalone physical sanity test
  download_data.py  fetches all datasets
frontend/
  src/App.jsx         tab switcher (subway / streetcar)
  src/CascadeView.jsx subway simulation UI + animation loop + live panel
  src/StreetcarView.jsx live streetcar map (real GPS, tweened, bunching)
  src/LineDiagram.jsx  SVG schematic + animated trains
  src/cascade.js       trajectory interpolation + severity colors
docs/               screenshots
```
