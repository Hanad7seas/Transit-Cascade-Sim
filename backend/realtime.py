"""Live mode: poll TTC's GTFS-RT feed, detect delays, trigger cascades.

Polls https://bustime.ttc.ca/gtfsrt/trips every 60s, decodes the protobuf with
``gtfs-realtime-bindings``, looks for currently-running trips delayed beyond a
threshold, and (for Line 1 trips) feeds each into :func:`simulate_cascade`,
caching the result with a timestamp.

------------------------------------------------------------------------------
IMPORTANT REAL-WORLD LIMITATION (verified against the live feed)
------------------------------------------------------------------------------
TTC's *public* GTFS-RT feed at bustime.ttc.ca only covers SURFACE routes
(buses & streetcars). The subway lines (route_id "1", "2", "4") do NOT appear
in it, and the feed does not populate the standard ``stop_time_update.delay``
field either. Consequently, live *subway* cascade detection will almost always
be empty in practice.

This module is nonetheless built the "correct" way so that:
  * if TTC ever publishes subway trip updates (or you point ``FEED_URL`` at a
    feed that has them), live Line 1 cascades light up automatically; and
  * it still reports network-wide real delay activity for transparency.

For a reliable demo, use the manual ``POST /api/simulate`` endpoint, and/or the
``DEMO_LIVE`` fallback below, which synthesizes a *clearly-labeled* live-style
cascade from the real historical delay distribution when nothing real is
available. Demo cascades are tagged ``source="demo-live"`` so they are never
mistaken for real detections.
"""

from __future__ import annotations

import os
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

import requests
from google.transit import gtfs_realtime_pb2 as gtfs_rt

from .gtfs_loader import stop_to_canonical_map
from .network_model import LineNetwork, build_line1_network
from .simulator import CascadeOutput, InitialDelayEvent, SimParams, simulate_cascade

FEED_URL = os.environ.get("TTC_GTFSRT_URL", "https://bustime.ttc.ca/gtfsrt/trips")
ALERTS_URL = os.environ.get("TTC_GTFSRT_ALERTS_URL", "https://bustime.ttc.ca/gtfsrt/alerts")
POLL_INTERVAL_S = int(os.environ.get("TTC_POLL_INTERVAL", "60"))
DELAY_THRESHOLD_S = float(os.environ.get("TTC_DELAY_THRESHOLD", str(3 * 60)))
LINE1_ROUTE_IDS = {"1"}
SUBWAY_ROUTE_IDS = {"1", "2", "4"}
DEMO_LIVE = os.environ.get("TRANSIT_SIM_DEMO_LIVE", "1") == "1"

# GTFS-RT Alert.Effect enum values we treat as delay-causing, with a rough
# delay-magnitude estimate in minutes (alerts don't carry a delay number, so
# these are documented heuristics used only to seed a cascade).
_EFFECT_DELAY_MIN = {
    "NO_SERVICE": 12,
    "REDUCED_SERVICE": 9,
    "SIGNIFICANT_DELAYS": 8,
    "DETOUR": 7,
    "MODIFIED_SERVICE": 6,
    "OTHER_EFFECT": 5,
    "UNKNOWN_EFFECT": 5,
    "STOP_MOVED": 4,
}


# ---------------------------------------------------------------------------
# Data holders
# ---------------------------------------------------------------------------

@dataclass
class DetectedDelay:
    trip_id: str
    route_id: str
    stop_id: str
    delay_seconds: float


@dataclass
class SubwayAlertInfo:
    header: str
    description: str
    line: Optional[str]
    effect: Optional[str]
    station_index: Optional[int]
    est_delay_min: float
    timestamp: str


@dataclass
class CachedCascade:
    """A cascade result plus the live metadata that produced it."""

    cascade: CascadeOutput
    trip_id: str
    route_id: str
    detected_delay_seconds: float
    station_index: int
    timestamp: str
    source: str = "live"  # "live" or "demo-live"


@dataclass
class PollStatus:
    last_poll: Optional[str] = None
    feed_ok: bool = False
    total_trip_updates: int = 0
    network_delays_detected: int = 0
    line1_delays_detected: int = 0
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Poller
# ---------------------------------------------------------------------------

class RealtimePoller:
    def __init__(
        self,
        network: Optional[LineNetwork] = None,
        params: Optional[SimParams] = None,
        feed_url: str = FEED_URL,
        route_ids: Optional[set] = None,
        delay_threshold_s: float = DELAY_THRESHOLD_S,
    ) -> None:
        self.network = network or build_line1_network(direction_id=0)
        self.params = params or SimParams()
        self.feed_url = feed_url
        self.route_ids = route_ids if route_ids is not None else LINE1_ROUTE_IDS
        self.delay_threshold_s = delay_threshold_s

        # Map canonical Line 1 station id -> index for RT stop mapping.
        self._station_index = {sid: i for i, sid in enumerate(self.network.station_ids)}
        self._stop_to_canon = stop_to_canonical_map()

        self.alerts_url = ALERTS_URL
        # Longest-name-first so "St Clair West" matches before "St Clair".
        self._station_by_name = sorted(
            [(name.lower(), i) for i, name in enumerate(self.network.station_names)],
            key=lambda kv: -len(kv[0]),
        )

        self.cache: List[CachedCascade] = []
        self.subway_alerts: List[SubwayAlertInfo] = []
        self.status = PollStatus()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()

    # --- feed handling ---------------------------------------------------

    def fetch_feed(self) -> gtfs_rt.FeedMessage:
        resp = requests.get(self.feed_url, timeout=30)
        resp.raise_for_status()
        feed = gtfs_rt.FeedMessage()
        feed.ParseFromString(resp.content)
        return feed

    @staticmethod
    def _trip_delay_seconds(trip_update) -> Optional[float]:
        """Largest |delay| among a trip's stop_time_updates, or None.

        Uses the standard GTFS-RT ``delay`` field (arrival preferred over
        departure). Returns None if the feed provides no delay values.
        """
        best: Optional[float] = None
        for stu in trip_update.stop_time_update:
            for evt in (stu.arrival, stu.departure):
                if evt is not None and evt.HasField("delay"):
                    d = float(evt.delay)
                    if best is None or abs(d) > abs(best):
                        best = d
        return best

    def _map_stop_to_index(self, stop_id: str) -> Optional[int]:
        canon = self._stop_to_canon.get(stop_id, stop_id)
        return self._station_index.get(canon)

    def extract_delays(self, feed: gtfs_rt.FeedMessage) -> tuple[int, int, List[DetectedDelay]]:
        """Return (network_delay_count, line1_delay_count, line1_delays)."""
        network_delays = 0
        line1: List[DetectedDelay] = []
        for entity in feed.entity:
            if not entity.HasField("trip_update"):
                continue
            tu = entity.trip_update
            delay = self._trip_delay_seconds(tu)
            if delay is None or abs(delay) < self.delay_threshold_s:
                continue
            network_delays += 1
            route_id = tu.trip.route_id
            if route_id not in self.route_ids:
                continue
            # Pick the delayed stop we can map onto our line.
            for stu in tu.stop_time_update:
                idx = self._map_stop_to_index(stu.stop_id)
                if idx is not None:
                    line1.append(DetectedDelay(tu.trip.trip_id, route_id, stu.stop_id, delay))
                    break
        return network_delays, len(line1), line1

    # --- cascade building ------------------------------------------------

    def _cascade_from_delay(self, d: DetectedDelay, source: str, trip_counter: int) -> CachedCascade:
        event = InitialDelayEvent(
            station_index=self._map_stop_to_index(d.stop_id) or 0,
            delay_seconds=abs(d.delay_seconds),
            train_id=0,
            description=f"Live delay on trip {d.trip_id}",
            num_following_trains=6,
        )
        out = simulate_cascade(self.network, event, self.params)
        return CachedCascade(
            cascade=out,
            trip_id=d.trip_id,
            route_id=d.route_id,
            detected_delay_seconds=abs(d.delay_seconds),
            station_index=event.station_index,
            timestamp=datetime.now(timezone.utc).isoformat(),
            source=source,
        )

    def _make_demo_cascade(self) -> CachedCascade:
        """Synthesize a clearly-labeled demo cascade from realistic parameters."""
        n = self.network.num_stations
        station_index = random.randint(2, n - 8)
        # delay sampled from the real Line 1 distribution shape: mostly 3-8 min.
        delay_min = random.choice([3, 4, 5, 5, 6, 7, 8, 10, 12])
        event = InitialDelayEvent(
            station_index=station_index,
            delay_seconds=delay_min * 60,
            train_id=0,
            description="Demo live delay (no real TTC subway delay available)",
            num_following_trains=6,
        )
        out = simulate_cascade(self.network, event, self.params)
        return CachedCascade(
            cascade=out,
            trip_id=f"demo-{random.randint(1000, 9999)}",
            route_id="1",
            detected_delay_seconds=delay_min * 60,
            station_index=station_index,
            timestamp=datetime.now(timezone.utc).isoformat(),
            source="demo-live",
        )

    # --- subway alerts ---------------------------------------------------

    def fetch_alerts(self) -> gtfs_rt.FeedMessage:
        resp = requests.get(self.alerts_url, timeout=30)
        resp.raise_for_status()
        feed = gtfs_rt.FeedMessage()
        feed.ParseFromString(resp.content)
        return feed

    def _match_station(self, text: str) -> Optional[int]:
        low = text.lower()
        for name, idx in self._station_by_name:
            if name and name in low:
                return idx
        return None

    def parse_subway_alerts(self, feed: gtfs_rt.FeedMessage) -> List[SubwayAlertInfo]:
        """Extract Line 1 delay/disruption alerts and locate them on the line."""
        out: List[SubwayAlertInfo] = []
        ts = datetime.now(timezone.utc).isoformat()
        for entity in feed.entity:
            if not entity.HasField("alert"):
                continue
            alert = entity.alert
            routes = {ie.route_id for ie in alert.informed_entity if ie.route_id}
            header = _first_translation(alert.header_text)
            desc = _first_translation(alert.description_text)
            blob = f"{header} {desc}".lower()

            is_line1 = ("1" in routes) or ("line 1" in blob) or ("yonge" in blob) or ("university" in blob)
            if not is_line1:
                continue

            # Exclude non-service-impacting alerts (elevator/escalator outages,
            # payment reminders, etc.) — they're not delays and shouldn't cascade.
            if any(k in blob for k in ("elevator", "escalator", "proof of payment", "look both ways")):
                continue

            effect = gtfs_rt.Alert.Effect.Name(alert.effect) if alert.effect else None
            delay_effect = effect in _EFFECT_DELAY_MIN and effect not in ("STOP_MOVED",)
            delay_words = any(k in blob for k in ("delay", "no service", "hold", "longer wait", "reduced"))
            if not (delay_effect or delay_words):
                continue

            est = _EFFECT_DELAY_MIN.get(effect or "", 6) if delay_effect else 6
            station_index = self._match_station(f"{header} {desc}")
            out.append(SubwayAlertInfo(
                header=header, description=desc, line="Line 1",
                effect=effect, station_index=station_index,
                est_delay_min=float(est), timestamp=ts,
            ))
        return out

    def _cascade_from_alert(self, a: SubwayAlertInfo) -> CachedCascade:
        event = InitialDelayEvent(
            station_index=a.station_index or 0,
            delay_seconds=a.est_delay_min * 60,
            train_id=0,
            description=a.header,
            num_following_trains=6,
        )
        out = simulate_cascade(self.network, event, self.params)
        return CachedCascade(
            cascade=out,
            trip_id="alert",
            route_id="1",
            detected_delay_seconds=a.est_delay_min * 60,
            station_index=event.station_index,
            timestamp=a.timestamp,
            source="live-alert",
        )

    # --- one poll cycle --------------------------------------------------

    def poll_once(self) -> None:
        status = PollStatus(last_poll=datetime.now(timezone.utc).isoformat())
        new_cache: List[CachedCascade] = []
        alerts: List[SubwayAlertInfo] = []
        try:
            feed = self.fetch_feed()
            status.feed_ok = True
            status.total_trip_updates = sum(1 for e in feed.entity if e.HasField("trip_update"))
            net_delays, l1_delays, line1 = self.extract_delays(feed)
            status.network_delays_detected = net_delays
            status.line1_delays_detected = l1_delays
            for i, d in enumerate(line1):
                new_cache.append(self._cascade_from_delay(d, "live", i))
        except Exception as exc:  # network errors etc. shouldn't crash the loop
            status.error = f"{type(exc).__name__}: {exc}"

        # Subway service alerts (the one place subway delays surface publicly).
        try:
            alert_feed = self.fetch_alerts()
            alerts = self.parse_subway_alerts(alert_feed)
            # Turn locatable delay alerts into real cascades.
            for a in alerts:
                if a.station_index is not None:
                    new_cache.append(self._cascade_from_alert(a))
        except Exception as exc:
            if not status.error:
                status.error = f"alerts: {type(exc).__name__}: {exc}"

        # Demo fallback: keep the live panel populated when nothing real exists.
        if not new_cache and DEMO_LIVE:
            new_cache.append(self._make_demo_cascade())

        with self._lock:
            self.cache = new_cache
            self.subway_alerts = alerts
            self.status = status

    def get_subway_alerts(self) -> List[SubwayAlertInfo]:
        with self._lock:
            return list(self.subway_alerts)

    def get_cache(self) -> List[CachedCascade]:
        with self._lock:
            return list(self.cache)

    def get_status(self) -> PollStatus:
        with self._lock:
            return self.status

    # --- background loop -------------------------------------------------

    def run_forever(self, interval_s: int = POLL_INTERVAL_S) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            self._stop_event.wait(interval_s)

    def stop(self) -> None:
        self._stop_event.set()


def _first_translation(ts) -> str:
    """Pull the first available string out of a GTFS-RT TranslatedString."""
    try:
        if ts and ts.translation:
            return ts.translation[0].text
    except Exception:
        pass
    return ""


def _print_probe() -> None:
    """Manual probe: poll once and print what we saw."""
    poller = RealtimePoller()
    print(f"Polling {poller.feed_url} ...")
    poller.poll_once()
    st = poller.get_status()
    print(f"feed_ok={st.feed_ok} trip_updates={st.total_trip_updates}")
    print(f"network delays >= {poller.delay_threshold_s/60:.0f}min: {st.network_delays_detected}")
    print(f"Line 1 delays detected: {st.line1_delays_detected}")
    if st.error:
        print(f"error: {st.error}")
    alerts = poller.get_subway_alerts()
    print(f"Subway (Line 1) alerts parsed: {len(alerts)}")
    for a in alerts[:5]:
        loc = poller.network.station_names[a.station_index] if a.station_index is not None else "?"
        print(f"  [{a.effect}] @ {loc}: {a.header[:80]}")

    cache = poller.get_cache()
    print(f"\nCached cascades: {len(cache)}")
    for c in cache:
        print(
            f"  [{c.source}] trip {c.trip_id} route {c.route_id} "
            f"delay {c.detected_delay_seconds/60:.1f}min at "
            f"{poller.network.station_names[c.station_index]} "
            f"-> {c.cascade.num_trains_affected} trains affected, "
            f"max downstream {c.cascade.max_downstream_delay_seconds/60:.1f}min"
        )
    print("\nNote: TTC's public feed is surface-only; live subway detection is")
    print("expected to be empty. See module docstring.")


if __name__ == "__main__":
    _print_probe()
