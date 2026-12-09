"""
DataUpdateCoordinator for Schiphol Runway Monitor.

Data source: dutchplanespotters.nl JSON API
  GET https://www.dutchplanespotters.nl/api/runways/ams?date=YYYY-MM-DD

Response shape:
{
  "times": [
    {
      "from": "2026-06-15T07:10:00+00:00",
      "until": "2026-06-15T08:25:00+00:00",
      "landingRunways":   ["27", "36C"],
      "departingRunways": ["36L"]
    }, ...
  ],
  "peakTimes": [
    {"inbound": "06:50 - 09:50", "outbound": "06:50 - 08:00"},
    ...
  ]
}
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import opensky
from .const import (
    SOURCE_AUTO,
    SOURCE_LVNL,
    SOURCE_OPENSKY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    RUNWAYS,
    STATE_BOTH,
    STATE_INBOUND,
    STATE_NOT_IN_USE,
    STATE_OUTBOUND,
    STATE_NO_PEAK,
    STATE_PEAK_INBOUND,
    STATE_PEAK_OUTBOUND,
    STATE_PEAK_BOTH,
)

_LOGGER = logging.getLogger(__name__)

API_URL = "https://www.dutchplanespotters.nl/api/runways/ams"

# Schiphol schedules and peak windows are published in Dutch local time.
AMS_TZ = ZoneInfo("Europe/Amsterdam")

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; HomeAssistant-SchipholRunwayMonitor/1.14)",
    "Accept": "application/json",
}


class SchipholRunwayCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches Schiphol runway + peak-time data from dutchplanespotters JSON API.

    Falls back to estimating runway use from OpenSky ADS-B data when that feed is empty.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        scan_interval: int,
        opensky_client_id: str = "",
        opensky_client_secret: str = "",
        data_source: str = SOURCE_AUTO,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(minutes=scan_interval),
        )
        self._scan = timedelta(minutes=scan_interval)
        self._data_source = data_source
        self._lvnl_last: datetime | None = None
        self._on_fallback = False
        self._opensky_auth = (opensky_client_id, opensky_client_secret)
        self._opensky_poll = (
            opensky.POLL_ACCOUNT if all(self._opensky_auth) else opensky.POLL_ANONYMOUS
        )
        self._opensky_token: str | None = None
        self._opensky_token_expiry: datetime | None = None
        self._opensky_seen: dict[tuple[str, str], datetime] = {}
        self._opensky_hits: dict[tuple[str, str], int] = {}
        self._last_active: dict[str, datetime] = {}  # runway -> last time seen in use
        self._opensky_last: datetime | None = None
        # Sightings survive restarts, so takeoff runways don't need minutes to reappear.
        self._opensky_store: Store = Store(hass, 1, f"{DOMAIN}_opensky")
        self._opensky_loaded = False

    async def _async_update_data(self) -> dict[str, Any]:
        now = datetime.now(timezone.utc)
        # The API is keyed by the Dutch calendar day, not the UTC one.
        local_day = now.astimezone(AMS_TZ).date()
        date_str = local_day.isoformat()
        await self._load_store()

        # On the fallback we tick at the OpenSky pace, but still ask LVNL only once per scan interval.
        data: dict = {}
        if self._data_source != SOURCE_OPENSKY and not (
            self._on_fallback
            and self._lvnl_last
            and now - self._lvnl_last < self._scan - timedelta(seconds=5)
        ):
            self._lvnl_last = now
            try:
                data = await self._fetch(date_str)
            except Exception as exc:
                if self._data_source == SOURCE_LVNL:  # no fallback: report the failure
                    raise UpdateFailed(f"LVNL fetch failed: {_describe(exc)}") from exc
                _LOGGER.debug("dutchplanespotters fetch failed: %s", _describe(exc))

        # The API answers 200 with empty lists when its upstream (LVNL) has no data;
        # in LVNL-only mode that simply shows every runway as not in use.
        self._on_fallback = self._data_source == SOURCE_OPENSKY or (
            self._data_source == SOURCE_AUTO and not data.get("times")
        )
        self.update_interval = min(self._scan, self._opensky_poll) if self._on_fallback else self._scan
        if self._on_fallback:
            _LOGGER.debug("No LVNL runway data for %s, using OpenSky estimate", date_str)
            result = _build_runway_states(await self._opensky_active(now))
            self._track_last_active(result, now, self._opensky_seen)
            result["_peaks"] = _estimate_peaks(result)
            result["_source"] = "Estimated from ADS-B via OpenSky Network"
            result["_last_fetched"] = now.isoformat()
            return result

        active  = _find_active_slot(data, now)
        peaks   = _parse_peak_times(data, now, local_day)

        _LOGGER.debug(
            "Active slot — landing: %s  departing: %s | peaks: %s",
            active["landing"], active["takeoff"], peaks,
        )

        result = _build_runway_states(active)
        self._track_last_active(result, now)
        result["_peaks"] = peaks
        result["_raw_peak_times"] = data.get("peakTimes", [])
        result["_last_fetched"] = now.isoformat()
        result["_source"] = "LVNL via dutchplanespotters.nl"
        return result

    async def _load_store(self) -> None:
        if self._opensky_loaded:
            return
        self._opensky_loaded = True
        try:
            stored = await self._opensky_store.async_load() or {}
            if isinstance(stored, list):  # v1.9-v1.12: just the sightings
                stored = {"sightings": stored}
            for kind, end, seen_at, *count in stored.get("sightings", []):
                self._opensky_seen[(kind, end)] = datetime.fromisoformat(seen_at)
                self._opensky_hits[(kind, end)] = count[0] if count else 1
            for designator, seen_at in stored.get("last_active", {}).items():
                self._last_active[designator] = datetime.fromisoformat(seen_at)
        except Exception as exc:  # a bad file only costs the head start
            _LOGGER.debug("Ignoring saved runway history: %s", exc)

    def _store_data(self) -> dict:
        return {
            "sightings": [
                [kind, end, t.isoformat(), self._opensky_hits.get((kind, end), 1)]
                for (kind, end), t in self._opensky_seen.items()
            ],
            "last_active": {d: t.isoformat() for d, t in self._last_active.items()},
        }

    def _track_last_active(
        self,
        result: dict[str, Any],
        now: datetime,
        sightings: dict[tuple[str, str], datetime] | None = None,
    ) -> None:
        """Record when each runway was last in use and add it to its state as last_active.

        With OpenSky that is the latest sighting on the runway, with LVNL the current check.
        """
        for designator, meta in RUNWAYS.items():
            if result[designator]["state"] != STATE_NOT_IN_USE:
                headings = {h.upper() for h in meta["headings"]}
                seen = [t for (_, end), t in (sightings or {}).items() if end.upper() in headings]
                last = max(seen, default=now)
                if designator not in self._last_active or last > self._last_active[designator]:
                    self._last_active[designator] = last
            last = self._last_active.get(designator)
            result[designator]["last_active"] = last.isoformat() if last else None
        self._opensky_store.async_delay_save(self._store_data, 30)

    async def _opensky_active(self, now: datetime) -> dict[str, list[str]]:
        account = all(self._opensky_auth)
        # Small slack so a tick that fires a moment early still polls.
        if self._opensky_last is None or now - self._opensky_last >= self._opensky_poll - timedelta(seconds=5):
            session = async_get_clientsession(self.hass)
            try:
                headers = _HEADERS
                if account:
                    if self._opensky_token is None or now >= self._opensky_token_expiry:
                        token, lifetime = await opensky.fetch_token(session, *self._opensky_auth)
                        self._opensky_token = token
                        self._opensky_token_expiry = now + timedelta(seconds=lifetime - 60)
                    headers = {**_HEADERS, "Authorization": f"Bearer {self._opensky_token}"}
                async with session.get(
                    opensky.API_URL, params=opensky.BBOX, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    if resp.status == 401:
                        self._opensky_token = None  # get a fresh token next time
                    if resp.status != 200:
                        raise UpdateFailed(f"OpenSky returned HTTP {resp.status}")
                    states = (await resp.json(content_type=None)).get("states") or []
            except UpdateFailed:
                raise
            except Exception as exc:
                raise UpdateFailed(f"OpenSky fetch failed: {_describe(exc)}") from exc
            self._opensky_last = now
            polled = set()
            for state in states:
                if hit := opensky.classify(state):
                    polled.add(hit)
                    _LOGGER.debug("OpenSky %s %s: %s", hit[0], hit[1], (state[1] or state[0]).strip())
            for hit in polled:  # count polls, not aircraft
                self._opensky_seen[hit] = now
                self._opensky_hits[hit] = self._opensky_hits.get(hit, 0) + 1
        return opensky.active_runways(self._opensky_seen, now, self._opensky_hits, account)

    async def _fetch(self, date_str: str) -> dict:
        url = f"{API_URL}?date={date_str}"
        timeout = aiohttp.ClientTimeout(total=30)
        session = async_get_clientsession(self.hass)
        last_exc: Exception | None = None
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(5 * attempt)
            try:
                async with session.get(url, headers=_HEADERS, timeout=timeout) as resp:
                    if resp.status == 200:
                        return await resp.json(content_type=None)
                    # permanent client error — no point retrying
                    if resp.status < 500 and resp.status != 429:
                        raise UpdateFailed(f"API returned HTTP {resp.status} for {url}")
                    last_exc = Exception(f"HTTP {resp.status}")
            except UpdateFailed:
                raise
            except Exception as exc:
                last_exc = exc
            # Per-attempt failures are expected occasionally; the coordinator
            # logs the final outcome (and the recovery) once, so keep these quiet.
            _LOGGER.debug("Schiphol fetch attempt %d/3 failed: %s", attempt + 1, _describe(last_exc))
        raise UpdateFailed(
            f"All 3 fetch attempts failed; last error: {_describe(last_exc)}"
        ) from last_exc


# ── Pure helpers ──────────────────────────────────────────────────────────────

def _describe(exc: BaseException | None) -> str:
    """Readable error text; some exceptions (e.g. timeouts) have an empty str()."""
    if exc is None:
        return "unknown error"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "request timed out (dutchplanespotters.nl did not respond)"
    msg = str(exc)
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _find_active_slot(data: dict, now: datetime) -> dict[str, list[str]]:
    """Return landing/departing headings for the time slot containing now."""
    slots = data.get("times", [])
    best_past: dict | None = None

    for slot in slots:
        try:
            slot_from  = datetime.fromisoformat(slot["from"])
            slot_until = datetime.fromisoformat(slot["until"])
        except (KeyError, ValueError):
            continue

        if slot_from <= now <= slot_until:
            return {
                "landing": slot.get("landingRunways", []),
                "takeoff": slot.get("departingRunways", []),
            }

        if slot_until < now:
            if best_past is None or slot_until > datetime.fromisoformat(best_past["until"]):
                best_past = slot

    if best_past:
        _LOGGER.debug("No exact slot — using most recent past slot ending %s", best_past["until"])
        return {
            "landing": best_past.get("landingRunways", []),
            "takeoff": best_past.get("departingRunways", []),
        }

    _LOGGER.warning("No matching time slot found for %s", now.isoformat())
    return {"landing": [], "takeoff": []}


def _parse_peak_hhmm(time_str: str, day: date) -> datetime | None:
    """Parse 'HH:MM' (Dutch local time) into an aware datetime on the given day."""
    if not time_str.strip():
        return None
    try:
        return datetime.combine(day, time.fromisoformat(time_str.strip()), tzinfo=AMS_TZ)
    except ValueError:
        return None


def _parse_peak_times(data: dict, now: datetime, day: date) -> dict[str, Any]:
    """
    Parse peakTimes from the API response and return:
      {
        "inbound_peak":  bool,
        "outbound_peak": bool,
        "peak_state":    "no_peak" | "inbound_peak" | "outbound_peak" | "inbound_and_outbound_peak",
        "next_inbound_peak":  "HH:MM - HH:MM" | None,
        "next_outbound_peak": "HH:MM - HH:MM" | None,
        "all_peaks": [{"inbound": "HH:MM - HH:MM", "outbound": "HH:MM - HH:MM"}, ...]
      }
    """
    raw_peaks = data.get("peakTimes", [])
    in_inbound  = False
    in_outbound = False
    # direction -> (start, "HH:MM - HH:MM") of the earliest future window
    upcoming: dict[str, tuple[datetime, str]] = {}

    for pt in raw_peaks:
        for direction in ("inbound", "outbound"):
            val = pt.get(direction, "").strip()
            if not val:
                continue
            parts = val.split(" - ")
            if len(parts) != 2:
                continue
            start_dt = _parse_peak_hhmm(parts[0], day)
            end_dt   = _parse_peak_hhmm(parts[1], day)
            if start_dt is None or end_dt is None:
                continue
            currently_in = start_dt <= now <= end_dt
            if end_dt <= start_dt:
                # Window crosses midnight, e.g. "23:00 - 01:00": it is active
                # from start until midnight, and from midnight until end
                # (the part that started the evening before).
                currently_in = now >= start_dt or now <= end_dt
            is_future    = start_dt > now

            if currently_in:
                if direction == "inbound":
                    in_inbound = True
                else:
                    in_outbound = True
            elif is_future and (direction not in upcoming or start_dt < upcoming[direction][0]):
                upcoming[direction] = (start_dt, val)

    if in_inbound and in_outbound:
        peak_state = STATE_PEAK_BOTH
    elif in_inbound:
        peak_state = STATE_PEAK_INBOUND
    elif in_outbound:
        peak_state = STATE_PEAK_OUTBOUND
    else:
        peak_state = STATE_NO_PEAK

    return {
        "inbound_peak":       in_inbound,
        "outbound_peak":      in_outbound,
        "peak_state":         peak_state,
        "next_inbound_peak":  upcoming.get("inbound", (None, None))[1],
        "next_outbound_peak": upcoming.get("outbound", (None, None))[1],
        "all_peaks":          raw_peaks,
    }


def _estimate_peaks(result: dict[str, Any]) -> dict[str, Any]:
    """Peak state from the runway setup, for OpenSky, which has no peak schedule.

    Schiphol opens a second landing runway for an inbound peak and a second takeoff
    runway for an outbound one. Upcoming windows can't be estimated, so they stay empty.
    """
    def count(*states: str) -> int:
        return sum(1 for d in RUNWAYS if result[d]["state"] in states)

    inbound = count(STATE_INBOUND, STATE_BOTH) >= 2
    outbound = count(STATE_OUTBOUND, STATE_BOTH) >= 2
    return {
        "inbound_peak":       inbound,
        "outbound_peak":      outbound,
        "peak_state":         STATE_PEAK_BOTH if inbound and outbound
                              else STATE_PEAK_INBOUND if inbound
                              else STATE_PEAK_OUTBOUND if outbound
                              else STATE_NO_PEAK,
        "next_inbound_peak":  None,
        "next_outbound_peak": None,
        "all_peaks":          [],
    }


def _build_runway_states(active: dict[str, list[str]]) -> dict[str, Any]:
    """Map active landing/takeoff headings onto runway config."""
    landing_set = {h.upper() for h in active.get("landing", [])}
    takeoff_set = {h.upper() for h in active.get("takeoff", [])}

    result: dict[str, Any] = {
        "_raw_landing": list(landing_set),
        "_raw_takeoff": list(takeoff_set),
    }

    for designator, meta in RUNWAYS.items():
        headings = [h.upper() for h in meta["headings"]]
        landing_heading = next((h for h in headings if h in landing_set), None)
        takeoff_heading = next((h for h in headings if h in takeoff_set), None)

        if landing_heading and takeoff_heading:
            state = STATE_BOTH
        elif landing_heading:
            state = STATE_INBOUND
        elif takeoff_heading:
            state = STATE_OUTBOUND
        else:
            state = STATE_NOT_IN_USE

        result[designator] = {
            "state": state,
            "name": meta["name"],
            "landing_heading": landing_heading,
            "takeoff_heading": takeoff_heading,
        }

    return result
