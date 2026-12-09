"""Constants for Schiphol Runway Monitor integration."""

DOMAIN = "schiphol_runways"
DEFAULT_SCAN_INTERVAL = 5  # minutes
CONF_OPENSKY_CLIENT_ID = "opensky_client_id"
CONF_OPENSKY_CLIENT_SECRET = "opensky_client_secret"
CONF_DATA_SOURCE = "data_source"
SOURCE_AUTO, SOURCE_LVNL, SOURCE_OPENSKY = "auto", "lvnl", "opensky"

# Runway sensor states
STATE_NOT_IN_USE = "not_in_use"
STATE_INBOUND    = "inbound"
STATE_OUTBOUND   = "outbound"
STATE_BOTH       = "inbound_and_outbound"

# Combined peak sensor state (kept for the combined sensor)
STATE_PEAK_INBOUND  = "inbound_peak"
STATE_PEAK_OUTBOUND = "outbound_peak"
STATE_PEAK_BOTH     = "inbound_and_outbound_peak"
STATE_NO_PEAK       = "no_peak"

# All Schiphol runways.
# "headings" lists all possible designators for that physical runway strip.
# "bearing" is the magnetic bearing of the lower-number end (for SVG drawing).
RUNWAYS: dict[str, dict] = {
    "06/24":   {"name": "Kaagbaan",         "headings": ["06", "24"],             "bearing": 58},
    "09/27":   {"name": "Buitenveldertbaan", "headings": ["09", "27"],             "bearing": 87},
    "18C/36C": {"name": "Zwanenburgbaan",    "headings": ["18C", "36C", "18", "36"], "bearing": 183},
    "18L/36R": {"name": "Aalsmeerbaan",      "headings": ["18L", "36R"],           "bearing": 183},
    "18R/36L": {"name": "Polderbaan",        "headings": ["18R", "36L"],           "bearing": 183},
    "04/22":   {"name": "Oostbaan",          "headings": ["04", "22"],             "bearing": 41},
}


def runway_entity_name(designator: str, meta: dict) -> str:
    """Entity name of a runway sensor, e.g. "Kaagbaan (06/24)" -> ..._kaagbaan_06_24."""
    return f"{meta['name']} ({designator})"
