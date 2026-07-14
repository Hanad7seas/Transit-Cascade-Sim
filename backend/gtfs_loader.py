"""Parse the TTC static GTFS feed into the pieces the simulator needs.

We only care about TTC subway Line 1 (Yonge-University), ``route_id == "1"``.

From the raw GTFS tables we derive three things:
  1. The ordered list of stations for a given direction of the line.
  2. Scheduled travel time between each consecutive pair of stations.
  3. Scheduled headway (time between trains) at each station for a time-of-day
     window (defaults to the AM rush hour).

This module is plain data-wrangling with pandas; it has no web dependencies.
Run it directly (`python -m backend.gtfs_loader`) to print a sanity check.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

import pandas as pd

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DATA_DIR = os.path.join(os.path.dirname(__file__), "data", "gtfs")
LINE1_ROUTE_ID = "1"

# AM rush window used for the "typical headway" calculation, in seconds since
# midnight. 07:30 - 09:00 is comfortably inside TTC peak service.
RUSH_START_S = 7 * 3600 + 30 * 60
RUSH_END_S = 9 * 3600


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def gtfs_time_to_seconds(value: str) -> Optional[int]:
    """Convert a GTFS ``HH:MM:SS`` string to seconds since midnight.

    GTFS allows hours >= 24 for trips that run past midnight, so we cannot use
    a normal time parser here.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    parts = value.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        h, m, s = (int(p) for p in parts)
    except ValueError:
        return None
    return h * 3600 + m * 60 + s


@dataclass
class LineSchedule:
    """Everything downstream code needs about one direction of a line."""

    route_id: str
    direction_id: int
    line_name: str
    direction_name: str
    station_ids: List[str] = field(default_factory=list)
    station_names: List[str] = field(default_factory=list)
    station_coords: List[Tuple[Optional[float], Optional[float]]] = field(default_factory=list)
    # travel_times[i] = seconds from station i to station i+1
    travel_times: List[float] = field(default_factory=list)
    # headways[i] = typical seconds between trains at station i (rush hour)
    headways: List[float] = field(default_factory=list)

    @property
    def num_stations(self) -> int:
        return len(self.station_ids)


# ---------------------------------------------------------------------------
# Raw table loading (cached)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _load_tables(data_dir: str) -> Dict[str, pd.DataFrame]:
    """Load and lightly clean the GTFS tables we use."""
    def read(name: str, **kwargs) -> pd.DataFrame:
        return pd.read_csv(os.path.join(data_dir, name), dtype=str, **kwargs)

    routes = read("routes.txt")
    trips = read("trips.txt")
    stops = read("stops.txt")
    stop_times = read("stop_times.txt")

    # Numeric coercions where helpful.
    stops["stop_lat"] = pd.to_numeric(stops["stop_lat"], errors="coerce")
    stops["stop_lon"] = pd.to_numeric(stops["stop_lon"], errors="coerce")
    stop_times["stop_sequence"] = pd.to_numeric(stop_times["stop_sequence"], errors="coerce")
    stop_times["arr_s"] = stop_times["arrival_time"].map(gtfs_time_to_seconds)
    stop_times["dep_s"] = stop_times["departure_time"].map(gtfs_time_to_seconds)

    return {
        "routes": routes,
        "trips": trips,
        "stops": stops,
        "stop_times": stop_times,
    }


def _station_key(stops: pd.DataFrame) -> Dict[str, str]:
    """Map every stop_id to a canonical *station* id.

    Subway platforms share a ``parent_station``; collapsing to the parent gives
    us one node per physical station instead of one per platform/direction.
    """
    key: Dict[str, str] = {}
    parent = stops.set_index("stop_id")["parent_station"].to_dict()
    for sid in stops["stop_id"]:
        p = parent.get(sid)
        key[sid] = p if isinstance(p, str) and p.strip() else sid
    return key


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_line_schedule(
    route_id: str = LINE1_ROUTE_ID,
    direction_id: int = 0,
    data_dir: str = DATA_DIR,
    rush_start_s: int = RUSH_START_S,
    rush_end_s: int = RUSH_END_S,
) -> LineSchedule:
    """Build a :class:`LineSchedule` for one direction of one route.

    Station order is taken from the *longest* trip in that direction (the trip
    that visits the most stops = a full end-to-end run), which avoids short-turn
    trips that only cover part of the line.
    """
    tables = _load_tables(data_dir)
    routes, trips, stops, stop_times = (
        tables["routes"],
        tables["trips"],
        tables["stops"],
        tables["stop_times"],
    )

    line_name = routes.loc[routes["route_id"] == route_id, "route_long_name"]
    line_name = line_name.iloc[0] if len(line_name) else f"Route {route_id}"

    line_trips = trips[(trips["route_id"] == route_id) & (trips["direction_id"] == str(direction_id))]
    if line_trips.empty:
        raise ValueError(f"No trips for route {route_id} direction {direction_id}")

    direction_name = _clean_headsign(line_trips["trip_headsign"].iloc[0])

    trip_ids = set(line_trips["trip_id"])
    st = stop_times[stop_times["trip_id"].isin(trip_ids)].copy()

    # --- 1. Ordered station list from the longest representative trip --------
    counts = st.groupby("trip_id")["stop_sequence"].count()
    representative_trip = counts.idxmax()
    rep = st[st["trip_id"] == representative_trip].sort_values("stop_sequence")

    skey = _station_key(stops)
    stop_name = stops.set_index("stop_id")["stop_name"].to_dict()
    stop_lat = stops.set_index("stop_id")["stop_lat"].to_dict()
    stop_lon = stops.set_index("stop_id")["stop_lon"].to_dict()

    station_ids: List[str] = []
    station_names: List[str] = []
    station_coords: List[Tuple[Optional[float], Optional[float]]] = []
    rep_arr: List[float] = []

    for _, row in rep.iterrows():
        sid = row["stop_id"]
        canon = skey.get(sid, sid)
        # Collapse consecutive duplicate station entries (platform quirks).
        if station_ids and station_ids[-1] == canon:
            continue
        name = stop_name.get(canon) or stop_name.get(sid) or canon
        name = _clean_station_name(name)
        station_ids.append(canon)
        station_names.append(name)
        station_coords.append((stop_lat.get(canon) or stop_lat.get(sid),
                                stop_lon.get(canon) or stop_lon.get(sid)))
        rep_arr.append(row["arr_s"] if pd.notna(row["arr_s"]) else row["dep_s"])

    # --- 2. Scheduled travel times between consecutive stations --------------
    travel_times: List[float] = []
    for i in range(len(rep_arr) - 1):
        dt = (rep_arr[i + 1] or 0) - (rep_arr[i] or 0)
        travel_times.append(float(dt) if dt and dt > 0 else 90.0)

    # --- 3. Typical rush-hour headway at each station ------------------------
    # Map each stop_time row to its canonical station, then for each station
    # gather departure times inside the rush window across ALL trips and take
    # the median gap between successive trains.
    st = st.copy()
    st["station"] = st["stop_id"].map(lambda s: skey.get(s, s))
    headways = _compute_headways(st, station_ids, rush_start_s, rush_end_s)

    return LineSchedule(
        route_id=route_id,
        direction_id=direction_id,
        line_name=line_name,
        direction_name=direction_name,
        station_ids=station_ids,
        station_names=station_names,
        station_coords=station_coords,
        travel_times=travel_times,
        headways=headways,
    )


def _compute_headways(
    st: pd.DataFrame,
    station_ids: List[str],
    rush_start_s: int,
    rush_end_s: int,
) -> List[float]:
    """Median seconds between successive trains at each station during rush."""
    default_headway = 5 * 60.0
    headways: List[float] = []
    window = st[(st["dep_s"] >= rush_start_s) & (st["dep_s"] <= rush_end_s)]
    grouped = window.groupby("station")["dep_s"]

    for sid in station_ids:
        try:
            times = sorted(grouped.get_group(sid).dropna().tolist())
        except KeyError:
            times = []
        gaps = [t2 - t1 for t1, t2 in zip(times, times[1:]) if t2 - t1 > 30]
        if gaps:
            gaps.sort()
            headways.append(float(gaps[len(gaps) // 2]))  # median
        else:
            headways.append(default_headway)
    return headways


def stop_to_canonical_map(data_dir: str = DATA_DIR) -> Dict[str, str]:
    """Public accessor: map every GTFS stop_id to its canonical station id.

    Used by the realtime layer to map a live GTFS-RT ``stop_id`` back onto a
    Line 1 station node.
    """
    stops = _load_tables(data_dir)["stops"]
    return _station_key(stops)


def _clean_station_name(name: str) -> str:
    """Tidy raw TTC stop names for display.

    Raw names look like ``"Finch Station - Southbound Platform"``; we drop the
    platform descriptor (everything after " - ") and the trailing "Station".
    """
    if not isinstance(name, str):
        return str(name)
    n = name.strip()
    # Drop platform / directional descriptors after a " - " separator.
    if " - " in n:
        n = n.split(" - ", 1)[0].strip()
    for suffix in (" Subway Station", " Station"):
        if n.endswith(suffix):
            n = n[: -len(suffix)]
    return n.strip()


def _clean_headsign(headsign: str) -> str:
    """Reduce a verbose GTFS headsign to just the 'towards X' destination."""
    if not isinstance(headsign, str):
        return str(headsign)
    lower = headsign.lower()
    if "towards" in lower:
        idx = lower.index("towards")
        dest = headsign[idx + len("towards"):].strip()
        return _clean_station_name(dest)
    return _clean_station_name(headsign)


# ---------------------------------------------------------------------------
# Sanity-check entry point
# ---------------------------------------------------------------------------

def _print_summary(sched: LineSchedule) -> None:
    print(f"Line: {sched.line_name}")
    print(f"Direction {sched.direction_id}: towards {sched.direction_name}")
    print(f"Stations ({sched.num_stations}):")
    print("-" * 70)
    for i, name in enumerate(sched.station_names):
        travel = f"{sched.travel_times[i] / 60:.1f} min ->" if i < len(sched.travel_times) else ""
        hw = sched.headways[i] / 60 if i < len(sched.headways) else 0
        print(f"  {i:2d}. {name:<32} headway~{hw:4.1f}min   {travel}")
    print("-" * 70)
    total = sum(sched.travel_times) / 60
    print(f"End-to-end scheduled run time: {total:.1f} min")
    print(f"Mean rush headway: {sum(sched.headways) / len(sched.headways) / 60:.1f} min")


if __name__ == "__main__":
    schedule = get_line_schedule(LINE1_ROUTE_ID, direction_id=0)
    _print_summary(schedule)
