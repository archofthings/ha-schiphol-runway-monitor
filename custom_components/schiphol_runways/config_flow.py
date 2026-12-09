"""Config flow for Schiphol Runway Monitor."""
from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import opensky
from .const import (
    CONF_DATA_SOURCE,
    CONF_OPENSKY_CLIENT_ID,
    CONF_OPENSKY_CLIENT_SECRET,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SOURCE_AUTO,
    SOURCE_LVNL,
    SOURCE_OPENSKY,
)


class SchipholRunwaysConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the initial setup UI (Settings → Integrations → Add)."""

    VERSION = 1
    MINOR_VERSION = 2  # 1.2: runway entity IDs renamed to <name>_<designator>

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        # Only allow one instance of this integration
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is not None:
            return self.async_create_entry(
                title="Schiphol Runway Monitor",
                data={},
                options={"scan_interval": user_input.get("scan_interval", DEFAULT_SCAN_INTERVAL)},
            )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Optional("scan_interval", default=DEFAULT_SCAN_INTERVAL): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=60)
                    ),
                }
            ),
            description_placeholders={
                "url": "https://www.lvnl.nl/omgeving/actueel-baangebruik-schiphol"
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> OptionsFlow:
        return OptionsFlow(config_entry)


class OptionsFlow(config_entries.OptionsFlow):
    """Options flow: poll interval and optional OpenSky API client."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        current = user_input or self._config_entry.options
        if user_input is not None:
            client_id = user_input.get(CONF_OPENSKY_CLIENT_ID, "").strip()
            secret = user_input.get(CONF_OPENSKY_CLIENT_SECRET, "").strip()
            user_input = {**user_input, CONF_OPENSKY_CLIENT_ID: client_id, CONF_OPENSKY_CLIENT_SECRET: secret}
            if bool(client_id) != bool(secret):
                errors["base"] = "opensky_incomplete"
            elif client_id:
                try:
                    await opensky.fetch_token(async_get_clientsession(self.hass), client_id, secret)
                except aiohttp.ClientResponseError as exc:
                    errors["base"] = "opensky_invalid_auth" if exc.status in (400, 401) else "opensky_cannot_connect"
                except Exception:  # timeouts, DNS, ...
                    errors["base"] = "opensky_cannot_connect"
            if not errors:
                return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "scan_interval",
                        default=current.get("scan_interval", DEFAULT_SCAN_INTERVAL),
                    ): vol.All(vol.Coerce(int), vol.Range(min=1, max=60)),
                    vol.Optional(
                        CONF_DATA_SOURCE, default=current.get(CONF_DATA_SOURCE, SOURCE_AUTO)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[SOURCE_AUTO, SOURCE_OPENSKY, SOURCE_LVNL],
                            mode=SelectSelectorMode.LIST,
                            translation_key=CONF_DATA_SOURCE,
                        )
                    ),
                    vol.Optional(
                        CONF_OPENSKY_CLIENT_ID,
                        description={"suggested_value": current.get(CONF_OPENSKY_CLIENT_ID, "")},
                    ): str,
                    vol.Optional(
                        CONF_OPENSKY_CLIENT_SECRET,
                        description={"suggested_value": current.get(CONF_OPENSKY_CLIENT_SECRET, "")},
                    ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
                }
            ),
            errors=errors,
        )
