# Control CubOS through SiLA 2

The optional `services/sila/` package exposes the Cub appliance as a SiLA 2
server. An orchestrator can inspect its features, execute configured protocols,
observe progress, request cancellation, and retrieve run artifacts as binary
content. Mounted instruments continue to use the existing CubOS drivers.

```text
SiLA client -> CubOS SiLA server -> authenticated CubOS HTTP API
                                                -> GantrySession and drivers
```

The HTTP API owns hardware access and run persistence. The SiLA service loads
an administrator-controlled catalog of complete gantry/deck/protocol bundles;
clients choose a preset by name. Clients cannot submit arbitrary motion or
instrument commands through this interface.

## Local mock demonstration

Run these commands from the repository root with Python 3.11 or later. This
uses the real CubOS HTTP API and protocol engine with offline instruments and
gantry. No machine connection is needed.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e packages/core -e services/api -e sdk/python -e services/sila
python -m cubos.tools.validate_setup \
  services/sila/examples/mock/gantry.yaml \
  services/sila/examples/mock/deck.yaml \
  services/sila/examples/mock/protocol.yaml
```

On Windows, activate with `.venv\Scripts\Activate.ps1` in PowerShell and use
PowerShell environment assignments (`$env:CUBOS_OPEN_BROWSER = "false"`, for
example) in place of `export` below.

Start the CubOS API in one terminal. The example token is only for this local
demo; use your deployment's secret when connecting to an existing API. These
paths keep the demo's configs and run artifacts separate from operator data.

```bash
source .venv/bin/activate
export CUBOS_CONFIG_DIR="$PWD/.cubos-sila-demo/configs"
export CUBOS_RUN_DIR="$PWD/.cubos-sila-demo/runs"
export CUBOS_DATA_DB_PATH="$PWD/.cubos-sila-demo/data.sqlite"
export CUBOS_OPEN_BROWSER=false
export CUBOS_API_TOKEN=cubos-local-demo
python -m cubos_api
```

Missing compiled Operator web assets do not prevent this API-only demo. Start
the SiLA server in a second terminal:

```bash
source .venv/bin/activate
export CUBOS_API_TOKEN=cubos-local-demo
python -m cubos_sila --config services/sila/examples/config.yaml
```

In a third terminal, inspect the server and execute the mock preset:

```bash
source .venv/bin/activate
python services/sila/examples/client.py inspect --feature-dir /tmp/cubos-sila-features
python services/sila/examples/client.py execute mock-measurement --run-id demo-001
python services/sila/examples/client.py get-run demo-001
python services/sila/examples/client.py artifacts demo-001
python services/sila/examples/client.py download demo-001 result.json /tmp/cubos-sila-result.json
python -m json.tool /tmp/cubos-sila-result.json
```

The protocol pauses for one second, then makes a synthetic Filmetrics
measurement at the configured sample position. The recorded result includes
`thickness_nm: 150.0` and `goodness_of_fit: 0.95`. Its `result.json` is retrieved
through SiLA binary transfer; the client needs no HTTP token or direct access
to the API filesystem. Mock results are demonstration data, not measurements
from an instrument. This API mock path records the run result artifact and
does not create a scientific measurement campaign in SQLite.

Use a new run ID for each intentional new experiment. Reusing the same ID with
the same server UUID, preset, bundle, and mode resumes observation of that run
without executing it again. A conflicting request using that ID is rejected. The client prints its run ID
before submission, then the SiLA execution UUID, execution status, intermediate
progress, and final response. Progress can be brief for short protocols.

## Features and client operations

The server implements standard `org.silastandard/core/SiLAService/v1` identity
and introspection plus these CubOS features:

| Feature identifier | Surface |
| --- | --- |
| `ai.ursalabs/cubos.appliance/CubStatus/v1` | `SoftwareVersion`, `ServiceAvailable`, `HardwareConnectionState`, `ExecutionState`, `ActiveRunId` |
| `ai.ursalabs/cubos.appliance/ProtocolExecution/v1` | `ListProtocols`, observable `ExecuteProtocol(ProtocolName, RunId)`, `CancelRun(RunId)` |
| `ai.ursalabs/cubos.appliance/RunResults/v1` | `GetRun(RunId)`, `GetArtifacts(RunId)`, `GetArtifact(RunId, ArtifactName)` |
| `ai.ursalabs/cubos.appliance/RunRecovery/v1` | `ListRuns(StateFilter, Limit)`, `GetActiveRun`, observable `ObserveRun(RunId)` (never submits) |
| `ai.ursalabs/cubos.appliance/RunData/v1` | `GetQuantityContract`, `GetRunData(RunId)`, `GetArtifactMetadata(RunId)` |
| `ai.ursalabs/cubos.appliance/ErrorReporting/v1` | `GetErrors(AfterSequence, RunId, Limit)`, `GetErrorCatalog`, `GetClockStatus`, observable `LastErrorSequence` |
| `ai.ursalabs/cubos.appliance/ControlSession/v1` | `AcquireControl`, `RenewControl`, `ReleaseControl`, `ForceReleaseControl` (admin token), `AcknowledgeLoss`, `GetControlState`, observable `ControlState`, `ExecuteProtocolWithControl`, `CancelRunWithControl` |
| `ai.ursalabs/cubos.appliance/ApplianceState/v1` | `CurrentStatus`, observable `Status`, `GetStateModel`, `GetModules` |
| `ai.ursalabs/cubos.appliance/InstrumentState/v1` | `GetInstrumentStates`, `RecordCalibration`, `RecordQualification` |
| `ai.ursalabs/cubos.appliance/FaultInjection/v1` | Mock-only deployments with `fault_injection: true`: `ListFaultScenarios`, `InjectFault`, `ClearFaults` |

The served Feature Definition Language files are committed under
`services/sila/fdl/`. `services/sila/tests/test_fdl.py` fails if the code and
the committed files disagree, and validates every file against the SiLA
`FeatureDefinition.xsd`. Regenerate them after an intended change with
`python -m cubos_sila.fdl services/sila/fdl`.

`ListProtocols` includes each preset's name, description, mode, and bundle
digest. `GetRun` returns the authoritative CubOS run record as `RunJson`;
`GetArtifacts` returns names; `GetArtifact` returns bytes as `Content`.
The downloaded feature XML is the detailed typed contract, including declared
errors. GroundControl or another ordinary SiLA client can inspect the same
definitions through `SiLAService`.

`ExecuteProtocol` intermediate responses contain a `Progress` structure with
the run ID, state, event sequence, top-level step index, command, substep,
outcome, completed and total steps, and message. Absent step indexes or unknown
totals use `-1`. Substep events do not inflate the number of completed top-level
steps. The service does not estimate remaining time.

API availability and hardware readiness are distinct. `ServiceAvailable`
indicates backend access; `HardwareConnectionState` reflects the API's observed
connection state and can be unknown or unavailable. Neither a healthy API nor
the installed instrument capabilities prove a calibrated, physically ready
machine.

`ActiveRunId` and `RunRecovery.GetActiveRun` report the run that owns CubOS
execution, including runs started by another client or the Operator UI, from
`GET /api/v1/runs`. `ExecutionState` still returns `unknown`; use
`ApplianceState.CurrentStatus` for readiness and operation state.

The included client uses the `unitelabs-sila` asynchronous client API. An
equivalent external call looks like:

```python
from sila.client import Client, ClientConfig

async with Client(ClientConfig(hostname="127.0.0.1", port=50051, tls=False)) as client:
    command = client.get_command(
        "ai.ursalabs/cubos.appliance/RunResults/v1/Command/GetRun"
    )
    response = await command.execute({"RunId": "demo-001"})
    print(response["RunJson"])
```

## Headless reconnect and recovery

Run identity is client-owned. Generate a `RunId`, store it before submitting,
and reuse it for every retry. Submission is idempotent per `RunId`: if
`ExecuteProtocol` (or `ExecuteProtocolWithControl`) is re-sent with the same
ID, the service finds the existing CubOS run, checks that it was submitted by
this server UUID with the same preset and bundle digests, and re-attaches to
it. It never starts a second run. A different bundle under the same ID fails
with `RunConflict`.

After a client crash, network loss, or SiLA service restart, a new client
recovers deterministically:

1. `RunRecovery.GetActiveRun` returns the run that owns execution, or an empty
   string. `RunRecovery.ListRuns` lists persisted runs newest first. Each entry
   includes the preset name, the original SiLA `ExecutionId`, and whether this
   server submitted it.
2. `RunRecovery.ObserveRun(RunId)` streams the same `Progress` structure as
   `ExecuteProtocol` until the run is terminal. It only reads; it cannot submit,
   resume, or move anything.
3. `RunData.GetRunData(RunId)` and `RunResults.GetArtifact` retrieve the
   results.

`python services/sila/examples/client.py recover [--run-id ID]` runs this
procedure. SiLA command-execution UUIDs are process-local and are not restored
after a restart. The `RunId` is the durable handle.

Controller dependencies: the SiLA service needs only the CubOS HTTP API
(`cubos-api`, same release) at `api_url`. The API owns the GRBL controller
(serial) and the instrument drivers. Supported versions are those in
[Supported platforms](#supported-platforms).

| Failure | Behavior | What a client does |
| --- | --- | --- |
| Client crash or network loss mid-run | The run continues; closing an observation never cancels it. If a control session was held, the lease expires and a control loss is latched (see below). | Reconnect, `GetActiveRun`/`ListRuns`, `ObserveRun`. |
| Submission response lost | CubOS may have accepted the run. | Re-send the same `RunId`; it re-attaches. |
| SiLA service restart | Runs continue in the API. Execution handles are lost; the error journal and instrument records persist when `state_dir` is set. | Same as above. |
| CubOS API unreachable | Calls fail with `BackendUnavailable` (`inspect_then_retry`); readiness becomes `unavailable`. | Retry with the same `RunId` once the API answers. |
| CubOS API restart mid-run | The interrupted run is recorded as `failed` with `failure.code = run_interrupted_by_restart` and motion state `unknown`. | Inspect the deck, then submit a new `RunId`. |
| Controller or instrument fault | The run fails with a stable `failure.code` (for example `gantry_alarm`, `instrument_error`). CubOS never re-homes or resumes. | Operator inspection, then a new `RunId`. |

## Typed contract and run data

Feature definitions declare SiLA types and constraints for every parameter.
For example, `AcquireControl.LeaseTimeout` is an integer in seconds (SI unit
`Second`) between 0 and 3600, where 0 applies the server default and the
applied value is returned. `ListRuns.StateFilter` is a set of run states.
`RecordCalibration.ValidFor` is a real number of days, greater than 0 and at
most 3650. Out-of-range or unknown values are rejected with a SiLA
`ValidationError` before any work starts. An unknown `ProtocolName` returns
`InvalidProtocol`.

`RunData.GetQuantityContract` returns the measurement contract
(`cubos.sila.quantity-contract/v1`). Each quantity has a UCUM unit (or
`unit_status: not_declared` when the driver declares none), data type, IEEE 754
representation, minimum and maximum, and nullability. CubOS drivers do not
report resolution, so `resolution_status` is `not_reported_by_driver`; the
contract does not make one up.

`RunData.GetRunData(RunId)` (`cubos.sila.run-data/v1`) returns:

- state and UTC timestamps
- the submission provenance: server UUID, preset, bundle digest, SiLA service version, and execution ID, plus the caller. SiLA access is open, so `caller.name` is the control-session owner's declared name with `authenticated: false`, or empty when submitted without control. `human_in_the_loop` is `not_reported`.
- input digests
- `execution_context`, the identity snapshot taken when execution started: CubOS and API versions, build version and image digest, Python version and platform, controller type, and each instrument's type, vendor, model, serial number, and firmware version
- the structured `failure` with its taxonomy
- recognised measurements with their units and `quality_flags` (missing values, values outside the declared range, or below a declared quality threshold), plus the raw result
- artifact metadata: size, SHA-256, media type, modification time, and role

Fields that CubOS does not know are `not_reported`. Runs recorded before this
release report `execution_context.status = not_captured`.

## Errors, taxonomy, and clock semantics

Every SiLA defined error raised by any feature is first written to the error
journal. Errors from the new features carry the journal record as a JSON
message. The v1 features keep their original plain-text messages so existing
clients are unaffected. `ErrorReporting.GetErrors` returns the structured
records:

- `Sequence` and `Timestamp`
- the stable `Code` and its SiLA error
- category and transience
- execution effect and post-error device state
- recovery category and allowed next actions
- message, command, and `RunId`
- origin, whether the error was injected, and JSON details

`GetErrorCatalog` (`cubos.sila.error-catalog/v1`) lists every code, every run
failure code, and the recovery categories:

| Recovery category | Meaning |
| --- | --- |
| `retry_same_request` | Repeating the identical request is safe. |
| `inspect_then_retry` | Outcome uncertain; query by `RunId` first. Re-sending the same `RunId` never duplicates a run. |
| `wait_and_retry` | Busy or owned by another client. |
| `fix_request` | Invalid request; change parameters. |
| `reacquire_control` | Control token missing, expired, or not the owner's. |
| `operator_intervention` | A person must inspect the instrument. Each entry's `recovery_involves_motion` flag marks recoveries that need the gantry moved or homed by a person. |
| `operator_decision` | The run ended on request; decide whether to start a new run. |

Clock semantics: timestamps are UTC from the SiLA host's realtime clock in
RFC 3339 format with milliseconds and a `Z` suffix. `GetClockStatus` reports the source and the
synchronization status read from `timedatectl` (`synchronized`,
`unsynchronized`, or `unknown`). The clock can be stepped by NTP, so order
records by `Sequence`. It is strictly increasing and survives restarts when
`state_dir` is configured. CubOS API run timestamps come from the API host's
clock; on the appliance that is the same host.

Access stays open: no SiLA caller credential is required for these features,
the same as for the v1 features. `ForceReleaseControl` is the only operation
that requires a secret (see below).

## Control sessions and control loss

A control session is optional unless `control_required: true`. When nobody
holds control, v1 commands work unchanged. `AcquireControl` is atomic: of two
simultaneous requests, exactly one succeeds and the other gets
`ControlLocked`. While a session is held:

- Any client can read the state, including the owner name, through
  `GetControlState` or the observable `ControlState` property.
- The owner sends its token to `ExecuteProtocolWithControl` and
  `CancelRunWithControl`, and calls `RenewControl` within the lease, also
  while observing a run.
- `RecordCalibration` and `RecordQualification` are refused with
  `ControlLocked`.
- The v1 `ExecuteProtocol` and `CancelRun` return `CubBusy` to anyone else.
- `ForceReleaseControl` clears the session only with the administrator token
  (`control_admin_token_env`). It is disabled when no admin token is
  configured. Each use is written to the error journal with `RequestedBy` and
  `Reason`.

If no renewal arrives within the lease (`control_lease_timeout_s`, default
30 s), the loss is detected within the status refresh interval and latched:

- `LossState` becomes `lost`, with `LossDetectedAt`, `LossOwner`, and
  `RunIdAtLoss`.
- The configured action and the action taken are reported. The default is
  `observe`; `cancel_active_run` requests the existing CubOS cancel, which is a
  feed hold on hardware.
- `MotionState` is `active`, `stopped`, or `unknown`, taken from the
  controller status.
- `RecoveryCategory` and `AllowedNextActions` are filled in.
- `ApplianceState` readiness becomes `not_ready`.
- New runs are refused until a client calls `AcquireControl` and then
  `AcknowledgeLoss`.

Nothing is homed, moved, or resumed automatically. The reported motion state
is software-observed controller status, not proof of a physically safe state.
Keep the existing interlocks and E-stop procedures.

## Status, readiness, and modules

`ApplianceState.CurrentStatus` returns a cached snapshot, refreshed every
`status_refresh_interval_s`, so status reads never wait on the API or the
instrument. The integration suite checks that 50 concurrent reads during a run
return within 1 s each, and 95% within 0.5 s. `AgeMs` and `Stale` report how
old the snapshot is. A snapshot older than `status_stale_after_s` reports
readiness `unknown`.

`GetStateModel` (`cubos.sila.state-model/v1`) lists the run states and
transitions, the readiness states (`ready`, `busy`, `not_ready`, `degraded`,
`unavailable`, `unknown`) and how each recovers, the motion states, and the
control-loss states. `busy` always means a command-started run. CubOS has no
autonomous internal activity.

`GetModules` (`cubos.sila.modules/v1`) lists each preset's instruments with
type, vendor, whether they are simulated, and the measurement types they
produce. It is derived from the configuration loaded at startup, so removing
an instrument from a preset and restarting removes it from the list.

## Instrument self-state

CubOS drivers do not report calibration or qualification. `InstrumentState`
reports them from operator records. These come from the `instrument_records`
configuration or from `RecordCalibration`/`RecordQualification`, which are
persisted in `state_dir`. With no record the state is `unknown`; past its
validity it is `stale`; otherwise `current`. Usage is the number of runs this
server started that used the instrument, from the CubOS run records. It is
`-1`, with source `unavailable`, when the API cannot be reached.

## Mock fault scenarios

With `fault_injection: true`, which is allowed only when every preset is mock
and `allow_hardware` is false, `FaultInjection.InjectFault(Scenario, Operation,
Count)` arms deterministic faults at the CubOS API boundary. All other features
then behave exactly as they would against the real fault:

| Scenario | Effect |
| --- | --- |
| `timeout` | The call waits `request_timeout_s`, then fails with `BackendUnavailable`. |
| `disconnect` | The call fails immediately with `BackendUnavailable`. |
| `busy` | The call fails with `CubBusy`. |
| `ack_lost` | CubOS accepts the submission, but the reply is lost. Re-sending the same `RunId` re-attaches. |
| `interrupted_result` | Result retrieval fails once; the persisted result is untouched (verify with the artifact SHA-256). |
| `lock_conflict` | A `fault-injector` session holds control until `ClearFaults` or `ForceReleaseControl`. |

`ClearFaults` returns the faults that fired. Injected errors are journaled with
`Injected: true`. Mock runs use the same features, commands, and payloads as
hardware runs.

## Configuration and deployment

Copy `services/sila/examples/config.yaml` to a deployment-specific location.
Paths in it resolve relative to that configuration file. The service reads and
freezes each YAML bundle at startup; restart it after changing preset files.

| Setting | Meaning/default |
| --- | --- |
| `server_uuid` | Required stable UUID identifying this appliance; assign a unique UUID per deployment |
| `server_name` | Display name, default `CubOS` |
| `host`, `port` | Listen address, default `127.0.0.1:50051` |
| `discovery` | Advertise the server using discovery, default `false` |
| `api_url` | CubOS API base URL, default `http://127.0.0.1:8742` |
| `api_token_env` | Environment variable holding the API token, default `CUBOS_API_TOKEN` |
| `api_token_file` | Optional alternative token file; keep credentials out of the catalog |
| `certificate`, `private_key` | Paired PEM files for SiLA TLS |
| `allow_hardware` | Programmatic configuration permission; the CLI requires `--allow-hardware` |
| `request_timeout_s`, `poll_interval_s` | Backend request timeout and event poll interval, default `10` and `0.25` seconds |
| `max_artifact_bytes` | Per-artifact transfer limit, default `16777216` bytes |
| `max_response_bytes` | Backend JSON response limit, default `4194304` bytes |
| `presets` | Mapping from preset names to `description`, `gantry_file`, `deck_file`, `protocol_file`, and `mock_mode` |
| `state_dir` | Directory for the error journal and runtime instrument records; unset keeps them in memory |
| `control_lease_timeout_s` | Default control lease, 1–3600 s, default `30` |
| `control_loss_action` | `observe` (default) or `cancel_active_run` |
| `control_required` | Require a control session for every run, default `false` |
| `control_admin_token_env` | Environment variable holding the `ForceReleaseControl` admin token; unset disables it |
| `status_refresh_interval_s`, `status_stale_after_s` | Status poll interval and staleness bound, default `1` and `5` seconds |
| `fault_injection` | Register `FaultInjection` (mock-only deployments), default `false` |
| `instrument_records` | Per-instrument `calibrated_at`, `calibration_valid_days`, `qualified_at`, `qualification_valid_days`, `serial_number`, `firmware_version` |

The sample UUID is for the demonstration only. Keep the deployment UUID stable
across restarts so clients can recognize the same appliance. Preset
`mock_mode` defaults to `true`; the CLI requires `--allow-hardware` to load a hardware preset, regardless of the configuration value.

The default unencrypted listener is confined to loopback. To use a protected
remote connection, configure `certificate` and `private_key`, choose the
intended listening address, and pass the trusted PEM certificate to the client:

```bash
python services/sila/examples/client.py --host cub.example.org --ca cub-ca.pem inspect
```

The certificate must cover the hostname used by the client. Discovery is
optional; direct host/port connections work without multicast. TLS encrypts
the SiLA connection. This first service does not add a SiLA client authorization
policy: restrict network access to authorized orchestrators before enabling
hardware presets. The API token authenticates the service to CubOS; it is not
a credential for external SiLA callers.

## Failures, cancellation, and recovery

Declared errors distinguish invalid presets/requests, busy or conflicting
runs, backend authentication, backend unavailability, unknown runs/artifacts,
oversized responses/artifacts, and failed or cancelled protocol execution.
The example client prints the error type/message and exits nonzero. Inspect
the saved run record for the detailed runtime failure; do not infer a hardware
fault from an API authentication or connection error.

For a cancellation request from another terminal:

```bash
python services/sila/examples/client.py cancel demo-001
python services/sila/examples/client.py get-run demo-001
```

`cancel_requested` means a request was recorded. It does not mean motion or an
instrument has stopped. Real runs use the existing API feed-hold behavior;
blocking instrument calls may continue, and mock runs can still succeed after
a cancellation request. Observe the terminal run state and actual hardware.
Use the normal operator emergency procedure when necessary.

Closing a client observation or pressing Ctrl-C does not cancel the CubOS run.
After a disconnect or SiLA-service restart, reconnect and follow
[Headless reconnect and recovery](#headless-reconnect-and-recovery), or call
`GetRun` with the original run ID, then retrieve its artifacts. Existing API runs remain
owned by the API. SiLA command execution handles are process-local and are
not restored after restart. If submission times out, query the original ID;
do not create a new ID until you have resolved whether the original was
accepted. Restarting the HTTP API during a physical run is outside this
recovery guarantee.

## Versioning, compatibility, and deprecation

- Feature versions follow SiLA rules. A breaking change to a feature's
  commands, parameters, responses, or declared errors gets a new major feature
  version (`.../v2`), served next to `v1` for at least one minor service
  release, and longer for validated deployments. Additive changes (new
  features, new commands in a new feature) keep existing identifiers
  unchanged.
- The committed FDL files and `tests/test_fdl.py` make every contract change
  visible in review. This release adds seven features. The three original
  features' FDL is byte-identical to the previous release, so existing clients
  keep working without change.
- The service version (`cubos_sila.__version__`, reported as the SiLA server
  version) follows semantic versioning. Changes are recorded in
  `services/sila/CHANGELOG.md`. A deployment can stay on a validated release by
  pinning the appliance image or package version. CubOS does not push
  server-side changes to a running deployment; updates are operator-applied.
- Deprecations are announced in the changelog at least one minor release
  before removal, with a migration note.

## Supported platforms

| Component | Supported | Tested in this repository |
| --- | --- | --- |
| SiLA service | Linux, Python 3.11–3.13, installed from source (`pip install -e services/sila`); not part of the appliance image or the Windows installer | Ubuntu x86_64 with Python 3.11, 3.12, 3.13, and 3.14: full SiLA suite (CI runs 3.12) |
| CubOS API it delegates to | The same CubOS release; Linux, Python 3.11–3.13 | Ubuntu x86_64 with Python 3.11, 3.12, 3.13, and 3.14: full API suite |
| Reference client (`examples/client.py`) | Any OS with Python 3.11+ and `unitelabs-sila==0.11.0` | Linux, through `tests/test_reference_client.py` |
| Other SiLA 2 clients | Any OS; the server speaks standard SiLA 2 over gRPC (HTTP/2), with optional TLS | Linux, with the `unitelabs-sila` client |

Pinned dependencies: `unitelabs-cdk==0.16.0`, `unitelabs-sila==0.11.0`,
`httpx>=0.28,<0.29`. Windows and macOS hosts for the service are not tested.

## Conformance evidence and test commands

Reproduce the offline evidence from the repository root:

```bash
python -m pip install -e packages/core -e "services/api[dev]" -e "services/sila[dev]"
python -m pytest services/sila/tests -q
python -m pytest services/api/tests -q
python -m cubos_sila.fdl /tmp/cubos-fdl && diff -r /tmp/cubos-fdl services/sila/fdl
```

These are CI tests, not certification. The SiLA Consortium interoperability
and conformance scenarios have not been run against this release, and the
hardware presets have not been validated on a physical Cub. Both stay open
until a run is recorded against a tagged release.

## Operator-led physical validation

The example has been validated offline; physical validation is pending. Hardware presets can
affect the Cub gantry and every mounted instrument used by the selected
protocol. Before enabling them, an operator must complete this procedure on
the intended machine:

1. Copy a known, calibrated gantry/deck/protocol triple into the local preset
   catalog. Start with a bounded, reversible workflow already proven through
   the Operator interface. Check serial identity, mounted tools, offsets,
   travel heights, limits, sample locations, and instrument host dependencies.
2. Run `python -m cubos.tools.validate_setup <gantry.yaml> <deck.yaml>
   <protocol.yaml>` on those exact files. Review every resolved motion target.
3. Configure the preset with `mock_mode: false` and explicitly enable hardware
   execution with `python -m cubos_sila --config <config.yaml> --allow-hardware`.
   Connect and confirm calibration
   through the existing Operator workflow. Keep the normal E-stop accessible.
4. Inspect SiLA identity/status and the preset digest. Execute it once using a
   unique recorded run ID. Observe homing/approach/action/retract behavior and
   instrument action, and compare progress and final data with CubOS.
5. While a suitably slow, reversible test runs, attempt a competing Operator
   or SiLA run and confirm the shared API rejects conflicting access. Request
   cancellation; observe both gantry and instrument behavior until settled.
   Record any delay and terminal outcome.
6. Disconnect the SiLA client, reconnect, and retrieve the original run and
   artifact without executing again. With the API remaining online, restart
   only the SiLA service and repeat that retrieval.

Record the machine/instruments tested, exact preset files and commands,
observed actions, cancellation behavior, and anything left untested in the PR
hardware-validation report before merging hardware-facing changes.
