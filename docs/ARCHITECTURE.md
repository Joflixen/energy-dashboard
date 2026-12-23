# Architecture

A location has N gateways. Each returns canonical measurements. Only unique, non-overlapping solar generation should be summed. One designated site meter supplies load and grid; never add site-wide CT values from different gateways. A controller is not assumed to be a separate LAN API host. Battery widgets are conditional on observed telemetry, and runtime is unavailable without capacity, SOC and discharge power.

Gateway settings and API keys are managed through the local setup UI and persisted in SQLite. Keys are stored unencrypted and are excluded from API responses. The SQLite volume and its backups require access controls; the application has no login and must not be exposed to untrusted clients.

## Next engineering milestones

1. Test real, sanitised JSON samples from System Controller/gateway and Envoy-S variants; verify units and sign conventions.
2. Identify inverter and gateway serials to prevent double-counting; implement real capability discovery and multiple-battery aggregation.
3. Persist aligned site-level series with timestamp tolerance and a configured timezone, not browser five-minute bucketing.
4. Implement battery depletion forecast with recent consumption, solar trends, reserve and uncertainty bands.
5. Add authentication, local HTTPS and secure token refresh; add connection diagnostics and connector-specific tests.

## Boundaries

Read-only; no battery control, breaker operation, export limiting or remote write API.
