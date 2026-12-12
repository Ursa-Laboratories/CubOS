# CubOS SiLA service changelog

The service follows semantic versioning. Feature versions follow SiLA 2: a
breaking change to a feature gets a new major feature version served next to
the old one for at least one minor release. Deprecations are listed here at
least one minor release before removal.

## 0.2.0

Added, without changing the three existing features (their Feature Definition
Language files are byte-identical to 0.1.0):

- `RunRecovery/v1`: `ListRuns`, `GetActiveRun`, and a read-only `ObserveRun`.
- `RunData/v1`: quantity contract with UCUM units, run data with an
  execution-time identity snapshot, and artifact size, SHA-256, and media type.
- `ErrorReporting/v1`: persisted structured errors with recovery taxonomy, an
  error catalog, and clock status.
- `ControlSession/v1`: atomic control lease with heartbeat, latched control
  loss, an admin-token-gated force release, and controlled run commands.
- `ApplianceState/v1`: cached readiness, operation, and motion state, the
  state model, and module discovery.
- `InstrumentState/v1`: calibration, qualification, and usage state with
  explicit `unknown` and `stale`.
- `FaultInjection/v1`: deterministic mock-only fault scenarios.

Changed:

- `CubStatus.ActiveRunId` now reports the active CubOS run (it was always
  empty because the API had no run listing).
- Submission provenance now includes `sila_service_version`, the declared caller
  (`authenticated: false`), and `human_in_the_loop: not_reported`.

Requires a CubOS API that serves `GET /api/v1/runs` (this release). Against
an older API, the new recovery and status features report the API as
unavailable, and the v1 features keep working.

Migration: none required for v1 clients. To use control sessions, switch
`ExecuteProtocol`/`CancelRun` to `ControlSession.ExecuteProtocolWithControl`/
`CancelRunWithControl` while holding control.

## 0.1.0

Initial `CubStatus/v1`, `ProtocolExecution/v1`, and `RunResults/v1`.
