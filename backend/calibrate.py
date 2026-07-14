"""Rough calibration of the cascade model against real TTC delay history.

Data: Toronto Open Data "TTC Subway Delay Data" (2025 file), downloaded to
``backend/data/ttc_delays_2025.csv``. Columns we use:
    Date, Time, Station, Code, Min Delay, Min Gap, Bound, Line

We only look at Line 1 (``Line == 'YU'``, Yonge-University).

------------------------------------------------------------------------------
WHAT WE CALIBRATE AND WHY  (see the printed report for the actual numbers)
------------------------------------------------------------------------------
This is intentionally NOT a rigorous statistical fit — the historical data logs
discrete incidents, not per-train trajectories, so we can only anchor the
model's free parameters to observable aggregates. Three anchors:

1. nominal_headway  <-  median(Min Gap - Min Delay)
   TTC's "Min Gap" is the service gap (minutes) that resulted from an incident;
   subtracting the delay itself leaves the underlying train-to-train gap that
   was in effect. Its median (~4 min on Line 1, a peak/off-peak mix) is a
   defensible operational headway — larger than the GTFS peak-only headway,
   which is expected since incidents happen at all hours.

2. min_headway  <-  low percentile of that same (Min Gap - Min Delay)
   The tightest gaps trains actually ran at approximate the signal-block /
   dwell-limited minimum safe separation. We take a low percentile as the
   floor. (There is no dedicated "minimum safe headway" field, so this is an
   inference, documented as such.)

3. recovery_per_segment  <-  chosen by a small grid search so the model's
   predicted number of *downstream trains affected* for the real distribution
   of incident sizes lands in the same ballpark as the observed size of real
   clustered delay sequences (mean ~2.2 incidents within 30 min). This is the
   loosest anchor: TTC only logs a follow-on incident when it independently
   crosses the reporting threshold, so real clusters *under*-count bunching.
   We therefore aim for the model to be in the same order of magnitude, not to
   match exactly, and lean slightly toward faster recovery to stay conservative.
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Dict, List, Optional, Tuple

import pandas as pd

from .network_model import build_line1_network
from .simulator import InitialDelayEvent, SimParams, simulate_cascade

DELAY_CSV = os.path.join(os.path.dirname(__file__), "data", "ttc_delays_2025.csv")


# ---------------------------------------------------------------------------
# Data loading + station matching
# ---------------------------------------------------------------------------

def load_line1_incidents(path: str = DELAY_CSV) -> pd.DataFrame:
    df = pd.read_csv(path)
    yu = df[df["Line"] == "YU"].copy()
    yu = yu[yu["Min Delay"] > 0].copy()
    yu["dt"] = pd.to_datetime(yu["Date"] + " " + yu["Time"], errors="coerce")
    return yu


def _norm(name: str) -> str:
    n = str(name).upper()
    for junk in ("STATION", "SUBWAY", "TOWARDS", "PLATFORM"):
        n = n.replace(junk, "")
    return "".join(ch for ch in n if ch.isalnum())


def build_station_index(net) -> Dict[str, int]:
    return {_norm(name): i for i, name in enumerate(net.station_names)}


def match_station(raw: str, index: Dict[str, int]) -> Optional[int]:
    key = _norm(raw)
    if key in index:
        return index[key]
    # loose contains-match for names like "YONGE-UNIVERSITY" quirks
    for k, i in index.items():
        if k and (k in key or key in k):
            return i
    return None


# ---------------------------------------------------------------------------
# Empirical anchors
# ---------------------------------------------------------------------------

def empirical_anchors(inc: pd.DataFrame) -> Dict[str, float]:
    eff = (inc["Min Gap"] - inc["Min Delay"])
    eff = eff[eff > 0]
    nominal_headway_min = float(eff.median())
    min_headway_min = float(eff.quantile(0.10))

    mean_cluster, median_cluster = _cluster_stats(inc)

    return {
        "median_delay_min": float(inc["Min Delay"].median()),
        "p75_delay_min": float(inc["Min Delay"].quantile(0.75)),
        "nominal_headway_min": nominal_headway_min,
        "min_headway_min": min_headway_min,
        "mean_cluster_size": mean_cluster,
        "median_cluster_size": median_cluster,
    }


def _cluster_stats(inc: pd.DataFrame, window_s: int = 1800) -> Tuple[float, float]:
    """Mean/median size of clustered delay sequences (>=2 within a window)."""
    g = inc.dropna(subset=["dt"]).sort_values("dt")
    rows = g[["dt", "Bound"]].values
    sizes: List[int] = []
    i, n = 0, len(rows)
    while i < n:
        j = i + 1
        members = 1
        while j < n and (rows[j][0] - rows[i][0]).total_seconds() <= window_s and rows[j][1] == rows[i][1]:
            members += 1
            j += 1
        if members >= 2:
            sizes.append(members)
        i = j if j > i + 1 else i + 1
    if not sizes:
        return 0.0, 0.0
    return float(sum(sizes) / len(sizes)), float(sorted(sizes)[len(sizes) // 2])


# ---------------------------------------------------------------------------
# Grid search on recovery_per_segment
# ---------------------------------------------------------------------------

def evaluate_params(net, inc: pd.DataFrame, params: SimParams, sample: int = 400) -> float:
    """Mean number of *downstream* (following) trains a real incident affects."""
    index = build_station_index(net)
    subset = inc.sample(n=min(sample, len(inc)), random_state=42)
    downstream_counts: List[int] = []
    for _, row in subset.iterrows():
        si = match_station(row["Station"], index)
        if si is None:
            continue
        event = InitialDelayEvent(
            station_index=si,
            delay_seconds=float(row["Min Delay"]) * 60,
            train_id=0,
            num_following_trains=6,
        )
        out = simulate_cascade(net, event, params)
        # downstream = following trains (train_id > 0) crossing the noise floor
        followers = {
            p.train_id
            for p in out.points
            if p.train_id > 0 and p.delay >= params.min_delay_to_propagate
        }
        downstream_counts.append(len(followers))
    return sum(downstream_counts) / len(downstream_counts) if downstream_counts else 0.0


def calibrate() -> SimParams:
    net = build_line1_network(direction_id=0)
    inc = load_line1_incidents()
    a = empirical_anchors(inc)

    print("=" * 72)
    print("CALIBRATION AGAINST REAL TTC LINE 1 DELAY DATA (2025)")
    print("=" * 72)
    print(f"Incidents analyzed (Line 1, delay>0): {len(inc)}")
    print(f"  Median logged delay:        {a['median_delay_min']:.1f} min")
    print(f"  75th-pctile logged delay:   {a['p75_delay_min']:.1f} min")
    print(f"  Effective headway (Gap-Delay) median: {a['nominal_headway_min']:.1f} min")
    print(f"  Effective headway 10th pctile (->min safe): {a['min_headway_min']:.1f} min")
    print(f"  Real clustered sequences: mean {a['mean_cluster_size']:.2f}, "
          f"median {a['median_cluster_size']:.0f} incidents/cluster")
    print("-" * 72)

    nominal_headway = a["nominal_headway_min"] * 60
    min_headway = max(60.0, a["min_headway_min"] * 60)  # never below 60s physically

    # --- recovery_per_segment: anchored to schedule-padding physics ----------
    # Transit schedules bake in ~10-15% running-time padding as recovery slack.
    # We take 12% of the MEAN inter-station running time on Line 1. The
    # follower-count metric below is insensitive to this value (see note), so
    # we set it from first principles rather than the grid search.
    mean_segment_s = sum(net.travel_times) / len(net.travel_times)
    padding_fraction = 0.12
    recovery = round(padding_fraction * mean_segment_s)
    print(f"Mean inter-station running time: {mean_segment_s:.0f}s "
          f"-> recovery = {padding_fraction*100:.0f}% padding = {recovery}s/segment")
    print("-" * 72)

    # --- VALIDATION grid: confirm downstream-train count is realistic --------
    # The number of following trains a delay bunches is set by the headway
    # ratio (threshold = nominal_headway - min_headway), NOT by recovery, so
    # this sweep is (correctly) flat in recovery. We use it only to check the
    # count lands near the observed real cluster size.
    target = a["mean_cluster_size"] - 1.0  # follow-on incidents beyond the culprit
    print(f"Validation: observed follow-on incidents/cluster ~ {target:.2f}")
    print(f"(model may exceed this: TTC under-logs bunching that clears quickly)")
    for rtest in (recovery, recovery * 2, recovery * 3):
        params = SimParams(min_headway=min_headway, recovery_per_segment=float(rtest),
                           nominal_headway=nominal_headway)
        mean_down = evaluate_params(net, inc, params)
        print(f"  recovery={rtest:3.0f}s/seg -> model mean downstream trains {mean_down:.2f}")

    # --- spatial-decay sanity: how far does a median (5 min) delay reach? -----
    med_params = SimParams(min_headway=min_headway, recovery_per_segment=float(recovery),
                           nominal_headway=nominal_headway)
    reach = _lead_reach_stations(net, a["median_delay_min"], med_params)
    print(f"Median 5-min incident: lead-train delay clears after ~{reach} stations "
          f"(recovery-driven).")

    tuned = SimParams(
        min_headway=round(min_headway),
        recovery_per_segment=float(recovery),
        nominal_headway=round(nominal_headway),
    )
    print("-" * 72)
    print("TUNED PARAMETERS:")
    print(f"  nominal_headway      = {tuned.nominal_headway:.0f} s "
          f"({tuned.nominal_headway/60:.1f} min)  [median effective headway = Gap-Delay]")
    print(f"  min_headway          = {tuned.min_headway:.0f} s "
          f"({tuned.min_headway/60:.1f} min)  [10th-pctile effective headway]")
    print(f"  recovery_per_segment = {tuned.recovery_per_segment:.0f} s  "
          f"[12% of mean {mean_segment_s:.0f}s segment runtime = schedule padding]")
    print("=" * 72)
    print("These are the values baked into SimParams defaults in simulator.py.")
    return tuned


def _lead_reach_stations(net, delay_min: float, params: SimParams) -> int:
    """How many stations until the lead train's delay drops below the floor."""
    mid = net.num_stations // 3
    out = simulate_cascade(
        net,
        InitialDelayEvent(station_index=mid, delay_seconds=delay_min * 60,
                          train_id=0, num_following_trains=0),
        params,
    )
    lead = [p for p in out.points_for_train(0) if p.station_index >= mid]
    for offset, p in enumerate(lead):
        if p.delay < params.min_delay_to_propagate:
            return offset
    return len(lead)


if __name__ == "__main__":
    calibrate()
