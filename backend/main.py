"""FastAPI application for the Transit Delay Cascade Simulator.

Endpoints:
  GET  /api/network        -> Line 1 station graph for frontend rendering
  POST /api/simulate       -> run a hypothetical cascade (manual demo mode)
  GET  /api/live-cascades  -> cascades derived from the live GTFS-RT poller
  GET  /api/status         -> poller health / transparency info
  GET  /api/health         -> liveness

A background thread runs the Stage 6 poller continuously while the server is up.
The simulation engine itself (simulator.py) stays web-agnostic; this module is
the only place the pure model meets Pydantic/FastAPI.
"""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from .models import (
    CascadeResult,
    DelaySample,
    LiveCascade,
    NetworkResponse,
    Segment,
    SimulateRequest,
    Station,
    StreetcarLiveResponse,
    StreetcarVehicleModel,
    SubwayAlert,
)
from .network_model import LineNetwork, build_line1_network
from .realtime import CachedCascade, RealtimePoller
from .simulator import CascadeOutput, InitialDelayEvent, SimParams, simulate_cascade
from .streetcar import StreetcarSnapshot, StreetcarTracker

# ---------------------------------------------------------------------------
# Shared state (built once on startup)
# ---------------------------------------------------------------------------

class AppState:
    network: LineNetwork
    params: SimParams
    poller: RealtimePoller
    poller_thread: threading.Thread
    streetcar: StreetcarTracker
    streetcar_thread: threading.Thread


state = AppState()

STREETCAR_ROUTE = "504"


# ---------------------------------------------------------------------------
# Serialization helpers (dataclass -> pydantic)
# ---------------------------------------------------------------------------

def network_to_response(net: LineNetwork) -> NetworkResponse:
    stations = [
        Station(
            id=net.station_ids[i],
            name=net.station_names[i],
            index=i,
            lat=net.station_coords[i][0] if i < len(net.station_coords) else None,
            lon=net.station_coords[i][1] if i < len(net.station_coords) else None,
        )
        for i in range(net.num_stations)
    ]
    segments = [
        Segment(
            from_index=i,
            to_index=i + 1,
            from_name=net.station_names[i],
            to_name=net.station_names[i + 1],
            scheduled_travel_time=net.travel_times[i],
            scheduled_headway=net.headways[i],
        )
        for i in range(net.num_stations - 1)
    ]
    return NetworkResponse(
        line=net.line_name,
        direction=net.direction_name,
        stations=stations,
        segments=segments,
    )


def cascade_to_result(
    out: CascadeOutput,
    line: str,
    source: str = "manual",
    created_at: str | None = None,
    description: str | None = None,
) -> CascadeResult:
    samples = [
        DelaySample(
            train_id=p.train_id,
            station_index=p.station_index,
            station_name=p.station_name,
            scheduled_time=p.scheduled_time,
            actual_time=p.actual_time,
            delay=p.delay,
        )
        for p in out.points
    ]
    return CascadeResult(
        line=line,
        source=source,
        initial_delay_minutes=out.initial_delay_seconds / 60.0,
        initial_station_index=out.initial_station_index,
        initial_station_name=out.initial_station_name,
        samples=samples,
        num_trains_affected=out.num_trains_affected,
        max_downstream_delay_minutes=out.max_downstream_delay_seconds / 60.0,
        created_at=created_at or datetime.now(timezone.utc).isoformat(),
        description=description,
    )


def streetcar_to_response(snap: StreetcarSnapshot) -> StreetcarLiveResponse:
    return StreetcarLiveResponse(
        route=snap.route,
        route_name=snap.route_name,
        timestamp=snap.timestamp,
        vehicle_count=snap.vehicle_count,
        bunched_count=snap.bunched_count,
        feed_ok=snap.feed_ok,
        error=snap.error,
        vehicles=[
            StreetcarVehicleModel(
                vehicle_id=v.vehicle_id,
                trip_id=v.trip_id,
                direction=v.direction,
                lat=v.lat,
                lon=v.lon,
                bearing=v.bearing,
                pos=v.pos,
                gap_ahead_min=v.gap_ahead_min,
                severity=v.severity,
            )
            for v in snap.vehicles
        ],
    )


def cached_to_live(cached: CachedCascade, line: str) -> LiveCascade:
    return LiveCascade(
        cascade=cascade_to_result(
            cached.cascade,
            line=line,
            source=cached.source,
            created_at=cached.timestamp,
            description=cached.cascade.points[0].station_name if cached.cascade.points else None,
        ),
        trip_id=cached.trip_id,
        detected_delay_minutes=cached.detected_delay_seconds / 60.0,
        timestamp=cached.timestamp,
    )


# ---------------------------------------------------------------------------
# Lifespan: build network + start poller
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    state.network = build_line1_network(direction_id=0)
    state.params = SimParams()
    state.poller = RealtimePoller(network=state.network, params=state.params)
    state.poller_thread = threading.Thread(
        target=state.poller.run_forever, daemon=True, name="gtfsrt-poller"
    )
    state.poller_thread.start()

    state.streetcar = StreetcarTracker(route=STREETCAR_ROUTE)
    state.streetcar_thread = threading.Thread(
        target=state.streetcar.run_forever, daemon=True, name="streetcar-tracker"
    )
    state.streetcar_thread.start()

    yield
    state.poller.stop()
    state.streetcar.stop()


app = FastAPI(
    title="Transit Delay Cascade Simulator",
    description="Models how a delay on one TTC Line 1 train cascades downstream.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/network", response_model=NetworkResponse)
def get_network() -> NetworkResponse:
    return network_to_response(state.network)


@app.post("/api/simulate", response_model=CascadeResult)
def simulate(req: SimulateRequest) -> CascadeResult:
    net = state.network
    if req.station_index >= net.num_stations:
        raise HTTPException(
            status_code=400,
            detail=f"station_index must be 0..{net.num_stations - 1}",
        )
    event = InitialDelayEvent(
        station_index=req.station_index,
        delay_seconds=req.delay_minutes * 60.0,
        train_id=req.train_id,
        description=f"Manual {req.delay_minutes:.0f}-min delay",
        num_following_trains=req.num_following_trains,
    )
    out = simulate_cascade(net, event, state.params)
    return cascade_to_result(
        out,
        line=net.line_name,
        source="manual",
        description=(
            f"{req.delay_minutes:.0f}-min delay at "
            f"{net.station_names[req.station_index]}"
        ),
    )


@app.get("/api/live-cascades", response_model=List[LiveCascade])
def live_cascades() -> List[LiveCascade]:
    return [cached_to_live(c, state.network.line_name) for c in state.poller.get_cache()]


@app.get("/api/streetcar/network", response_model=NetworkResponse)
def streetcar_network() -> NetworkResponse:
    return network_to_response(state.streetcar.network)


@app.get("/api/streetcar/live", response_model=StreetcarLiveResponse)
def streetcar_live() -> StreetcarLiveResponse:
    return streetcar_to_response(state.streetcar.get_snapshot())


@app.get("/api/subway-alerts", response_model=List[SubwayAlert])
def subway_alerts() -> List[SubwayAlert]:
    return [
        SubwayAlert(
            header=a.header,
            description=a.description,
            line=a.line,
            effect=a.effect,
            timestamp=a.timestamp,
        )
        for a in state.poller.get_subway_alerts()
    ]


@app.get("/api/status")
def status() -> dict:
    st = state.poller.get_status()
    return {
        "last_poll": st.last_poll,
        "feed_ok": st.feed_ok,
        "total_trip_updates": st.total_trip_updates,
        "network_delays_detected": st.network_delays_detected,
        "line1_delays_detected": st.line1_delays_detected,
        "error": st.error,
        "note": (
            "TTC's public GTFS-RT feed is surface-only; subway trips do not "
            "appear, so live Line 1 detections are typically 0. Demo-live "
            "cascades are synthesized and labeled source='demo-live'."
        ),
    }
