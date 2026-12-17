"""
DataUpdateCoordinator for Schiphol Runway Monitor.

Data source: BAS flight tracker (Casper), which shows LVNL runway use
  GET https://bas.flighttracking.casper.aero/?/runway/use&from=<ms>&icao=EHAM&status[0]=ACTUAL

Response: a list of periods, the current one last, e.g.
  [{"t_start": 1797494638000, "t_end": 1797497374000, "status": "ACTUAL",
    "landing_1": "18R", "takeoff_1": 24, "takeoff_2": "18L", ...}]
Runways come as text or as a number (24), and `from` is required (empty answer without it).
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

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

API_URL = "https://bas.flighttracking.casper.aero/?/runway/use&icao=EHAM&status[0]=ACTUAL&from="

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; HomeAssistant-SchipholRunwayMonitor/1.15)",
    "Accept": "application/json",
}


class SchipholRunwayCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches Schiphol runway use from the BAS Casper flight tracker.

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
        await self._load_store()

        # On the fallback we tick at the OpenSky pace, but still ask Casper only once per scan interval.
        active: dict[str, list[str]] = {"landing": [], "takeoff": []}
        if self._data_source != SOURCE_OPENSKY and not (
            self._on_fallback
            and self._lvnl_last
            and now - self._lvnl_last < self._scan - timedelta(seconds=5)
        ):
            self._lvnl_last = now
            try:
                active = _casper_active(await self._fetch(now), now)
            except Exception as exc:
                if self._data_source == SOURCE_LVNL:  # no fallback: report the failure
                    raise UpdateFailed(f"Casper fetch failed: {_describe(exc)}") from exc
                _LOGGER.debug("Casper fetch failed: %s", _describe(exc))

        # Casper answers with an empty body when it has no runway use;
        # in LVNL-only mode that simply shows every runway as not in use.
        self._on_fallback = self._data_source == SOURCE_OPENSKY or (
            self._data_source == SOURCE_AUTO and not (active["landing"] or active["takeoff"])
        )
        self.update_interval = min(self._scan, self._opensky_poll) if self._on_fallback else self._scan
        if self._on_fallback:
            _LOGGER.debug("No Casper runway data, using OpenSky estimate")
            active = await self._opensky_active(now)
            source = "Estimated from ADS-B via OpenSky Network"
        else:
            _LOGGER.debug("Casper — landing: %s  departing: %s", active["landing"], active["takeoff"])
            source = "LVNL via BAS flight tracker (Casper)"

        result = _build_runway_states(active)
        self._track_last_active(result, now, self._opensky_seen if self._on_fallback else None)
        # Neither source publishes a peak schedule: estimate it from the runway setup.
        result["_peaks"] = _estimate_peaks(result)
        result["_source"] = source
        result["_last_fetched"] = now.isoformat()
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

    async def _fetch(self, now: datetime) -> list:
        url = f"{API_URL}{int(now.timestamp() * 1000)}"
        timeout = aiohttp.ClientTimeout(total=30)
        session = async_get_clientsession(self.hass)
        last_exc: Exception | None = None
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(5 * attempt)
            try:
                async with session.get(url, headers=_HEADERS, timeout=timeout) as resp:
                    if resp.status == 200:
                        # no runway use -> empty body instead of []
                        return json.loads(await resp.text() or "[]")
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
        return "request timed out (Casper did not respond)"
    msg = str(exc)
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _casper_active(periods: list, now: datetime) -> dict[str, list[str]]:
    """Landing/takeoff runways of the Casper period containing now, else the latest one."""
    if not isinstance(periods, list) or not periods:
        return {"landing": [], "takeoff": []}
    now_ms = now.timestamp() * 1000
    period = next(
        (p for p in periods if p.get("t_start", 0) <= now_ms <= p.get("t_end", 0)),
        max(periods, key=lambda p: p.get("t_end", 0)),
    )
    # a number like 6 must become "06"
    pick = lambda prefix: [str(v).zfill(2) for k, v in period.items() if k.startswith(prefix) and v]
    return {"landing": pick("landing_"), "takeoff": pick("takeoff_")}


def _estimate_peaks(result: dict[str, Any]) -> dict[str, Any]:
    """Peak state from the runway setup; neither Casper nor OpenSky has a peak schedule.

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
