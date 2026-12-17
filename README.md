# Schiphol Runway Monitor

[![HACS Custom][hacs-badge]][hacs-url]
[![GitHub Release][release-badge]][release-url]
[![License: MIT][license-badge]][license-url]

A Home Assistant custom integration that monitors **live runway usage at Amsterdam Airport Schiphol (EHAM)**. It creates one sensor per runway, a combined peak-time sensor, and two boolean sensors for inbound/outbound peaks — updated from LVNL (Luchtverkeersleiding Nederland) runway data shown on the BAS flight tracker (Casper), or estimated from live aircraft positions (OpenSky Network) when Casper has no data.

> 💡 Want a visual runway map on your dashboard? Pair this with the companion **[Schiphol Runway Card](https://github.com/archofthings/ha-schiphol-runway-card)** (installed separately via HACS Frontend).

---

## Features

- **6 runway sensors** — one per Schiphol runway, each with four states: `not_in_use`, `inbound`, `outbound`, `inbound_and_outbound`
- **Directional detail** — each sensor exposes which heading is landing and which is departing
- **Peak time sensors** — a combined state sensor plus two `binary_sensor` entities for inbound and outbound peaks individually
- **Last seen in use** — each runway reports when it was last active (`last_active`), kept across restarts
- **OpenSky fallback** — when Casper has no data, runway use and peaks are estimated from live ADS-B positions; switches back automatically
- **No API key required** — uses the public BAS flight tracker (Casper); an optional free OpenSky account makes the estimate faster and steadier
- **UI configuration** — add it from Settings → Devices & Services; set the poll interval, data source and optional OpenSky account under Configure
- **Fully local automations** — clean, well-named entities designed for simple automations

---

## Data Source

Data is sourced from the **[BAS flight tracker](https://bas.flighttracking.casper.aero/)** (Bewoners Aanspreekpunt Schiphol, run on Casper), whose *Baangebruik* panel shows the current runway use from LVNL (the Dutch air traffic control authority). It has no peak schedule, so peaks are estimated from the runway setup: 2 or more landing runways in use = inbound peak, 2 or more takeoff runways = outbound peak (Schiphol opens an extra runway for each peak). Next-peak times are empty. Until v1.14 the source was dutchplanespotters.nl, which stopped publishing in October 2026.

The integration reads the JSON behind that panel: `https://bas.flighttracking.casper.aero/?/runway/use&icao=EHAM&status[0]=ACTUAL&from=<now in ms>`. This is not an official API and may change.

**Fallback — OpenSky Network.** When Casper has no data, runway use is *estimated* from live aircraft positions via the free [OpenSky Network](https://opensky-network.org) API: a runway counts as in use when an aircraft was seen landing on it or taking off from it recently: within 10 minutes, in at least two polls, with an OpenSky account; within 15 minutes (landings) or 30 minutes (takeoffs) anonymously, where sightings are sparse. Recent sightings are kept across Home Assistant restarts. While on the fallback:
- the `data_source` attribute says `Estimated from ADS-B via OpenSky Network`;
- the peak sensors are estimated from the runway setup, as with Casper;
- OpenSky is called every 4 minutes anonymously (limit: 400 calls/day), or every 30 seconds with a free OpenSky account: create an API client on your OpenSky account page and enter its client ID and secret under *Settings → Devices & services → Schiphol Runway Monitor → Configure*. Home Assistant stores them in its config entry; they never leave your instance except to log in to OpenSky.

The integration switches back to Casper automatically once it returns. To force one source, set *Data source* under *Configure*: **Auto** (default: Casper, OpenSky as fallback), **OpenSky only**, or **Casper (BAS) only** (no estimate; runways show `not_in_use` while Casper has no data).

> ⚠️ **Note:** The data reflects *actual current* runway usage. There is no publicly available source for *future* runway assignments — runway selection depends on real-time wind and traffic conditions.

---

## Entities

> Entity IDs below assume the device name `Schiphol Airport (EHAM)`, so Home Assistant prefixes them with `schiphol_airport_eham_`. Your exact IDs may differ slightly; check **Developer Tools → States**.

### Runway Sensors

One sensor per runway:

| Entity ID | Runway | Name |
|-----------|--------|------|
| `sensor.schiphol_airport_eham_aalsmeerbaan_18l_36r` | 18L/36R | Aalsmeerbaan |
| `sensor.schiphol_airport_eham_buitenveldertbaan_09_27` | 09/27 | Buitenveldertbaan |
| `sensor.schiphol_airport_eham_kaagbaan_06_24` | 06/24 | Kaagbaan |
| `sensor.schiphol_airport_eham_oostbaan_04_22` | 04/22 | Oostbaan |
| `sensor.schiphol_airport_eham_polderbaan_18r_36l` | 18R/36L | Polderbaan |
| `sensor.schiphol_airport_eham_zwanenburgbaan_18c_36c` | 18C/36C | Zwanenburgbaan |

> **Breaking change in v1.12.0:** runway sensors are now named `<Name> (<runway>)`, e.g. *Kaagbaan (06/24)*, so they sort by name instead of all at the top. On update, existing runway entity IDs are renamed automatically (`sensor.schiphol_airport_eham_06_24_kaagbaan` → `sensor.schiphol_airport_eham_kaagbaan_06_24`); this also fixes the swapped 09/27 and 04/22 IDs from v1.6.x and earlier. History is kept, but **update your automations, scripts and dashboards** to the new IDs. Schiphol Runway Card v1.2.0+ finds the new IDs on its own.

#### States

| State | Meaning |
|-------|---------|
| `not_in_use` | Runway is not active |
| `inbound` | Runway is being used for landings |
| `outbound` | Runway is being used for takeoffs |
| `inbound_and_outbound` | Runway is being used for landings and takeoffs at the same time |

#### Attributes

| Attribute | Type | Description |
|-----------|------|-------------|
| `runway` | string | Runway designator, e.g. `"18L/36R"` |
| `name` | string | Dutch runway name, e.g. `"Aalsmeerbaan"` |
| `landing_heading` | string \| null | Active landing heading (e.g. `"18L"`), or `null` if not landing |
| `takeoff_heading` | string \| null | Active takeoff heading (e.g. `"36R"`), or `null` if not departing |
| `last_active` | string \| null | ISO time the runway was last seen in use (latest OpenSky sighting, or the last Casper check that listed it); `null` if never seen. Kept across restarts |
| `all_active_landing` | list | All headings currently used for landings at Schiphol |
| `all_active_takeoff` | list | All headings currently used for takeoffs at Schiphol |
| `data_source` | string | Attribution string |

---

### Peak Time Sensor

`sensor.schiphol_airport_eham_peak_time` — reflects the current peak period. Schiphol runs more runways during peaks (extra landing runways during inbound peaks, extra departure runways during outbound peaks).

#### States

| State | Meaning |
|-------|---------|
| `no_peak` | No peak period active |
| `inbound_peak` | Arrival peak active |
| `outbound_peak` | Departure peak active |
| `inbound_and_outbound_peak` | Both peaks overlap |

#### Attributes

| Attribute | Type | Description |
|-----------|------|-------------|
| `inbound_peak` | bool | `true` if an inbound peak is active now |
| `outbound_peak` | bool | `true` if an outbound peak is active now |
| `next_inbound_peak` | string \| null | Next inbound window, e.g. `"15:20 - 16:50"` |
| `next_outbound_peak` | string \| null | Next outbound window, e.g. `"14:00 - 15:40"` |
| `all_peaks` | list | Full list of the day's peak windows, e.g. `[{"inbound": "07:10 - 09:50", "outbound": "06:50 - 08:00"}, ...]` |
| `last_fetched` | string | ISO timestamp of the last successful data fetch |
| `data_source` | string | Attribution string |

> ℹ️ Neither Casper nor OpenSky publishes a peak schedule: a peak is reported while 2 or more runways are in use for landings (inbound) or takeoffs (outbound). `next_*` attributes are therefore `null` and `all_peaks` is empty (kept for compatibility).

---

### Peak Binary Sensors

Simple booleans, ideal for automations:

| Entity ID | `on` when… |
|-----------|-----------|
| `binary_sensor.schiphol_airport_eham_inbound_peak` | An inbound (landing) peak is active |
| `binary_sensor.schiphol_airport_eham_outbound_peak` | An outbound (departure) peak is active |

**Inbound binary sensor attributes:**

| Attribute | Type | Description |
|-----------|------|-------------|
| `next_inbound_peak` | string \| null | Next upcoming inbound window |
| `all_inbound_peaks` | list | All inbound windows for today |

**Outbound binary sensor attributes:**

| Attribute | Type | Description |
|-----------|------|-------------|
| `next_outbound_peak` | string \| null | Next upcoming outbound window |
| `all_outbound_peaks` | list | All outbound windows for today |

---

## Installation

### Via HACS (Recommended)

1. Open **HACS → Integrations**
2. Click the ⋮ menu → **Custom repositories**
3. Add this repository URL, category **Integration**
4. Search for **Schiphol Runway Monitor** → **Download**
5. **Restart Home Assistant**
6. Go to **Settings → Devices & Services → Add Integration**
7. Search for **Schiphol** and follow the setup wizard

### Manual Installation

1. Download the latest release
2. Copy the `custom_components/schiphol_runways/` folder into your config:
   ```
   /config/custom_components/schiphol_runways/
   ```
3. **Restart Home Assistant**
4. Go to **Settings → Devices & Services → Add Integration** → search **Schiphol**

---

## Configuration

Configured entirely through the UI. During setup (and later via **Configure**):

| Option | Default | Description |
|--------|---------|-------------|
| Poll interval | `5` minutes | How often to check Casper (min 1, max 60). The OpenSky estimate sets its own pace (4 min anonymous, 30 s with an account). |
| Data source *(Configure)* | Auto | **Auto**: Casper, OpenSky estimate as fallback. **OpenSky only**: always the estimate. **Casper (BAS) only**: never the estimate. (Before v1.15 this option was called *LVNL only*; a saved choice carries over.) |
| OpenSky client ID / secret *(Configure)* | empty | Optional [OpenSky](https://opensky-network.org) API client (free account → Account → API client). Checked when you save. Enables 30-second polling and stricter detection (2 sightings needed, 10-minute memory). |

---

## Automation Examples

### Notify when Aalsmeerbaan (18L/36R) starts being used for landings

```yaml
automation:
  - alias: "Schiphol | Aalsmeerbaan inbound started"
    trigger:
      - platform: state
        entity_id: sensor.schiphol_airport_eham_aalsmeerbaan_18l_36r
        to:
          - "inbound"
          - "inbound_and_outbound"
    action:
      - service: notify.mobile_app_your_phone
        data:
          title: "✈️ Aalsmeerbaan active for landings"
          message: >
            Runway 18L/36R is now landing
            (heading {{ state_attr('sensor.schiphol_airport_eham_aalsmeerbaan_18l_36r', 'landing_heading') }}).
```

### Notify when a runway stops being used

```yaml
automation:
  - alias: "Schiphol | Aalsmeerbaan no longer active"
    trigger:
      - platform: state
        entity_id: sensor.schiphol_airport_eham_aalsmeerbaan_18l_36r
        to: "not_in_use"
    action:
      - service: notify.mobile_app_your_phone
        data:
          title: "✅ Aalsmeerbaan no longer active"
          message: "Runway 18L/36R is now out of use."
```

### Notify when an inbound peak starts

```yaml
automation:
  - alias: "Schiphol | Inbound peak started"
    trigger:
      - platform: state
        entity_id: binary_sensor.schiphol_airport_eham_inbound_peak
        to: "on"
    action:
      - service: notify.mobile_app_your_phone
        data:
          title: "🛬 Schiphol inbound peak"
          message: "Arrival peak active — expect extra landing runways in use."
```

### Watch several runways at once

```yaml
automation:
  - alias: "Schiphol | Watched runway became active"
    trigger:
      - platform: state
        entity_id:
          - sensor.schiphol_airport_eham_aalsmeerbaan_18l_36r
          - sensor.schiphol_airport_eham_oostbaan_04_22
          - sensor.schiphol_airport_eham_buitenveldertbaan_09_27
        from: "not_in_use"
    action:
      - service: notify.mobile_app_your_phone
        data:
          title: "✈️ Runway active: {{ state_attr(trigger.entity_id, 'runway') }}"
          message: >
            {{ state_attr(trigger.entity_id, 'name') }} is now
            {% if trigger.to_state.state == 'inbound' %}landing
            {% elif trigger.to_state.state == 'outbound' %}departing
            {% else %}landing and departing{% endif %}.
```

---

## About Schiphol Runways

Schiphol has six runways. Which are active depends on wind, traffic volume, noise rules, and maintenance.

| Runway | Name | Notes |
|--------|------|-------|
| 18R/36L | Polderbaan | Preferred primary; routes over least-populated areas |
| 06/24 | Kaagbaan | Preferred secondary; NE-SW diagonal |
| 18C/36C | Zwanenburgbaan | Central N-S runway |
| 18L/36R | Aalsmeerbaan | SW of the airport |
| 09/27 | Buitenveldertbaan | E-W runway; used mainly during peaks |
| 04/22 | Oostbaan | Shortest; used selectively, mainly GA |

Quiet periods: 1 landing + 1 departure runway. Inbound peaks: 2 landing + 1 departure. Outbound peaks: 1 landing + 2 departure. Overlapping peaks: up to 2 + 2.

---

## Companion Dashboard Card

For a live visual runway map with airplane sprites and peak indicators, install the separate **[Schiphol Runway Card](https://github.com/archofthings/ha-schiphol-runway-card)** via **HACS → Frontend**. (HACS requires integrations and frontend cards to live in separate repositories, so they're distributed separately.)

---

## Troubleshooting

**All sensors show `not_in_use` or `unavailable`**
- Check **Settings → System → Logs**, filter `schiphol_runways`
- Look at the `data_source` attribute: Casper or the OpenSky estimate
- Verify Home Assistant can reach `bas.flighttracking.casper.aero` and `opensky-network.org` (firewall/DNS)
- Open the *Baangebruik* panel on https://bas.flighttracking.casper.aero/ to confirm the source has data
- With *Casper (BAS) only* there is no estimate: runways show `not_in_use` while Casper has no data

**The OpenSky estimate shows a runway that isn't in use**
- It is an estimate from aircraft positions; a single odd flight can show up briefly (with an account a runway needs 2 sightings)
- Turn on **Enable debug logging** for the integration: each sighting is logged with the flight's callsign, e.g. `OpenSky takeoff 24: KLM1629`
- Please open an issue with those log lines

**Binary sensors not triggering automations**
- Use `to: "on"` / `to: "off"` (not `"true"`/`"false"`)
- Confirm the entities exist in **Developer Tools → States**

**Icon not showing on the integration page**
- Requires Home Assistant 2026.3+ for inline brand icons
- The icon ships at `custom_components/schiphol_runways/brand/icon.png`

---

## Contributing

Issues and pull requests welcome. When reporting a bug, please include your Home Assistant version, the integration version, and relevant log lines (filter `schiphol_runways`).

---

## License

MIT — see [LICENSE](LICENSE).

Data sourced from the [BAS flight tracker](https://bas.flighttracking.casper.aero/), which shows [LVNL](https://www.lvnl.nl/) runway use, and estimated from [The OpenSky Network](https://opensky-network.org) ADS-B data. This project is not affiliated with LVNL, OpenSky or Amsterdam Airport Schiphol.

[hacs-badge]: https://img.shields.io/badge/HACS-Custom-41BDF5.svg
[hacs-url]: https://hacs.xyz
[release-badge]: https://img.shields.io/github/v/release/archofthings/ha-schiphol-runway-monitor
[release-url]: https://github.com/archofthings/ha-schiphol-runway-monitor/releases
[license-badge]: https://img.shields.io/badge/License-MIT-yellow.svg
[license-url]: https://github.com/archofthings/ha-schiphol-runway-monitor/blob/main/LICENSE
