"""Fallback runway detection from live ADS-B positions (OpenSky Network).

Used when the LVNL-based feed has no data. It is an estimate: a runway end counts as
active when an aircraft was seen recently descending onto it or climbing away from it.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

import aiohttp

API_URL = "https://opensky-network.org/api/states/all"
TOKEN_URL = (
    "https://auth.opensky-network.org/auth/realms/opensky-network/protocol/openid-connect/token"
)
# Calls cost 1 credit: anonymous gets 400/day, a free account (API client) 4000/day.
POLL_ANONYMOUS = timedelta(minutes=4)
POLL_ACCOUNT = timedelta(seconds=30)
# ~50 x 50 km box around EHAM: under 25 sq deg, so 1 anonymous credit per call (400/day).
BBOX = {"lamin": "52.10", "lomin": "4.35", "lamax": "52.55", "lomax": "5.10"}
SEEN_WINDOW = timedelta(minutes=15)  # keep a runway active between sparse sightings
# A departure is visible for ~1.5 min (ground roll + straight climb) against ~3.5 min for an
# approach, so with 4-min polling takeoff runways need a longer memory to stay active.
TAKEOFF_WINDOW = timedelta(minutes=30)
ACCOUNT_WINDOW = timedelta(minutes=10)  # landings and takeoffs, with 30 s polling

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
_LON, _LAT, _BARO_ALT, _ON_GROUND, _SPEED, _TRACK, _VRATE, _GEO_ALT = 5, 6, 7, 8, 9, 10, 11, 13


async def fetch_token(
    session: aiohttp.ClientSession, client_id: str, client_secret: str
) -> tuple[str, int]:
    """Return (access token, lifetime in s). Raises aiohttp.ClientResponseError (401 = bad keys)."""
    async with session.post(
        TOKEN_URL,
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        },
        timeout=aiohttp.ClientTimeout(total=20),
    ) as resp:
        resp.raise_for_status()
        body = await resp.json(content_type=None)
    return body["access_token"], int(body.get("expires_in", 1800))


def classify(state: list) -> tuple[str, str] | None:
    """Return ("landing" | "takeoff" | "roll", runway end) for one state vector, or None.

    "roll" is a fast ground run along a runway: a takeoff roll or a landing rollout.
    """
    lon, lat, track = state[_LON], state[_LAT], state[_TRACK]
    if None in (lon, lat, track):
        return None
    if state[_ON_GROUND]:
        if (state[_SPEED] or 0) < 40:  # m/s; taxiing is far slower
            return None
        alt, vrate = 0.0, 0.0
    else:
        alt = state[_GEO_ALT] if state[_GEO_ALT] is not None else state[_BARO_ALT]
        vrate = state[_VRATE]
        if alt is None or vrate is None or alt > 1500 or abs(vrate) < 1:
            return None

    # Several ends can fit (22 and 24 are only 17 deg apart with nearby thresholds),
    # so take the one whose centreline the aircraft is closest to.
    best: tuple[float, tuple[str, str]] | None = None
    for end, (tlat, tlon, heading) in RUNWAY_ENDS.items():
        off = abs((track - heading + 180) % 360 - 180)
        # km from the threshold: along = distance past it in the runway direction
        dx = (lon - tlon) * 111.32 * math.cos(math.radians(tlat))
        dy = (lat - tlat) * 110.57
        h = math.radians(heading)
        along = dx * math.sin(h) + dy * math.cos(h)
        cross = abs(dx * math.cos(h) - dy * math.sin(h))
        hit = None
        if state[_ON_GROUND]:
            if off <= 15 and cross <= 0.2 and -0.5 <= along <= 4:
                hit = "roll"
        elif cross > 0.8:  # parallel runways are 1.9+ km apart
            continue
        # on final: aligned within 10 deg and no higher than a 3 deg glide path (+150 m slack);
        # this rejects aircraft turning onto another runway's final
        elif (
            vrate < 0 and off <= 10 and -15 <= along <= 0.5
            and alt <= 52 * max(-along, 0) + 150
        ):
            hit = "landing"
        # departures turn soon after lift-off, so allow a wider track offset beyond the runway;
        # over it stay strict, as 24 departures lift off right next to the 18L/36R strip
        elif vrate > 0 and off <= (15 if along <= 4 else 45) and 0 <= along <= 10:
            hit = "takeoff"
        if hit and (best is None or cross < best[0]):
            best = (cross, (hit, end))
    return best[1] if best else None


def active_runways(
    seen: dict[tuple[str, str], datetime],
    now: datetime,
    hits: dict[tuple[str, str], int] | None = None,
    account: bool = False,
) -> dict[str, list[str]]:
    """Drop expired sightings; return what is left as landing/takeoff lists.

    hits counts the polls a sighting turned up in. With an account (30 s polling) a runway
    needs 2 of them and expires after ACCOUNT_WINDOW, so a single odd aircraft can't hold
    it active; anonymous polling is too sparse for that and keeps the longer windows.
    A fast ground roll on an end that has no landings counts as a takeoff from it.
    """
    hits = hits if hits is not None else {}
    for key, t in list(seen.items()):
        window = ACCOUNT_WINDOW if account else SEEN_WINDOW if key[0] == "landing" else TAKEOFF_WINDOW
        if now - t > window:
            del seen[key]
            hits.pop(key, None)
    ok = [key for key in seen if not account or hits.get(key, 0) >= 2]
    landing = [end for kind, end in ok if kind == "landing"]
    takeoff = [end for kind, end in ok if kind == "takeoff"]
    takeoff += [end for kind, end in ok if kind == "roll" and end not in landing + takeoff]
    return {"landing": landing, "takeoff": takeoff}
