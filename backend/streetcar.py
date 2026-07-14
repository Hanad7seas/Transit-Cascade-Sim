"""Live streetcar mode — REAL vehicle positions + bunching detection.

Unlike the subway (which isn't in TTC's public realtime feed), the streetcar
routes (504 King, 501 Queen, 506 Carlton, ...) publish full GTFS-RT VEHICLE
POSITIONS: live GPS lat/lon for every car. Streetcar *bunching* — two cars
riding each other's bumper while a big gap opens behind — is the textbook
example of the headway-instability phenomenon this whole project is about, so
this is where we can show it happening for real, right now.

What this module does each poll:
  1. Fetch the vehicle-positions feed and keep only vehicles on the target route.
  2. Project each vehicle's GPS onto the route's ordered stop sequence to get a
     position "along the line" (a fractional station index) and an equivalent
     time-position in minutes.
  3. Per direction, sort vehicles by position and measure the gap (minutes) to
     the vehicle ahead. Flag bunching adaptively: a gap well below the median
     spacing means that car has caught up to the one in front = bunched.

No simulation here — this is measured reality. The cascade *simulator* explains
WHY it happens; this shows THAT it's happening.
"""

from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

import requests
from google.transit import gtfs_realtime_pb2 as gtfs_rt

from .network_model import LineNetwork, build_line1_network
from .gtfs_loader import get_line_schedule
from .network_model import build_network

VEHICLES_URL = os.environ.get("TTC_GTFSRT_VEHICLES_URL", "https://bustime.ttc.ca/gtfsrt/vehicles")
POLL_INTERVAL_S = int(os.environ.get("TTC_VEHICLE_POLL_INTERVAL", "30"))
DEFAULT_ROUTE = os.environ.get("TTC_STREETCAR_ROUTE", "504")


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def haversine_m(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def project_to_line(lat: float, lon: float, coords: List) -> float:
    """Return a fractional station index for a GPS point.

    Finds the nearest station, then nudges toward whichever neighbour is
    closer, so a car between stops 5 and 6 reads ~5.4 rather than snapping to 5.
    """
    best_i, best_d = 0, float("inf")
    for i, (clat, clon) in enumerate(coords):
        if clat is None or clon is None:
            continue
        d = haversine_m(lat, lon, clat, clon)
        if d < best_d:
            best_d, best_i = d, i

    # fractional offset toward the nearer neighbour
    def dist_to(j):
        if 0 <= j < len(coords) and coords[j][0] is not None:
            return haversine_m(lat, lon, coords[j][0], coords[j][1])
        return float("inf")

    dprev, dnext = dist_to(best_i - 1), dist_to(best_i + 1)
    if dnext < dprev and dnext != float("inf"):
        seg = haversine_m(coords[best_i][0], coords[best_i][1],
                          coords[best_i + 1][0], coords[best_i + 1][1]) or 1
        return best_i + max(0.0, min(1.0, (best_d ** 2 - dnext ** 2 + seg ** 2) / (2 * seg ** 2)))
    if dprev != float("inf"):
        seg = haversine_m(coords[best_i][0], coords[best_i][1],
                          coords[best_i - 1][0], coords[best_i - 1][1]) or 1
        return best_i - max(0.0, min(1.0, (best_d ** 2 - dprev ** 2 + seg ** 2) / (2 * seg ** 2)))
    return float(best_i)


# ---------------------------------------------------------------------------
# Data holders
# ---------------------------------------------------------------------------

@dataclass
class LiveVehicle:
    vehicle_id: str
    trip_id: str
    direction: int
    lat: float
    lon: float
    bearing: float
    pos: float           # fractional station index along the schematic
    time_pos: float      # minutes from line start (for spacing math)
    gap_ahead_min: Optional[float] = None
    severity: str = "ok"  # ok | close | bunched


@dataclass
class StreetcarSnapshot:
    route: str
    route_name: str
    timestamp: str
    vehicle_count: int
    bunched_count: int
    vehicles: List[LiveVehicle] = field(default_factory=list)
    feed_ok: bool = True
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Tracker
# ---------------------------------------------------------------------------

class StreetcarTracker:
    def __init__(self, route: str = DEFAULT_ROUTE, feed_url: str = VEHICLES_URL) -> None:
        self.route = route
        self.feed_url = feed_url
        self.network = self._build_network(route)
        # cumulative minutes from line start at each station.
        self.cum_time = [0.0]
        for tt in self.network.travel_times:
            self.cum_time.append(self.cum_time[-1] + tt / 60.0)

        self._snapshot = StreetcarSnapshot(
            route=route, route_name=self.network.line_name,
            timestamp=datetime.now(timezone.utc).isoformat(), vehicle_count=0, bunched_count=0,
        )
        self._lock = threading.Lock()
        self._stop = threading.Event()

    @staticmethod
    def _build_network(route: str) -> LineNetwork:
        sched = get_line_schedule(route, direction_id=0)
        return build_network(sched)

    def _time_at(self, pos: float) -> float:
        i = int(math.floor(pos))
        i = max(0, min(i, len(self.cum_time) - 2))
        frac = pos - i
        return self.cum_time[i] + frac * (self.cum_time[i + 1] - self.cum_time[i])

    def poll_once(self) -> None:
        snap = StreetcarSnapshot(
            route=self.route, route_name=self.network.line_name,
            timestamp=datetime.now(timezone.utc).isoformat(), vehicle_count=0, bunched_count=0,
        )
        try:
            resp = requests.get(self.feed_url, timeout=30)
            resp.raise_for_status()
            feed = gtfs_rt.FeedMessage()
            feed.ParseFromString(resp.content)

            coords = self.network.station_coords
            vehicles: List[LiveVehicle] = []
            for e in feed.entity:
                if not e.HasField("vehicle"):
                    continue
                v = e.vehicle
                if v.trip.route_id != self.route:
                    continue
                if not v.HasField("position"):
                    continue
                pos = project_to_line(v.position.latitude, v.position.longitude, coords)
                vehicles.append(LiveVehicle(
                    vehicle_id=v.vehicle.id or v.vehicle.label or "?",
                    trip_id=v.trip.trip_id,
                    direction=v.trip.direction_id,
                    lat=v.position.latitude,
                    lon=v.position.longitude,
                    bearing=v.position.bearing,
                    pos=pos,
                    time_pos=self._time_at(pos),
                ))

            self._detect_bunching(vehicles)
            snap.vehicles = vehicles
            snap.vehicle_count = len(vehicles)
            snap.bunched_count = sum(1 for v in vehicles if v.severity == "bunched")
        except Exception as exc:
            snap.feed_ok = False
            snap.error = f"{type(exc).__name__}: {exc}"

        with self._lock:
            self._snapshot = snap

    def _detect_bunching(self, vehicles: List[LiveVehicle]) -> None:
        """Adaptive: gaps well below the median spacing = bunched."""
        for direction in (0, 1):
            grp = sorted([v for v in vehicles if v.direction == direction], key=lambda v: v.time_pos)
            gaps = [b.time_pos - a.time_pos for a, b in zip(grp, grp[1:])]
            gaps = [g for g in gaps if g > 0]
            if not gaps:
                continue
            gaps_sorted = sorted(gaps)
            median = gaps_sorted[len(gaps_sorted) // 2]
            for a, b in zip(grp, grp[1:]):
                gap = b.time_pos - a.time_pos
                b.gap_ahead_min = round(gap, 1)
                if median > 0:
                    if gap < 0.35 * median:
                        b.severity = "bunched"
                    elif gap < 0.65 * median:
                        b.severity = "close"

    def get_snapshot(self) -> StreetcarSnapshot:
        with self._lock:
            return self._snapshot

    def run_forever(self, interval_s: int = POLL_INTERVAL_S) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(interval_s)

    def stop(self) -> None:
        self._stop.set()


def _probe() -> None:
    t = StreetcarTracker()
    print(f"Route {t.route} ({t.network.line_name}), {t.network.num_stations} stops")
    t.poll_once()
    snap = t.get_snapshot()
    print(f"feed_ok={snap.feed_ok} vehicles={snap.vehicle_count} bunched={snap.bunched_count}")
    if snap.error:
        print("error:", snap.error)
    for v in sorted(snap.vehicles, key=lambda x: (x.direction, x.time_pos))[:20]:
        near = t.network.station_names[min(int(round(v.pos)), t.network.num_stations - 1)]
        print(f"  car {v.vehicle_id:>5} dir{v.direction} @ pos {v.pos:5.1f} ({near:<28}) "
              f"gap_ahead={v.gap_ahead_min} {v.severity}")


if __name__ == "__main__":
    _probe()
