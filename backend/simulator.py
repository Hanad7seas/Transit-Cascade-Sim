"""Core delay-cascade simulation engine.

PURE PYTHON. This module deliberately imports nothing from FastAPI, Pydantic,
networkx, or pandas so it can be unit-tested and reasoned about in isolation.
The only thing it needs from the outside world is a "network-like" object that
exposes:

    - ``num_stations``            : int
    - ``station_names``           : list[str]
    - ``travel_times``            : list[float]  (seconds, length N-1)
    - ``headways``                : list[float]  (seconds, length N)

``network_model.LineNetwork`` satisfies this, but so does the tiny
:class:`SimpleNetwork` defined here, which is handy for tests.

------------------------------------------------------------------------------
THE MODEL
------------------------------------------------------------------------------
We model a single direction of a line as a sequence of stations 0..N-1. Trains
run in the same direction, nominally spaced by a scheduled headway ``H``.

The train that receives the incident is the *lead* train (local index 0). We
simulate ``K`` *following* trains behind it (local indices 1..K); trains ahead
of the incident are unaffected and not simulated.

For train ``j`` at station ``i`` we track scheduled vs. actual arrival time.
``delay = actual - scheduled``. Two coupled mechanisms drive the cascade:

1. RECOVERY (schedule padding).
   Real schedules bake in slack. Between two stations a train can shave up to
   ``recovery_per_segment`` seconds off an existing delay. So an isolated delay
   decays linearly with distance and small delays are fully absorbed. This is
   why a modest bump at one station may never cascade.

2. BUNCHING (minimum safe headway).
   Two trains cannot occupy the same block. A following train must keep at
   least ``min_headway`` seconds behind the train ahead *at every station*. If
   the train ahead is delayed enough that the gap would drop below
   ``min_headway``, the follower is forced to slow down and inherits delay it
   did not cause. That inherited delay then constrains the train behind *it* —
   the cascade.

   The bunching threshold falls out of the math: a follower only starts to be
   held up once the lead train's delay exceeds ``H - min_headway``. With
   ``H ~ 140s`` and ``min_headway ~ 75s`` that threshold is ~65s, so a 5-minute
   incident comfortably triggers a cascade while a 30-second blip does not.

The recurrence, evaluated station-by-station and train-by-train:

    own = max(0, delay[j][i-1] - recovery_per_segment)      # recovery
    tentative = scheduled[j][i] + own
    forced     = actual[j-1][i] + min_headway               # bunching
    actual[j][i] = max(tentative, forced)

which is a small min-plus (max-plus) linear system — the standard way transit
researchers model headway-based delay propagation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Protocol, Sequence


# ---------------------------------------------------------------------------
# Interfaces / lightweight network for standalone testing
# ---------------------------------------------------------------------------

class NetworkLike(Protocol):
    num_stations: int
    station_names: Sequence[str]
    travel_times: Sequence[float]
    headways: Sequence[float]


@dataclass
class SimpleNetwork:
    """Minimal network usable without networkx/pandas (tests, experiments)."""

    station_names: List[str]
    travel_times: List[float]
    headways: List[float]

    @property
    def num_stations(self) -> int:
        return len(self.station_names)


# ---------------------------------------------------------------------------
# Parameters (these are what Stage 5 calibrates)
# ---------------------------------------------------------------------------

@dataclass
class SimParams:
    """Tunable physical parameters of the cascade model.

    Defaults below are the values produced by ``calibrate.py`` against the 2025
    TTC Line 1 delay history (run `python -m backend.calibrate` to reproduce):

      min_headway=120s, nominal_headway=240s, recovery_per_segment=15s.
    """

    # Minimum safe separation between successive trains (seconds).
    # CALIBRATED: 10th-percentile of the real "effective headway" (Min Gap minus
    # Min Delay) on Line 1 -> ~2 min. This is the tightest spacing trains were
    # observed running at, i.e. the signal-block/dwell-limited safe floor.
    min_headway: float = 120.0

    # Delay (seconds) a train can absorb per inter-station segment via schedule
    # padding / running-time slack.
    # CALIBRATED: 12% of the mean Line 1 inter-station running time (~123s) ->
    # 15s. Anchored to the standard ~10-15% schedule-padding heuristic; the
    # historical data does not directly observe per-segment recovery.
    recovery_per_segment: float = 15.0

    # Nominal dispatch headway (seconds). If None, taken from the network's
    # headway at the incident station.
    # CALIBRATED default: 240s (4 min) = median real effective headway on Line 1
    # (a peak/off-peak mix, larger than the GTFS peak-only headway as expected).
    nominal_headway: Optional[float] = 240.0

    # A delay smaller than this (seconds) is treated as noise and ignored.
    min_delay_to_propagate: float = 30.0


# ---------------------------------------------------------------------------
# Events & results (plain dataclasses; serialized elsewhere)
# ---------------------------------------------------------------------------

@dataclass
class InitialDelayEvent:
    """The triggering incident."""

    station_index: int
    delay_seconds: float
    train_id: int = 0                 # label for the lead/affected train
    description: str = ""
    num_following_trains: int = 4


@dataclass
class DelayPoint:
    """One (train, station) reading in the cascade time-series."""

    train_id: int
    station_index: int
    station_name: str
    scheduled_time: float
    actual_time: float
    delay: float


@dataclass
class CascadeOutput:
    """Full simulation result — a flat time-series plus summary stats."""

    initial_station_index: int
    initial_station_name: str
    initial_delay_seconds: float
    params: SimParams
    points: List[DelayPoint] = field(default_factory=list)

    # summary
    num_trains_affected: int = 0
    max_downstream_delay_seconds: float = 0.0

    def points_for_train(self, train_id: int) -> List[DelayPoint]:
        return [p for p in self.points if p.train_id == train_id]


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------

def simulate_cascade(
    network: NetworkLike,
    initial_delay_event: InitialDelayEvent,
    params: Optional[SimParams] = None,
) -> CascadeOutput:
    """Simulate how one train's delay ripples through following trains.

    Returns a :class:`CascadeOutput` whose ``points`` list is the time-series
    of delays for each (train, station), suitable for animation.
    """
    params = params or SimParams()
    n = network.num_stations
    s0 = initial_delay_event.station_index
    if not (0 <= s0 < n):
        raise ValueError(f"station_index {s0} out of range 0..{n - 1}")

    # Cumulative scheduled travel time from station 0 to each station.
    cum = [0.0] * n
    for i in range(1, n):
        cum[i] = cum[i - 1] + float(network.travel_times[i - 1])

    # Nominal dispatch headway.
    H = params.nominal_headway
    if H is None:
        H = float(network.headways[s0]) if network.headways else 150.0
    H = max(H, params.min_headway + 1.0)  # schedule must beat the safety floor

    k = initial_delay_event.num_following_trains
    lead_label = initial_delay_event.train_id
    num_trains = k + 1  # lead + followers

    # scheduled[j][i] and actual[j][i]. Local index j=0 is the lead train;
    # following trains are spaced H apart *behind* it (later arrival times).
    scheduled = [[j * H + cum[i] for i in range(n)] for j in range(num_trains)]
    actual = [[0.0] * n for _ in range(num_trains)]

    recovery = params.recovery_per_segment
    min_hw = params.min_headway
    init_delay = initial_delay_event.delay_seconds

    for i in range(n):
        for j in range(num_trains):
            sched = scheduled[j][i]

            if i == 0:
                own_delay = init_delay if (j == 0 and s0 == 0) else 0.0
                tentative = sched + own_delay
            else:
                prev_delay = actual[j][i - 1] - scheduled[j][i - 1]
                # Recovery: shave padding off whatever delay we carried in.
                carried = max(0.0, prev_delay - recovery)
                # Inject the incident exactly at the lead train's incident station.
                if j == 0 and i == s0:
                    carried += init_delay
                tentative = sched + carried

            if j == 0:
                actual[j][i] = tentative
            else:
                forced = actual[j - 1][i] + min_hw  # can't crowd the train ahead
                actual[j][i] = max(tentative, forced)

    # --- Assemble time-series & summary -------------------------------------
    out = CascadeOutput(
        initial_station_index=s0,
        initial_station_name=network.station_names[s0],
        initial_delay_seconds=init_delay,
        params=params,
    )

    affected = set()
    max_downstream = 0.0
    for j in range(num_trains):
        train_label = lead_label + j
        for i in range(n):
            delay = actual[j][i] - scheduled[j][i]
            # Clean up tiny floating residue.
            if abs(delay) < 1e-6:
                delay = 0.0
            out.points.append(
                DelayPoint(
                    train_id=train_label,
                    station_index=i,
                    station_name=network.station_names[i],
                    scheduled_time=scheduled[j][i],
                    actual_time=actual[j][i],
                    delay=delay,
                )
            )
            if delay >= params.min_delay_to_propagate:
                affected.add(train_label)
                if j > 0:  # "downstream" = following trains, not the culprit
                    max_downstream = max(max_downstream, delay)

    out.num_trains_affected = len(affected)
    out.max_downstream_delay_seconds = max_downstream
    return out
