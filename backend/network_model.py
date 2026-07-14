"""Build the subway line as a directed graph using networkx.

Each station is a node; each segment between two consecutive stations is a
directed edge carrying ``scheduled_travel_time`` and ``scheduled_headway``
attributes. The simulator consumes this graph (or the lightweight
:class:`LineNetwork` wrapper) — it does not touch pandas or GTFS files.

Run directly (`python -m backend.network_model`) to print the graph.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import networkx as nx

from .gtfs_loader import LINE1_ROUTE_ID, LineSchedule, get_line_schedule


@dataclass
class LineNetwork:
    """A thin, simulation-friendly view over the station graph.

    The networkx graph is authoritative; these parallel lists are convenient,
    order-preserving accessors so the simulator can index stations 0..N-1
    without repeatedly querying the graph.
    """

    line_name: str
    direction_name: str
    graph: nx.DiGraph
    station_names: List[str]
    station_ids: List[str]
    station_coords: List[Tuple[Optional[float], Optional[float]]]
    travel_times: List[float]   # seconds, len = N-1
    headways: List[float]       # seconds, len = N

    @property
    def num_stations(self) -> int:
        return len(self.station_names)

    def travel_time(self, from_index: int, to_index: int) -> float:
        """Scheduled travel time (s) for the edge from_index -> to_index."""
        return float(self.graph[from_index][to_index]["scheduled_travel_time"])

    def headway_at(self, index: int) -> float:
        """Scheduled headway (s) at a station node."""
        return float(self.graph.nodes[index]["scheduled_headway"])

    def scheduled_arrival(self, station_index: int) -> float:
        """Cumulative scheduled travel time from station 0 to station_index."""
        return float(sum(self.travel_times[:station_index]))


def build_network(schedule: LineSchedule) -> LineNetwork:
    """Convert a :class:`LineSchedule` into a :class:`LineNetwork` graph."""
    g = nx.DiGraph(line=schedule.line_name, direction=schedule.direction_name)

    for i, name in enumerate(schedule.station_names):
        lat, lon = schedule.station_coords[i] if i < len(schedule.station_coords) else (None, None)
        g.add_node(
            i,
            name=name,
            station_id=schedule.station_ids[i],
            lat=lat,
            lon=lon,
            scheduled_headway=schedule.headways[i],
        )

    for i in range(schedule.num_stations - 1):
        g.add_edge(
            i,
            i + 1,
            scheduled_travel_time=schedule.travel_times[i],
            scheduled_headway=schedule.headways[i],
        )

    return LineNetwork(
        line_name=schedule.line_name,
        direction_name=schedule.direction_name,
        graph=g,
        station_names=list(schedule.station_names),
        station_ids=list(schedule.station_ids),
        station_coords=list(schedule.station_coords),
        travel_times=list(schedule.travel_times),
        headways=list(schedule.headways),
    )


def build_line1_network(direction_id: int = 0) -> LineNetwork:
    """Convenience: build the Line 1 network directly from the GTFS feed."""
    schedule = get_line_schedule(LINE1_ROUTE_ID, direction_id=direction_id)
    return build_network(schedule)


def _print_graph(net: LineNetwork) -> None:
    g = net.graph
    print(f"Graph: {net.line_name} (towards {net.direction_name})")
    print(f"Nodes: {g.number_of_nodes()}   Edges: {g.number_of_edges()}")
    print("-" * 74)
    for u, v, data in g.edges(data=True):
        tt = data["scheduled_travel_time"] / 60
        hw = data["scheduled_headway"] / 60
        print(
            f"  [{u:2d}] {net.station_names[u]:<26} --{tt:4.1f}min--> "
            f"[{v:2d}] {net.station_names[v]:<26} (hw {hw:.1f}m)"
        )
    print("-" * 74)
    print(f"Total scheduled run: {sum(net.travel_times) / 60:.1f} min")


if __name__ == "__main__":
    network = build_line1_network(direction_id=0)
    _print_graph(network)
