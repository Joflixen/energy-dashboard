# Enphase Energy Dashboard

A Python/FastAPI dashboard for monitoring Enphase energy flows, history, batteries, and gateway data. It stores samples and settings in SQLite and supports multiple gateway connections. System Controller installations connect through their IQ Gateway interface, which may be integrated or separate depending on model.

![Energy dashboard showing example readings](docs/dashboard-screenshot.png)

## Start

1. Run `docker compose up --build -d`.
2. Open `http://127.0.0.1:8000` on the Docker host, or `http://<host-lan-ip>:8000` from another device on a trusted network. Windows Firewall must allow inbound TCP port 8000 on that network.
3. Open **Settings** using the top-right cog, choose **Add controller**, then enter the controller's IP address and local Enphase API token. The dialog links to Enphase's instructions for requesting a token with the gateway's serial number. Tick **Consumption** on only one controller; ticking it on another replaces the previous selection. Additional Envoy solar can be combined without summing overlapping consumption.
4. The settings page lists each controller's name, type and address, with an **Edit** button. The edit dialog shows the saved API token and has **Save** and **Delete** buttons; leave the token unchanged or blank to retain it. Changing the Gateway ID renames the controller and keeps its recorded history. The same page has separate display settings, saved as soon as they are changed, for the Live Energy panel (phase-scale rounding of 0.2, 0.5 or 1 kW) and the Energy History and statistics panels (recorded-statistics range, chart auto-switch and timer, smoothing). Changes take effect without restarting. **Back to dashboard** returns to the panels.

API tokens are stored **unencrypted** in the persistent `energy_data` Docker volume and can be retrieved through the setup API and are shown in the controller edit dialog. Anyone with dashboard access can read them. Restrict access to the volume and its backups. The dashboard has no login and runs over HTTP; Compose publishes it on all host interfaces. **Do not expose it to the internet or untrusted clients.** Limit access with your firewall, or bind to `127.0.0.1:8000:8080` in Compose to restrict it to the host. Local Enphase tokens may need online generation/renewal. Enable TLS verification when the gateway certificate is trusted.

Existing `.env` and `config.yaml` gateway credentials are not imported or used. Add controllers again in setup. Remove old credential files securely when no longer needed; do not commit them. Existing sample history in the Docker volume is retained.

Gateway and API errors appear in the dashboard. If the page itself does not load, check `docker compose ps` and `docker compose logs dashboard`.

The dashboard targets a 16:9 display and scales to the browser window: Live Energy and Energy History share the upper two-thirds, and Energy summary fills the lower third without an internal scrollbar. Summary content scales down if necessary to fit. In portrait windows, tabs switch between Live Energy, History and Summary without scrolling the dashboard. The latest update time appears in the top rail; the settings page shrinks to fit instead of scrolling; unusually long notices remain scrollable.

Optional non-credential settings (`site`, `poll_seconds`, and `battery`) can be supplied using a YAML file like `config.example.yaml`. To use one in Docker, mount it read-only and set `CONFIG_PATH` to its container path in a Compose override. Gateway entries in this file are ignored.

## What is implemented

- A common gateway adapter supports IQ Gateway and Envoy-S connections; `system_controller` maps to the associated gateway endpoint.
- Read-only `/ivp/livedata/status` with production fallbacks.
- Canonical solar, consumption, grid, battery power/SOC fields; unknown stays `null`.
- The import tariff is read from the site gateway (`/admin/lib/tariff`, read-only) and applied in the configured timezone (by default the viewing browser's). Live Energy shows the current rate, the history chart labels each rate period and marks rate changes with a vertical line, and **Energy costs** shows today, the last seven days and the current billing cycle: the value of solar produced and of home consumption at the import rate in force at the time, import cost, feed-in credit and net cost (import cost less credit). The feed-in rate comes from the gateway; if it supplies none (or zero), the rate set under **Settings → Billing cycle** is used. All figures are estimates from recorded readings, so gaps in recording are not included.
- Live Energy shows grid import/export and a combined battery around home consumption. The profile (Self-Consumption, Savings or Full Backup) comes from the site gateway's `/admin/lib/tariff`, and the Energy summary shows the grid profile from `/ivp/sc/status`; either is left unavailable if the gateway does not supply it. Small signed grid readings are shown without a deadband; they do not establish whether an export is intentional.
- Live Energy displays one to three phase indicators according to the site meter's reported phase count, with live Home load for each phase. Their shared scale is the highest per-phase average over the last five minutes, rounded up to a configurable increment of 0.2, 0.5 or 1 kW (1 kW by default; larger values saved by earlier versions become 1 kW). The minimum scale is one increment. A kW axis to the left of the bars marks zero, intermediate values and the top of the scale. Bars cap at the scale when live readings exceed it; their numeric values remain visible. Unavailable or negative readings are not treated as consumption.
- Energy summary groups live and 24-hour peak phase loads, solar sources, energy totals, grid electrical measurements, recorded statistics, and equipment communication status. The Gateway data link opens the summary API response, including allowlisted measurements and statuses in their native gateway format; device identifiers, credentials and unknown fields are excluded from those gateway measurements. Grid phase labels are the gateway's own labels and are not assumed to map to Home phase labels.
- The green combined battery meter shows aggregate live SOC and estimated stored energy, calculated from each reported battery's capacity and SOC. Below the meter is the estimated time until full while charging, or until the reserve level while discharging, based on the present combined battery power and reported capacity. Individual indicators use the gateway's inventory SOC and LED states (charging, discharging, idle, or other). Inventory is requested at most once a minute, but gateway reports may be older; hover over an individual indicator to see its report time. Missing or disconnected battery readings are not estimated.
- Animated arrows and wattage labels show estimated device-to-device routes using live power totals, not individually measured transfers. Solar and battery discharge are allocated to home consumption before grid import, then surplus solar is allocated to battery charging and export. Only positive estimated flows are shown; paths are suppressed when readings are missing, substantially unbalanced, or inconsistent with the indicated direction. Reduced-motion preferences are respected.
- Solar generation summed across configured distinct sources; consumption and grid from designated site meter only.
- Battery UI hidden when no battery telemetry; instantaneous time-to-full or time-to-reserve estimate when capacity, SOC and battery power are available.
- Live storage power is positive when discharging and negative when charging, matching the gateway's live meter convention.
- SQLite samples, chart, `/api/live`, `/api/history`, `/api/health`, Docker healthcheck, GitHub Actions test workflow.

## Gateway data and history

The local API exposes gateway data on demand at `/api/gateways/{id}/data/{resource}`. Available resources are `system`, `devices`, `inventory`, `meters`, `readings`, `production`, `energy`, `inverters`, `live`, `consumption`, and `grid`. The `system` response is a JSON summary parsed from gateway XML; the other resources return gateway JSON. **These direct resource endpoints can include device identifiers and other sensitive information** and are not filtered like the Energy summary's gateway measurements. `/api/batteries` supplies normalized individual inventory readings and estimated total stored energy without device serial numbers. Unsupported endpoints and authentication failures are reported rather than silently ignored. Some resources require particular equipment or firmware.

Times are shown in the viewing device's timezone by default. **Settings → Region & time** can instead fix a region/timezone for every viewer; it applies to the history chart (including the midnight boundaries of **Daily**), update times and tariff periods. **Auto daylight savings** (on by default) follows the zone's daylight saving changes; turning it off keeps the zone's standard time all year.

Live readings refresh every ten seconds by default while a dashboard is visible, and every 25 seconds otherwise. To spare the gateway, the app keeps one connection per gateway, sends one request at a time, only requests what the dashboard displays, shares cached results between browser tabs (batteries one minute; energy and grid measurements five minutes; tariff 15 minutes; battery capacity one hour; grid profile one day) and backs off for up to two minutes when a gateway stops responding. `/api/health` reports `gateway_requests`, the number sent to each gateway endpoint since startup. Per-phase readings are saved separately for the selected site meter. The phase scale uses available samples from the past five minutes, falling back to the current valid reading for a phase without samples; per-phase peaks use raw samples from the past 24 hours plus the current valid reading. Existing samples cannot be backfilled with phase data, so the scale and peaks use the history available since phase recording began. `/api/live` exposes the current phase values, peaks and scale as `phase_load_w`, `phase_peak_w` and `phase_scale_w`, respectively, in watts.

The chart refreshes every minute using locally stored readings, with 30-second averages for the most recent five minutes and five-minute averages for older data. **Live** shows the last four hours on a logarithmic time axis; **Daily** shows today from local midnight to midnight, with hourly labels reduced as needed to fit. Switching views uses a logarithmic eased slide and respects reduced-motion preferences. While the battery is discharging, **Daily** also projects its charge as a dotted line, from now until the reserve level or midnight, assuming the battery alone supplies the average home consumption of the last five minutes (solar is not subtracted). While it is charging, the dotted line runs towards 100% (or midnight) at the average solar output less home consumption over the last 15 minutes or, when importing from the grid, at the present charging rate. Automatic switching is disabled by default; when enabled, its default interval is ten seconds. Display settings persist in the database, including existing saved intervals and the selected recorded-statistics range of one hour to seven days. The **Auto-switch** button on the chart turns that same automatic switching on or off. Smoothing is an optional display setting (off by default): it applies a short weighted moving average and curved lines to the plotted data, keeps the first and latest readings of each unbroken run exact, and does not change recorded statistics. The power axis always labels 0kW, with its limits rounded outwards to the next 0.2kW, including negative values when the grid exports. The right-hand battery axis is always 0–100%, with a faint dotted line at the battery reserve level reported by the gateway (`backup_soc`), falling back to `battery.reserve_percent` (default 10%); runtime-to-reserve uses the same level. Battery charge is plotted when available, using the same battery gateway as the live display; without a live battery, historical charge is shown only when its source is unambiguous. A fresh live reading is plotted at the current time. Missing intervals remain gaps; load and grid use only the configured site meter. The supplied gateway documentation describes current values and cumulative daily, seven-day and lifetime energy totals, not timestamped historical power intervals. Those totals cannot reliably backfill the chart.

Energy totals and additional gateway measurements refresh every five minutes. Production and consumption include today and seven-day gateway totals, plus the current billing cycle. **Settings → Billing cycle** sets its length (monthly, two monthly or quarterly) and a start day and month; a start day past the end of a month uses that month's last day. The gateway supplies no billing totals, so the cycle's production, consumption, import cost and feed-in credit come from recorded readings only (`/api/billing`); imported and exported values are cumulative net-meter counters. Stored energy is an estimate, not necessarily usable energy: the summary uses reported site battery capacity and aggregate SOC, while Live Energy uses individual inventory capacity and SOC, so the estimates can differ. Some values require a site meter and supported gateway endpoints; unavailable values are shown as missing. `/api/energy-summary` provides energy totals in watt-hours, electrical measurements, equipment status, filtered gateway fields, and endpoint errors.

The summary panel also shows solar sources and recorded peak solar, home, import and export power, plus the battery charge range for the selected statistics period. These statistics use recorded interval averages, not instantaneous peaks, and exclude missing readings.

## Important limitations

This is **scaffolding**, not field-validated integration. Enphase JSON keys, power units, battery capacity and sign conventions vary by model/firmware; capture sanitised gateway responses to validate adapters. Battery runtime is a simple current-load estimate, **not a predictive model**. Individual batteries are shown from the selected battery gateway, but aggregation across multiple battery gateways, device serial deduplication, aligned site-history aggregation, token renewal and automatic capability discovery remain future work. Five-minute chart averages are provisional and may not align readings across gateways. Do not rely on them for billing or energy accounting.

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
