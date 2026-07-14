"""Standalone sanity test for the cascade engine.

Run: ``python -m backend.test_simulator``

Not a pytest suite (though it could be) — it's a human-readable physical
sanity check: inject a 5-minute delay on Line 1 and show how it ripples
through the following trains, so we can eyeball whether the dynamics make
sense before wiring up any API or frontend.
"""

from __future__ import annotations

from .network_model import build_line1_network
from .simulator import (
    InitialDelayEvent,
    SimParams,
    SimpleNetwork,
    simulate_cascade,
)


def _fmt(delay_s: float) -> str:
    return f"{delay_s / 60:5.1f}m"


def _print_train_table(out, net) -> None:
    trains = sorted({p.train_id for p in out.points})
    header = "station".ljust(26) + "".join(f"  T{t:<5d}" for t in trains)
    print(header)
    print("-" * len(header))
    for i in range(net.num_stations):
        row = net.station_names[i].ljust(26)
        for t in trains:
            pt = next(p for p in out.points if p.train_id == t and p.station_index == i)
            row += "  " + _fmt(pt.delay)
        print(row)


def main() -> None:
    net = build_line1_network(direction_id=0)
    print(f"Network: {net.line_name} towards {net.direction_name} ({net.num_stations} stations)\n")

    # A signal problem holds train #3 for 5 minutes at Bloor (index 10).
    incident_station = 10
    event = InitialDelayEvent(
        station_index=incident_station,
        delay_seconds=5 * 60,
        train_id=3,
        description="Signal problem at Bloor",
        num_following_trains=4,
    )
    params = SimParams()  # default pre-calibration parameters

    print(
        f"INCIDENT: train #{event.train_id} delayed "
        f"{event.delay_seconds/60:.0f} min at {net.station_names[incident_station]} "
        f"(station {incident_station})"
    )
    used_headway = params.nominal_headway or net.headways[incident_station]
    print(
        f"Params (calibrated): min_headway={params.min_headway:.0f}s, "
        f"recovery/segment={params.recovery_per_segment:.0f}s, "
        f"nominal_headway={used_headway:.0f}s\n"
    )

    out = simulate_cascade(net, event, params)

    print("Delay by train (columns) and station (rows), minutes:")
    _print_train_table(out, net)

    print("\n--- Summary ---")
    print(f"Trains affected (>= {params.min_delay_to_propagate:.0f}s delay): {out.num_trains_affected}")
    print(f"Max downstream (following-train) delay: {_fmt(out.max_downstream_delay_seconds)}")

    # Per-following-train peak delay.
    print("\nPeak delay per train:")
    for t in sorted({p.train_id for p in out.points}):
        pts = out.points_for_train(t)
        peak = max(pts, key=lambda p: p.delay)
        tag = "  (lead/incident train)" if t == event.train_id else ""
        print(f"  Train #{t}: peak {_fmt(peak.delay)} at {peak.station_name}{tag}")

    # Physical sanity: lead-train delay should DECAY after the incident because
    # of recovery padding (no train ahead constrains it).
    lead = [p for p in out.points_for_train(event.train_id) if p.station_index >= incident_station]
    print("\nLead train delay after incident (should shrink via recovery padding):")
    print("  " + " -> ".join(_fmt(p.delay).strip() for p in lead))

    # ---- Contrast case: a tiny delay should be fully absorbed, no cascade ---
    print("\n=== Contrast: 20s blip (below noise/recovery) should NOT cascade ===")
    tiny = InitialDelayEvent(station_index=incident_station, delay_seconds=20,
                             train_id=3, num_following_trains=4)
    tiny_out = simulate_cascade(net, tiny, params)
    print(f"Trains affected: {tiny_out.num_trains_affected} "
          f"(expected 0-1: the blip is absorbed by padding)")

    # ---- Pure unit check on a synthetic toy line ---------------------------
    print("\n=== Toy line unit check (pure SimpleNetwork, tight headway) ===")
    toy = SimpleNetwork(
        station_names=[f"S{i}" for i in range(8)],
        travel_times=[120.0] * 7,
        headways=[120.0] * 8,
    )
    toy_params = SimParams(min_headway=90, recovery_per_segment=10, nominal_headway=120)
    toy_out = simulate_cascade(
        toy,
        InitialDelayEvent(station_index=1, delay_seconds=300, num_following_trains=3),
        toy_params,
    )
    print(f"Toy: headway 120s, min 90s -> threshold ~30s; 300s delay should bunch followers.")
    print(f"Toy trains affected: {toy_out.num_trains_affected} (expect all 4: heavy cascade)")


if __name__ == "__main__":
    main()
