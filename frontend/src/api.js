// Thin API client. In dev, Vite proxies /api -> backend. In prod, set
// VITE_API_BASE to the deployed backend URL.
const BASE = import.meta.env.VITE_API_BASE || "";

async function get(path) {
  const res = await fetch(`${BASE}${path}`);
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
}

export function fetchNetwork() {
  return get("/api/network");
}

export function fetchLiveCascades() {
  return get("/api/live-cascades");
}

export function fetchStatus() {
  return get("/api/status");
}

export function fetchStreetcarNetwork() {
  return get("/api/streetcar/network");
}

export function fetchStreetcarLive() {
  return get("/api/streetcar/live");
}

export function fetchSubwayAlerts() {
  return get("/api/subway-alerts");
}

export async function postSimulate({ stationIndex, delayMinutes, numFollowing = 6 }) {
  const res = await fetch(`${BASE}/api/simulate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      station_index: stationIndex,
      delay_minutes: delayMinutes,
      num_following_trains: numFollowing,
    }),
  });
  if (!res.ok) throw new Error(`simulate -> ${res.status}`);
  return res.json();
}
