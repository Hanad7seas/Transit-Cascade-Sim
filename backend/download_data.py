"""Download the datasets this project needs into ``backend/data/``.

Run once after cloning:  ``python -m backend.download_data``

Fetches:
  1. TTC static GTFS schedule feed (zip) and extracts it to data/gtfs/
  2. TTC Subway Delay Data (2025) CSV  -> data/ttc_delays_2025.csv
  3. TTC delay Code Descriptions CSV   -> data/ttc_delay_codes.csv

These files are intentionally git-ignored (the GTFS zip is ~35 MB).
"""

from __future__ import annotations

import io
import os
import zipfile

import requests

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")

GTFS_ZIP_URL = (
    "https://opendata.toronto.ca/toronto.transit.commission/"
    "ttc-routes-and-schedules/OpenData_TTC_Schedules.zip"
)
# Toronto Open Data (CKAN) datastore dump endpoints:
DELAYS_2025_URL = (
    "https://ckan0.cf.opendata.inter.prod-toronto.ca/datastore/dump/"
    "6088e14f-e46e-4f5c-9daa-dea1359ad396"
)
DELAY_CODES_URL = (
    "https://ckan0.cf.opendata.inter.prod-toronto.ca/datastore/dump/"
    "9e9efbb6-3a2f-4934-ac94-9150ecaeb548"
)


def _get(url: str) -> bytes:
    print(f"  downloading {url}")
    resp = requests.get(url, timeout=300)
    resp.raise_for_status()
    return resp.content


def main() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)

    print("1/3 TTC static GTFS feed…")
    gtfs_bytes = _get(GTFS_ZIP_URL)
    with zipfile.ZipFile(io.BytesIO(gtfs_bytes)) as zf:
        zf.extractall(os.path.join(DATA_DIR, "gtfs"))
    print(f"    extracted to {os.path.join(DATA_DIR, 'gtfs')}")

    print("2/3 TTC Subway Delay Data (2025)…")
    with open(os.path.join(DATA_DIR, "ttc_delays_2025.csv"), "wb") as f:
        f.write(_get(DELAYS_2025_URL))

    print("3/3 TTC delay Code Descriptions…")
    with open(os.path.join(DATA_DIR, "ttc_delay_codes.csv"), "wb") as f:
        f.write(_get(DELAY_CODES_URL))

    print("Done. Verify with:  python -m backend.gtfs_loader")


if __name__ == "__main__":
    main()
