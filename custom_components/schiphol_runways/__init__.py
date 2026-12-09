"""Schiphol Runway Monitor — Home Assistant custom integration."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

from .const import (
    CONF_DATA_SOURCE,
    CONF_OPENSKY_CLIENT_ID,
    CONF_OPENSKY_CLIENT_SECRET,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    RUNWAYS,
    SOURCE_AUTO,
    runway_entity_name,
)
from .coordinator import SchipholRunwayCoordinator

_LOGGER = logging.getLogger(__name__)
PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Schiphol Runway Monitor from a config entry."""
    scan_interval = entry.options.get("scan_interval", DEFAULT_SCAN_INTERVAL)
    coordinator = SchipholRunwayCoordinator(
        hass,
        scan_interval,
        entry.options.get(CONF_OPENSKY_CLIENT_ID, ""),
        entry.options.get(CONF_OPENSKY_CLIENT_SECRET, ""),
        entry.options.get(CONF_DATA_SOURCE, SOURCE_AUTO),
    )

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception as exc:
        raise ConfigEntryNotReady(f"Unable to fetch Schiphol runway data: {exc}") from exc

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """1.1 -> 1.2: rename runway sensors from <designator>_<name> to <name>_<designator>."""
    if entry.version > 1:
        return False  # downgrade from a future version
    if entry.minor_version < 2:
        registry = er.async_get(hass)
        for designator, meta in RUNWAYS.items():
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{DOMAIN}_{designator}")
            new_id = f"sensor.schiphol_airport_eham_{slugify(runway_entity_name(designator, meta))}"
            if entity_id and entity_id != new_id and not registry.async_get(new_id):
                _LOGGER.info("Renaming %s to %s", entity_id, new_id)
                registry.async_update_entity(entity_id, new_entity_id=new_id)
        hass.config_entries.async_update_entry(entry, minor_version=2)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when options change."""
    await hass.config_entries.async_reload(entry.entry_id)
