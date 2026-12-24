# Enphase Energy Dashboard

Initial read-only Docker scaffold: Python/FastAPI, responsive energy-flow dashboard, today's chart, SQLite, and multiple Enphase gateway connectors. System Controller installations connect through their IQ Gateway interface, which may be integrated or separate depending on model.

## Start

1. Run `docker compose up --build -d`.
2. Open `http://127.0.0.1:8000` on the Docker host, or `http://<host-lan-ip>:8000` from another device on a trusted network. Windows Firewall must allow inbound TCP port 8000 on that network.
3. Open **Controller settings** using the top-right cog, then add each controller's IP address and local Enphase API key. Select only one gateway for site-wide consumption/grid; adding another site meter replaces the previous selection. Additional Envoy solar can be combined without summing overlapping consumption.
4. Edit or remove controllers in setup. When editing, leave the API key blank to retain the stored key. Configure the recorded-statistics range and optional chart switching there as well. Changes take effect without restarting.

API keys are stored **unencrypted** in the persistent `energy_data` Docker volume and are not returned by the setup API. Restrict access to the volume and its backups. The dashboard has no login and runs over HTTP; Compose publishes it on all host interfaces. **Do not expose it to the internet or untrusted clients.** Limit access with your firewall, or bind to `127.0.0.1:8000:8080` in Compose to restrict it to the host. Local Enphase tokens may need online generation/renewal. Enable TLS verification when the gateway certificate is trusted.

Existing `.env` and `config.yaml` gateway credentials are not imported or used. Add controllers again in setup. Remove old credential files securely when no longer needed; do not commit them. Existing sample history in the Docker volume is retained.

Gateway and API errors appear in the dashboard. If the page itself does not load, check `docker compose ps` and `docker compose logs dashboard`.

The dashboard targets a 16:9 display and scales to the browser window: the flow and chart share the upper two-thirds, and the summary fills the lower third without an internal scrollbar. In portrait windows, tabs switch between the flow, chart and summary without scrolling the dashboard. The latest update time appears in the top rail; the settings dialog and unusually long notices remain scrollable.

Optional non-credential settings (`site`, `poll_seconds`, and `battery`) can be supplied using a YAML file like `config.example.yaml`. To use one in Docker, mount it read-only and set `CONFIG_PATH` to its container path in a Compose override. Gateway entries in this file are ignored.

## What is implemented

- Separate IQ Gateway / Envoy-S connector classes through a common gateway adapter; `system_controller` maps to the associated gateway endpoint.
- Read-only `/ivp/livedata/status` with production fallbacks.
- Canonical solar, consumption, grid, battery power/SOC fields; unknown stays `null`.
- Live Energy shows grid import/export and a combined battery around home consumption. The profile is marked unavailable because it is not supplied by the live data. Small signed grid readings are shown without a deadband; they do not establish whether an export is intentional.
- Phase indicators use the site meter's reported phase count and live per-phase Home load. Their shared scale is the largest recorded phase load in the last 24 hours, rounded up to a configurable whole-kW increment (2 kW by default, configurable from 1 to 1000 kW in display settings). The minimum scale is one increment. Phase history starts accumulating when this feature is installed; unavailable or negative readings are not treated as consumption.
- Energy summary groups phase loads, energy totals, grid measurements, and recorded statistics. Phase peaks use available raw readings from the last 24 hours. The Gateway data link opens allowlisted measurements and statuses in their native API format; device identifiers, credentials and unknown fields are excluded. Grid phase labels are the gateway's own labels and are not assumed to map to Home phase labels.
- The green combined battery meter shows aggregate live SOC and estimated stored energy, calculated from each reported battery's capacity and SOC. Individual indicators use the gateway's inventory SOC and LED states (charging, discharging, idle, or other). Inventory is requested every 10 seconds, but gateway reports may be older; hover over an individual indicator to see its report time. Missing or disconnected battery readings are not estimated.
- Animated arrows and wattage labels show estimated device-to-device routes using live power totals, not individually measured transfers. Solar and battery discharge are allocated to home consumption before grid import, then surplus solar is allocated to battery charging and export. Only positive estimated flows are shown; paths are suppressed when readings are missing, substantially unbalanced, or inconsistent with the indicated direction. Reduced-motion preferences are respected.
- Solar generation summed across configured distinct sources; consumption and grid from designated site meter only.
- Battery UI hidden when no battery telemetry; optional instantaneous runtime-to-reserve estimate if capacity, SOC and discharge power are available.
- Live storage power is positive when discharging and negative when charging, matching the gateway's live meter convention.
- SQLite samples, chart, `/api/live`, `/api/history`, `/api/health`, Docker healthcheck, GitHub Actions test workflow.

## Gateway data and history

The local API exposes gateway data on demand at `/api/gateways/{id}/data/{resource}`. Available resources are `system`, `devices`, `inventory`, `meters`, `readings`, `production`, `energy`, `inverters`, `live`, `consumption`, and `grid`. The system response is an XML summary; the other resources return the gateway's JSON data. `/api/batteries` supplies normalized individual inventory readings and estimated total stored energy without device serial numbers. Unsupported endpoints and authentication failures are reported rather than silently ignored. Some resources require particular equipment or firmware.

The chart refreshes every minute using locally stored readings, with 30-second averages for the most recent five minutes and five-minute averages for older data. **Live** shows the last four hours on a logarithmic time axis; **Daily** shows today from local midnight to midnight, with hourly labels reduced as needed to fit. Switching views uses a logarithmic eased slide and respects reduced-motion preferences. Settings can enable automatic sliding between these views (ten seconds by default; existing saved intervals are retained) and select a recorded-statistics range from one hour to seven days. The power axis includes zero and scales to the values plotted, including negative values when the grid exports. Battery charge is shown when available on a separate 0–100% right-hand axis, using the same battery gateway as the live display; without a live battery, historical charge is shown only when its source is unambiguous. A fresh live reading is plotted at the current time. Missing intervals remain gaps; load and grid use only the configured site meter. The supplied gateway documentation describes current values and cumulative daily, seven-day and lifetime energy totals, not timestamped historical power intervals. Those totals cannot reliably backfill the chart.

Energy totals refresh every five minutes: production and consumption are today's gateway totals, while imported and exported are cumulative net-meter counters. Stored energy is an estimate based on reported battery capacity and state of charge, not necessarily usable energy. Some totals require a site meter and supported gateway endpoints; unavailable values are shown as missing. `/api/energy-summary` provides these values in watt-hours and lists endpoint errors.

The summary panel also shows solar sources and recorded peak solar, home, import and export power, plus the battery charge range for the selected statistics period. These statistics use recorded interval averages, not instantaneous peaks, and exclude missing readings.

## Important limitations

This is **scaffolding**, not field-validated integration. Enphase JSON keys, power units, battery capacity and sign conventions vary by model/firmware; capture sanitised gateway responses to validate adapters. Battery runtime is a simple current-load estimate, **not a predictive model**. Multiple batteries, device serial deduplication, aligned site-history aggregation, token renewal and automatic capability discovery are future work. Five-minute chart averages are provisional and may not align readings across gateways. Do not rely on them for billing or energy accounting.

## Tests

`python -m pip install -e '.[test]'`

`pytest -q`

## Layout

- `app/core.py`: adapters, normalisation, aggregation
- `app/main.py`: API, SQLite and polling
- `app/static/`: responsive UI
- `tests/`: unit tests
- `docs/ARCHITECTURE.md`: design decisions and next steps

## References

- https://enphase.com/en-au/media/10291
- https://enphase.com/en-au/installers/communication/iq-gateway

MIT licence. See `LICENSE`.
