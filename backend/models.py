"""Pydantic models shared across the API and (loosely) the simulation layer.

The simulation engine in ``simulator.py`` is intentionally kept free of any
Pydantic / FastAPI imports so it can be tested as pure Python. These models are
used at the API boundary and for serializing simulator output to the frontend.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class Station(BaseModel):
    """A single station node on a line."""

    id: str
    name: str
    index: int = Field(..., description="Order of the station along the line, 0-based")
    lat: Optional[float] = None
    lon: Optional[float] = None


class Segment(BaseModel):
    """A directed edge between two consecutive stations."""

    from_index: int
    to_index: int
    from_name: str
    to_name: str
    scheduled_travel_time: float = Field(..., description="Seconds between the two stations")
    scheduled_headway: float = Field(..., description="Seconds between successive trains (rush hour)")


class NetworkResponse(BaseModel):
    """Serialized line graph for frontend rendering."""

    line: str
    direction: str
    stations: List[Station]
    segments: List[Segment]


class SimulateRequest(BaseModel):
    """A manually triggered hypothetical delay."""

    station_index: int = Field(..., ge=0, description="Where the initial delay occurs")
    delay_minutes: float = Field(..., gt=0, description="Size of the initial delay in minutes")
    train_id: int = Field(0, ge=0, description="Which train (0 = the lead affected train)")
    num_following_trains: int = Field(4, ge=0, le=20)


class DelaySample(BaseModel):
    """One (train, station) delay reading in the cascade time-series."""

    train_id: int
    station_index: int
    station_name: str
    scheduled_time: float = Field(..., description="Scheduled arrival, seconds from sim start")
    actual_time: float = Field(..., description="Actual arrival, seconds from sim start")
    delay: float = Field(..., description="Delay in seconds (actual - scheduled)")


class CascadeResult(BaseModel):
    """Full result of a cascade simulation."""

    line: str
    source: str = Field("manual", description="'manual' or 'live'")
    initial_delay_minutes: float
    initial_station_index: int
    initial_station_name: str
    samples: List[DelaySample]
    num_trains_affected: int
    max_downstream_delay_minutes: float
    created_at: Optional[str] = None
    description: Optional[str] = None


class LiveCascade(BaseModel):
    """A cascade derived from a live GTFS-RT delay, with metadata."""

    cascade: CascadeResult
    trip_id: str
    detected_delay_minutes: float
    timestamp: str


class StreetcarVehicleModel(BaseModel):
    """One live streetcar with its projected position and bunching state."""

    vehicle_id: str
    trip_id: str
    direction: int
    lat: float
    lon: float
    bearing: float
    pos: float
    gap_ahead_min: Optional[float] = None
    severity: str


class StreetcarLiveResponse(BaseModel):
    """Live snapshot of every vehicle on a streetcar route."""

    route: str
    route_name: str
    timestamp: str
    vehicle_count: int
    bunched_count: int
    feed_ok: bool
    error: Optional[str] = None
    vehicles: List[StreetcarVehicleModel] = Field(default_factory=list)


class SubwayAlert(BaseModel):
    """A parsed live TTC subway service alert."""

    header: str
    description: str
    line: Optional[str] = None
    effect: Optional[str] = None
    timestamp: str
