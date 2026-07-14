// Turn a cascade result (flat list of {train_id, station_index, scheduled_time,
// actual_time, delay}) into something we can animate: per-train trajectories
// and a function that, given a sim-clock time t, returns each train's
// fractional position along the line and its current delay.

export function buildTrajectories(cascade) {
  const byTrain = new Map();
  for (const s of cascade.samples) {
    if (!byTrain.has(s.train_id)) byTrain.set(s.train_id, []);
    byTrain.get(s.train_id).push(s);
  }
  const trains = [];
  let tMin = Infinity;
  let tMax = -Infinity;
  for (const [trainId, pts] of byTrain) {
    pts.sort((a, b) => a.station_index - b.station_index);
    for (const p of pts) {
      tMin = Math.min(tMin, p.actual_time);
      tMax = Math.max(tMax, p.actual_time);
    }
    trains.push({ trainId, pts });
  }
  trains.sort((a, b) => a.trainId - b.trainId);
  return { trains, tMin, tMax };
}

// Position of one train at clock t: returns { pos (float station index),
// delay (seconds), active (bool), done (bool) }.
export function trainAt(train, t) {
  const pts = train.pts;
  const first = pts[0];
  const last = pts[pts.length - 1];
  if (t < first.actual_time) {
    return { pos: first.station_index, delay: first.delay, active: false, done: false };
  }
  if (t >= last.actual_time) {
    return { pos: last.station_index, delay: last.delay, active: false, done: true };
  }
  for (let i = 0; i < pts.length - 1; i++) {
    const a = pts[i];
    const b = pts[i + 1];
    if (t >= a.actual_time && t <= b.actual_time) {
      const span = b.actual_time - a.actual_time || 1;
      const f = (t - a.actual_time) / span;
      return {
        pos: a.station_index + f * (b.station_index - a.station_index),
        delay: a.delay + f * (b.delay - a.delay),
        active: true,
        done: false,
      };
    }
  }
  return { pos: last.station_index, delay: last.delay, active: false, done: true };
}

// Severity color from a delay in seconds.
export function delayColor(delaySeconds) {
  const m = delaySeconds / 60;
  if (m < 1) return "#22c55e"; // green: on time
  if (m < 3) return "#eab308"; // yellow: minor
  if (m < 6) return "#f97316"; // orange: moderate
  return "#ef4444"; // red: major
}

export function delayLabel(delaySeconds) {
  const m = delaySeconds / 60;
  if (m < 1) return "on time";
  return `+${m.toFixed(1)} min`;
}
