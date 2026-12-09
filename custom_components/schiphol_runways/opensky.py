"""Fallback runway detection from live ADS-B positions (OpenSky Network).

Used when the LVNL-based feed has no data. It is an estimate: a runway end counts as
active when an aircraft was seen recently descending onto it or climbing away from it.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

API_URL = "https://opensky-network.org/api/states/all"
# ~50 x 50 km box around EHAM: under 25 sq deg, so 1 anonymous credit per call (400/day).
BBOX = {"lamin": "52.10", "lomin": "4.35", "lamax": "52.55", "lomax": "5.10"}
SEEN_WINDOW = timedelta(minutes=15)  # keep a runway active between sparse sightings

# Threshold (lat, lon) and true heading per runway end, from OurAirports (EHAM).
RUNWAY_ENDS: dict[str, tuple[float, float, int]] = {
    "04":  (52.3004, 4.7835, 41),  "22":  (52.3140, 4.8030, 221),
    "06":  (52.2879, 4.7340, 58),  "24":  (52.3046, 4.7775, 238),
    "09":  (52.3166, 4.7463, 87),  "27":  (52.3184, 4.7969, 267),
    "18C": (52.3314, 4.7400, 183), "36C": (52.3018, 4.7375, 3),
    "18L": (52.3213, 4.7800, 183), "36R": (52.2908, 4.7773, 3),
    "18R": (52.3627, 4.7119, 183), "36L": (52.3286, 4.7088, 3),
}

# State vector indexes: https://openskynetwork.github.io/opensky-api/rest.html
_LON, _LAT, _BARO_ALT, _ON_GROUND, _TRACK, _VRATE, _GEO_ALT = 5, 6, 7, 8, 10, 11, 13


def classify(state: list) -> tuple[str, str] | None:
    """Return ("landing" | "takeoff", runway end) for one OpenSky state vector, or None."""
    lon, lat, track, vrate = state[_LON], state[_LAT], state[_TRACK], state[_VRATE]
    alt = state[_GEO_ALT] if state[_GEO_ALT] is not None else state[_BARO_ALT]
    if state[_ON_GROUND] or None in (lon, lat, track, vrate, alt) or alt > 1500 or abs(vrate) < 1:
        return None

    for end, (tlat, tlon, heading) in RUNWAY_ENDS.items():
        if abs((track - heading + 180) % 360 - 180) > 20:
            continue
        # km from the threshold: along = distance past it in the runway direction
        dx = (lon - tlon) * 111.32 * math.cos(math.radians(tlat))
        dy = (lat - tlat) * 110.57
        h = math.radians(heading)
        along = dx * math.sin(h) + dy * math.cos(h)
        cross = dx * math.cos(h) - dy * math.sin(h)
        if abs(cross) > 0.8:  # parallel runways are 1.9+ km apart
            continue
        if vrate < 0 and alt < 1000 and -15 <= along <= 0.5:
            return ("landing", end)
        if vrate > 0 and 0 <= along <= 10:
            return ("takeoff", end)
    return None


def active_runways(seen: dict[tuple[str, str], datetime], now: datetime) -> dict[str, list[str]]:
    """Drop sightings older than SEEN_WINDOW; return what is left as landing/takeoff lists."""
    for key in [k for k, t in seen.items() if now - t > SEEN_WINDOW]:
        del seen[key]
    return {
        "landing": [end for kind, end in seen if kind == "landing"],
        "takeoff": [end for kind, end in seen if kind == "takeoff"],
    }
