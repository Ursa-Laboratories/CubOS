"""SiLA features for recovery, typed results, errors, control sessions, state, and simulation."""


import dataclasses
import json
from typing import Annotated

from unitelabs.cdk import sila
import yaml

from . import catalog
from .control import ControlError
from .errors import (
    BACKEND_ERRORS, CONTROL_ERRORS, FaultInjectionDisabled, InvalidRequest, RunCancelled, RunFailed, backend_call,
    raise_structured,
)
from .faults import OPERATIONS, SCENARIOS
from .features import RunId, RunProgress, observe_run
from .journal import clock_status, utc_iso
from .self_state import instrument_states


ORIGINATOR = {"originator": "ai.ursalabs", "category": "cubos.appliance", "version": "1.0", "maturity_level": "Draft"}
Seconds = sila.constraints.Unit(label="s", components=[sila.constraints.Unit.Component(unit="Second")])
Days = sila.constraints.Unit(label="d", factor=86400, components=[sila.constraints.Unit.Component(unit="Second")])
ClientName = Annotated[str, sila.constraints.Pattern(r"[A-Za-z0-9][A-Za-z0-9 _.@:-]{0,63}")]
RunStateFilter = Annotated[str, sila.constraints.Set(
    ["any", "queued", "running", "cancel_requested", "succeeded", "failed", "cancelled"],
)]
ListLimit = Annotated[int, sila.constraints.MinimalInclusive(1), sila.constraints.MaximalInclusive(1000)]
LeaseTimeout = Annotated[int, Seconds, sila.constraints.MinimalInclusive(0), sila.constraints.MaximalInclusive(3600)]
Sequence = Annotated[int, sila.constraints.MinimalInclusive(0)]
ValidDays = Annotated[float, Days, sila.constraints.MinimalExclusive(0.0), sila.constraints.MaximalInclusive(3650.0)]


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str)


def _iso(timestamp) -> str:
    return utc_iso(timestamp) if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool) else ""


class _Base(sila.Feature):
    def __init__(self, services):
        super().__init__(**ORIGINATOR)
        self.services = services

    @property
    def backend(self):
        return self.services.backend

    @property
    def journal(self):
        return self.services.journal

    def call(self, awaitable, command: str, run_id: str | None = None):
        return backend_call(awaitable, journal=self.journal, command=command, run_id=run_id, structured=True)

    def control_error(self, error: ControlError, command: str, run_id: str | None = None):
        raise_structured(self.journal, error.code, str(error), command=command, run_id=run_id)


@dataclasses.dataclass
class RunSummary(sila.Dataclass):
    """A persisted CubOS run and how it correlates to this SiLA server."""

    run_id: str
    state: str
    created_at: str
    finished_at: str
    protocol_name: str
    submitted_by_this_server: bool
    execution_id: str
    mode: str
    failure_code: str


class RunRecovery(_Base):
    """Find and re-attach to in-flight or completed runs without submitting anything.

    Recovery after any client, network, or SiLA service restart: call GetActiveRun or
    ListRuns, then ObserveRun with the RunId. Only ExecuteProtocol submits, and
    re-sending the same RunId re-attaches to the existing run instead of starting another.
    """

    @sila.UnobservableCommand(errors=BACKEND_ERRORS)
    async def list_runs(self, state_filter: RunStateFilter, limit: ListLimit) -> list[RunSummary]:
        """List persisted runs, newest first.

        Args:
          StateFilter: A run state, or any.
          Limit: Maximum number of runs to return.

        Returns:
          Runs: Run summaries. ProtocolName and ExecutionId are empty for runs not submitted through this server.
        """
        listing = await self.call(
            self.backend.list_runs(state=None if state_filter == "any" else state_filter, limit=limit), "ListRuns",
        )
        server_uuid = self.services.settings.server_uuid
        runs = []
        for run in listing["runs"]:
            provenance = (run.get("metadata") or {}).get("cubos_sila") or {}
            ours = isinstance(provenance, dict) and provenance.get("server_uuid") == server_uuid
            runs.append(RunSummary(
                str(run.get("run_id")), str(run.get("state")), _iso(run.get("created_at")),
                _iso(run.get("finished_at")), str(provenance.get("preset") or "") if ours else "", ours,
                str(provenance.get("execution_id") or "") if ours else "",
                "mock" if run.get("mock_mode") else "hardware", str(run.get("failure_code") or ""),
            ))
        return runs

    @sila.UnobservableCommand(errors=BACKEND_ERRORS)
    async def get_active_run(self) -> str:
        """Return the run that currently owns CubOS execution.

        Returns:
          RunId: The active run identifier, or an empty string when no run is active.
        """
        listing = await self.call(self.backend.list_runs(limit=1), "GetActiveRun")
        return str(listing.get("active_run_id") or "")

    @sila.ObservableCommand(errors=(*BACKEND_ERRORS, RunFailed, RunCancelled), auto_start=False, lifetime=3600)
    async def observe_run(
        self, run_id: RunId, *, status: sila.Status, intermediate: sila.Intermediate[RunProgress],
    ) -> tuple[str, str, str]:
        """Observe an existing run until it is terminal; never submits or resumes anything.

        Args:
          RunId: The persistent CubOS run identifier.

        Yields:
          Progress: Run state and ordered event information; EventSequence is strictly increasing.

        Returns:
          RunId: The persistent CubOS run identifier.
          State: The confirmed terminal state succeeded.
          RunJson: Complete CubOS run record as JSON.
        """
        run = await self.call(self.backend.get_run(run_id), "ObserveRun", run_id)
        return await observe_run(
            self.backend, run_id, run["state"], status=status, intermediate=intermediate,
            poll_interval_s=self.services.settings.poll_interval_s, journal=self.journal,
            command="ObserveRun", structured=True,
        )


@dataclasses.dataclass
class ArtifactMetadata(sila.Dataclass):
    """Size, digest, and media type of one persisted run artifact."""

    name: str
    size_bytes: int
    sha256: str
    media_type: str
    modified_at: str
    role: str


class RunData(_Base):
    """Typed results by stable RunId: measurements with units, execution identity, and artifact metadata.

    Unknown values are reported as not_reported, never filled in.
    """

    @sila.UnobservableCommand()
    async def get_quantity_contract(self) -> str:
        """Return the machine-readable quantity contract.

        Returns:
          ContractJson: Schema cubos.sila.quantity-contract/v1 with UCUM units, representation, resolution, ranges, and nullability.
        """
        return _json(catalog.quantity_contract())

    @sila.UnobservableCommand(errors=BACKEND_ERRORS)
    async def get_run_data(self, run_id: RunId) -> str:
        """Return a run's outcome, measurements with units, execution-time identity, failure, and artifacts.

        Args:
          RunId: The persistent CubOS run identifier.

        Returns:
          RunDataJson: Schema cubos.sila.run-data/v1.
        """
        run = await self.call(self.backend.get_run(run_id), "GetRunData", run_id)
        details = await self.call(self.backend.get_artifact_details(run_id), "GetRunData", run_id)
        provenance = (run.get("metadata") or {}).get("cubos_sila") or {}
        failure = run.get("failure")
        state = run.get("state")
        context = run.get("execution_context")
        return _json({
            "schema": "cubos.sila.run-data/v1",
            "run_id": run_id,
            "state": state,
            "terminal": state in ("succeeded", "failed", "cancelled"),
            "created_at": _iso(run.get("created_at")),
            "started_at": _iso(run.get("started_at")),
            "finished_at": _iso(run.get("finished_at")),
            "mode": "mock" if run.get("mock_mode") else "hardware",
            "submission": provenance if isinstance(provenance, dict) else {},
            "input_digests": run.get("digests") or {},
            "execution_context": context if isinstance(context, dict) else {"status": "not_captured"},
            "sila_service_version": provenance.get("sila_service_version", "not_reported")
            if isinstance(provenance, dict) else "not_reported",
            "failure": ({**failure, "taxonomy": catalog.describe_failure(failure.get("code"))}
                        if isinstance(failure, dict) else None),
            "result_status": "present" if run.get("result") is not None else "absent",
            "measurements": catalog.extract_measurements(run.get("result")),
            "result": run.get("result"),
            "artifacts": details,
        })

    @sila.UnobservableCommand(errors=BACKEND_ERRORS)
    async def get_artifact_metadata(self, run_id: RunId) -> list[ArtifactMetadata]:
        """List artifact sizes, SHA-256 digests, and media types for a run.

        Args:
          RunId: The persistent CubOS run identifier.

        Returns:
          Artifacts: Metadata for artifacts retrievable with RunResults.GetArtifact.
        """
        details = await self.call(self.backend.get_artifact_details(run_id), "GetArtifactMetadata", run_id)
        return [
            ArtifactMetadata(str(item.get("name")), int(item.get("size_bytes", -1)), str(item.get("sha256", "")),
                             str(item.get("media_type", "")), _iso(item.get("modified_at")), str(item.get("role", "")))
            for item in details
        ]


@dataclasses.dataclass
class ErrorRecord(sila.Dataclass):
    """A persisted, structured error with stable code, context, taxonomy, and timing."""

    sequence: int
    timestamp: str
    code: str
    sila_error: str
    category: str
    transience: str
    execution_effect: str
    post_error_device_state: str
    recovery_category: str
    allowed_next_actions: list[str]
    message: str
    command: str
    run_id: str
    origin: str
    injected: bool
    details_json: str


@dataclasses.dataclass
class ClockStatus(sila.Dataclass):
    """Clock source and synchronization for every timestamp this server reports."""

    server_time: str
    time_source: str
    timezone: str
    format: str
    sync_status: str
    sync_status_source: str
    ordering: str
    semantics: str


def _error_record(record: dict) -> ErrorRecord:
    info = catalog.describe_error(record["code"])
    return ErrorRecord(
        record["sequence"], record["timestamp"], record["code"], record["sila_error"], record["category"],
        info["transience"], info["execution_effect"], info["post_error_device_state"],
        record["recovery_category"], list(record["allowed_next_actions"]), record["message"], record["command"],
        record["run_id"], record["origin"], bool(record["injected"]), _json(record.get("details") or {}),
    )


class ErrorReporting(_Base):
    """Structured, persisted errors with stable codes and documented clock semantics.

    Every error raised by any feature of this server is journaled before it is sent.
    Order records by Sequence; Timestamp is UTC from the host clock (see GetClockStatus).
    """

    def __init__(self, services):
        super().__init__(services)
        self._last_sequence_changed = None

    @sila.UnobservableCommand()
    async def get_errors(self, after_sequence: Sequence, run_id: str, limit: ListLimit) -> list[ErrorRecord]:
        """Return journaled errors after a sequence number.

        Args:
          AfterSequence: Return errors with a larger Sequence; 0 returns the oldest retained errors.
          RunId: Only errors for this run, or an empty string for all.
          Limit: Maximum number of errors to return.

        Returns:
          Errors: Structured error records in Sequence order.
        """
        return [_error_record(item) for item in self.journal.list(after=after_sequence, run_id=run_id, limit=limit)]

    @sila.UnobservableCommand()
    async def get_error_catalog(self) -> str:
        """Return every error code, recovery category, and run failure code this server can report.

        Returns:
          CatalogJson: Schema cubos.sila.error-catalog/v1.
        """
        return _json(catalog.error_catalog())

    @sila.UnobservableCommand()
    async def get_clock_status(self) -> ClockStatus:
        """Report the time source, time zone, format, and synchronization status.

        Returns:
          Clock: Clock semantics for all timestamps reported by this server.
        """
        return ClockStatus(**clock_status())

    @sila.ObservableProperty()
    async def subscribe_last_error_sequence(self) -> sila.Stream[int]:
        """The Sequence of the most recent journaled error; 0 when none.

        Returns:
          LastErrorSequence: The most recent error Sequence.
        """
        while True:
            yield self.journal.last_sequence
            await self.services.wait_errors()


@dataclasses.dataclass
class ControlState(sila.Dataclass):
    """Control-session ownership, lease, and latched loss state."""

    held: bool
    owner: str
    acquired_at: str
    last_heartbeat_at: str
    lease_timeout_s: float
    lease_remaining_s: float
    control_required: bool
    loss_state: str
    loss_detected_at: str
    loss_owner: str
    run_id_at_loss: str
    configured_loss_action: str
    loss_action_taken: str
    motion_state: str
    recovery_category: str
    allowed_next_actions: list[str]


class ControlSession(_Base):
    """Exclusive control with a heartbeat lease and observable, latched control-loss state.

    When a lease expires the loss is latched until a client acquires control and calls
    AcknowledgeLoss. Loss handling never homes, moves, or resumes anything; the optional
    cancel_active_run action uses the existing CancelRun path. Reported motion state comes
    from the controller status and is not a physical safety guarantee.
    """

    def _state(self) -> ControlState:
        snapshot = self.services.monitor.current()
        state = self.services.control.state(
            motion_state=snapshot["motion_state"], active_run_id=snapshot["active_run_id"],
        )
        loss = state["loss"]
        return ControlState(
            state["held"], state["owner"], state["acquired_at"], state["last_heartbeat_at"],
            float(state["lease_timeout_s"]), float(state["lease_remaining_s"]), state["control_required"],
            state["loss_state"], loss.get("detected_at", ""), loss.get("owner", ""), loss.get("run_id_at_loss", ""),
            state["configured_loss_action"], loss.get("action_taken", ""), state["motion_state"],
            state["recovery_category"], state["allowed_next_actions"],
        )

    @sila.UnobservableCommand(errors=CONTROL_ERRORS)
    async def acquire_control(self, client_name: ClientName, lease_timeout: LeaseTimeout) -> tuple[str, int]:
        """Atomically acquire exclusive control.

        Args:
          ClientName: Identity recorded as the owner.
          LeaseTimeout: Seconds without RenewControl or a controlled command before control is lost; 0 applies the server default.

        Returns:
          ControlToken: Secret token for controlled commands.
          AppliedLeaseTimeout: The lease timeout in seconds actually applied.
        """
        try:
            session = self.services.control.acquire(client_name, lease_timeout or None)
        except ControlError as error:
            self.control_error(error, "AcquireControl")
        self.services.monitor.notify()
        return session.token, int(round(session.lease_timeout_s))

    @sila.UnobservableCommand(errors=CONTROL_ERRORS)
    async def renew_control(self, control_token: str) -> float:
        """Renew the lease (heartbeat).

        Args:
          ControlToken: Token returned by AcquireControl.

        Returns:
          LeaseRemaining: Seconds until the lease expires without another renewal.
        """
        try:
            session = self.services.control.renew(control_token)
        except ControlError as error:
            self.control_error(error, "RenewControl")
        return float(session.lease_timeout_s)

    @sila.UnobservableCommand(errors=CONTROL_ERRORS)
    async def release_control(self, control_token: str) -> None:
        """Release control.

        Args:
          ControlToken: Token returned by AcquireControl.
        """
        try:
            self.services.control.release(control_token)
        except ControlError as error:
            self.control_error(error, "ReleaseControl")
        self.services.monitor.notify()

    @sila.UnobservableCommand(errors=CONTROL_ERRORS)
    async def force_release_control(self, admin_token: str, requested_by: ClientName, reason: str) -> str:
        """Administratively clear another client's control session (role-gated and attributed).

        Args:
          AdminToken: The administrator token configured on this server.
          RequestedBy: Identity recorded in the audit trail.
          Reason: Why control is being taken.

        Returns:
          PreviousOwner: The owner whose session was cleared, or an empty string.
        """
        expected = self.services.settings.control_admin_token
        if not expected or not admin_token or not _compare(expected, admin_token):
            self.control_error(ControlError("invalid_control_token", "administrative clear requires the configured admin token"),
                               "ForceReleaseControl")
        previous = self.services.control.force_release(requested_by, reason)
        self.journal.record("control_locked", f"control session of {previous!r} cleared by {requested_by!r}: {reason}",
                            command="ForceReleaseControl", origin="sila_service",
                            details={"previous_owner": previous, "requested_by": requested_by, "reason": reason,
                                     "audit": True})
        self.services.monitor.notify()
        return previous

    @sila.UnobservableCommand(errors=CONTROL_ERRORS)
    async def acknowledge_loss(self, control_token: str, note: str) -> None:
        """Acknowledge a latched control loss after inspecting the instrument; does not move anything.

        Args:
          ControlToken: Token of the current control session.
          Note: Operator note stored in the audit trail.
        """
        try:
            self.services.control.acknowledge_loss(control_token, note)
        except ControlError as error:
            self.control_error(error, "AcknowledgeLoss")
        self.services.monitor.notify()

    @sila.UnobservableCommand()
    async def get_control_state(self) -> ControlState:
        """Return the control-session and control-loss state without changing it.

        Returns:
          State: Ownership, lease, loss state, motion state, recovery category, and allowed next actions.
        """
        return self._state()

    @sila.ObservableProperty()
    async def subscribe_control_state(self) -> sila.Stream[ControlState]:
        """Control-session and control-loss state, emitted on every change.

        Returns:
          ControlState: Ownership, lease, loss state, motion state, recovery category, and allowed next actions.
        """
        previous = None
        while True:
            state = self._state()
            comparable = dataclasses.replace(state, lease_remaining_s=0.0)
            if comparable != previous:
                previous = comparable
                yield state
            await self.services.monitor.wait_changed(timeout=0.5)

    @sila.ObservableCommand(errors=(*BACKEND_ERRORS, *CONTROL_ERRORS, RunFailed, RunCancelled), auto_start=False,
                            lifetime=3600)
    async def execute_protocol_with_control(
        self, protocol_name: str, run_id: RunId, control_token: str,
        *, status: sila.Status, intermediate: sila.Intermediate[RunProgress],
    ) -> tuple[str, str, str]:
        """Submit once (or re-attach with the same RunId) while holding control; keep calling RenewControl while observing.

        Args:
          ProtocolName: Name returned by ProtocolExecution.ListProtocols.
          RunId: Caller-generated stable identifier. Reuse it after an uncertain response.
          ControlToken: Token returned by AcquireControl.

        Yields:
          Progress: Run state and ordered event information.

        Returns:
          RunId: The persistent CubOS run identifier.
          State: The confirmed terminal state succeeded.
          RunJson: Complete CubOS run record as JSON.
        """
        try:
            self.services.control.authorize(control_token, starts_run=True)
        except ControlError as error:
            self.control_error(error, "ExecuteProtocolWithControl", run_id)
        execution_id = status.command_execution.command_execution_uuid
        owner = self.services.control.state()["owner"]
        run = await self.call(
            self.backend.execute_protocol(protocol_name, run_id, execution_id=execution_id, caller=owner),
            "ExecuteProtocolWithControl", run_id,
        )
        return await observe_run(
            self.backend, run_id, run["state"], status=status, intermediate=intermediate,
            poll_interval_s=self.services.settings.poll_interval_s, journal=self.journal,
            command="ExecuteProtocolWithControl", structured=True,
        )

    @sila.UnobservableCommand(errors=(*BACKEND_ERRORS, *CONTROL_ERRORS))
    async def cancel_run_with_control(self, run_id: RunId, control_token: str) -> str:
        """Request cancellation while holding control.

        Args:
          RunId: The persistent CubOS run identifier.
          ControlToken: Token returned by AcquireControl.

        Returns:
          State: Authoritative state after requesting cancellation.
        """
        try:
            self.services.control.authorize(control_token, starts_run=False)
        except ControlError as error:
            self.control_error(error, "CancelRunWithControl", run_id)
        return (await self.call(self.backend.cancel_run(run_id), "CancelRunWithControl", run_id))["state"]


def _compare(expected: str, given: str) -> bool:
    import secrets

    return secrets.compare_digest(expected.encode(), given.encode())


@dataclasses.dataclass
class ApplianceStatus(sila.Dataclass):
    """Cached readiness, operation, motion, and connection state with its age."""

    readiness: str
    operation_state: str
    active_run_id: str
    motion_state: str
    hardware_connection: str
    control_loss: str
    api_available: bool
    software_version: str
    reasons: list[str]
    observed_at: str
    age_ms: int
    stale: bool


def _status(snapshot: dict) -> ApplianceStatus:
    return ApplianceStatus(
        snapshot["readiness"], snapshot["operation_state"], snapshot["active_run_id"], snapshot["motion_state"],
        snapshot["hardware_connection"], snapshot["control_loss"], snapshot["api_available"],
        snapshot["software_version"], list(snapshot["reasons"]), snapshot["observed_at"], snapshot["age_ms"],
        snapshot["stale"],
    )


_MEASUREMENTS_BY_TYPE = {
    "filmetrics": ["filmetrics_thickness"], "uvvis_ccs": ["uvvis_spectrum"], "uv_curing": ["uv_curing_exposure"],
    "asmi": ["asmi_indentation"],
    "potentiostat": ["potentiostat_ocp", "potentiostat_ca", "potentiostat_cp", "potentiostat_cv"],
}


class ApplianceState(_Base):
    """Readiness and operation state from a cached poll, so reads never wait on the instrument.

    Readiness values and transitions are listed by GetStateModel.
    """

    @sila.UnobservableProperty()
    async def current_status(self) -> ApplianceStatus:
        """The latest cached appliance status; AgeMs reports its age and Stale marks it unknown.

        Returns:
          CurrentStatus: Readiness, operation, motion, and connection state.
        """
        return _status(self.services.monitor.current())

    @sila.ObservableProperty()
    async def subscribe_status(self) -> sila.Stream[ApplianceStatus]:
        """Appliance status, emitted when readiness, operation, motion, connection, or control-loss state changes.

        Returns:
          Status: Readiness, operation, motion, and connection state.
        """
        previous = None
        while True:
            snapshot = self.services.monitor.current()
            comparable = {key: value for key, value in snapshot.items() if key not in ("observed_at", "age_ms")}
            if comparable != previous:
                previous = comparable
                yield _status(snapshot)
            await self.services.monitor.wait_changed(timeout=1.0)

    @sila.UnobservableCommand()
    async def get_state_model(self) -> str:
        """Return the named run, readiness, motion, and control-loss states and their transitions.

        Returns:
          StateModelJson: Schema cubos.sila.state-model/v1.
        """
        return _json(catalog.state_model())

    @sila.UnobservableCommand(errors=BACKEND_ERRORS)
    async def get_modules(self) -> str:
        """Describe the modules (instruments) each configured preset uses and what they can measure.

        Returns:
          ModulesJson: Schema cubos.sila.modules/v1, derived from the loaded configuration at startup.
        """
        presets = []
        for preset in self.services.settings.presets:
            try:
                gantry = yaml.safe_load(preset.bundle.gantry_config) or {}
            except yaml.YAMLError:
                gantry = {}
            instruments = gantry.get("instruments") if isinstance(gantry, dict) else {}
            modules = []
            for name, config in sorted((instruments or {}).items()):
                config = config if isinstance(config, dict) else {}
                kind = str(config.get("type", "not_reported"))
                modules.append({
                    "name": str(name), "type": kind, "vendor": str(config.get("vendor", "not_reported")),
                    "simulated": bool(config.get("offline")) or preset.mock_mode,
                    "measurement_types": _MEASUREMENTS_BY_TYPE.get(kind, []),
                })
            try:
                protocol = yaml.safe_load(preset.bundle.protocol_yaml) or {}
                commands = sorted({next(iter(step)) for step in protocol.get("protocol", []) if isinstance(step, dict) and step})
            except (yaml.YAMLError, AttributeError):
                commands = []
            presets.append({"preset": preset.name, "mode": "mock" if preset.mock_mode else "hardware",
                            "modules": modules, "protocol_commands": commands})
        capabilities = {}
        try:
            status = await self.backend.status()
            capabilities = status.get("capabilities") if isinstance(status.get("capabilities"), dict) else {}
        except Exception:  # noqa: BLE001 - capabilities are optional context
            capabilities = {}
        return _json({
            "schema": "cubos.sila.modules/v1",
            "presets": presets,
            "installed": {
                "commands": capabilities.get("commands", "not_reported") if capabilities else "not_reported",
                "instrument_vendors": capabilities.get("instruments", "not_reported") if capabilities else "not_reported",
            },
            "features": sorted(self.services.feature_names),
        })


@dataclasses.dataclass
class InstrumentSelfState(sila.Dataclass):
    """Calibration, qualification, and usage state of one instrument; unknown is explicit."""

    instrument: str
    instrument_type: str
    vendor: str
    serial_number: str
    firmware_version: str
    calibration_state: str
    calibrated_at: str
    calibration_due_at: str
    qualification_state: str
    qualified_at: str
    qualification_due_at: str
    record_source: str
    usage_run_count: int
    usage_last_run_at: str
    usage_source: str


class InstrumentState(_Base):
    """Instrument self-state: calibration and qualification (current, stale, or unknown) and usage.

    CubOS drivers do not report calibration or qualification, so these come from
    operator records (configuration or RecordCalibration/RecordQualification).
    Without a record the state is unknown; past its validity it is stale.
    """

    async def _states(self) -> list[InstrumentSelfState]:
        try:
            listing = await self.backend.list_runs(limit=1000)
            runs, usage_source = listing.get("runs", []), "cubos_api_run_records (newest 1000)"
        except Exception:  # noqa: BLE001 - usage becomes unknown
            runs, usage_source = None, "unavailable"
        return [InstrumentSelfState(**state) for state in instrument_states(
            self.services.settings, self.services.records, runs, usage_source,
        )]

    @sila.UnobservableCommand()
    async def get_instrument_states(self) -> list[InstrumentSelfState]:
        """Return the self-state of every instrument in the configured presets.

        Returns:
          Instruments: One self-state record per instrument.
        """
        return await self._states()

    @sila.UnobservableCommand(errors=(*CONTROL_ERRORS, InvalidRequest))
    async def record_calibration(self, instrument: str, performed_at: str, valid_for: ValidDays,
                                 performed_by: ClientName) -> InstrumentSelfState:
        """Record a completed calibration; the change is visible immediately through GetInstrumentStates.

        Args:
          Instrument: Instrument name from the gantry configuration.
          PerformedAt: ISO 8601 timestamp; an empty string records the current time.
          ValidFor: How long the calibration stays current, in days.
          PerformedBy: Identity recorded with the calibration.

        Returns:
          Instrument: The updated self-state.
        """
        return await self._record("calibration", instrument, performed_at, valid_for, performed_by)

    @sila.UnobservableCommand(errors=(*CONTROL_ERRORS, InvalidRequest))
    async def record_qualification(self, instrument: str, performed_at: str, valid_for: ValidDays,
                                   performed_by: ClientName) -> InstrumentSelfState:
        """Record a completed qualification; the change is visible immediately through GetInstrumentStates.

        Args:
          Instrument: Instrument name from the gantry configuration.
          PerformedAt: ISO 8601 timestamp; an empty string records the current time.
          ValidFor: How long the qualification stays current, in days.
          PerformedBy: Identity recorded with the qualification.

        Returns:
          Instrument: The updated self-state.
        """
        return await self._record("qualification", instrument, performed_at, valid_for, performed_by)

    async def _record(self, kind, instrument, performed_at, valid_for, performed_by):
        command = "RecordCalibration" if kind == "calibration" else "RecordQualification"
        try:
            self.services.control.authorize(None, starts_run=False)
        except ControlError as error:
            self.control_error(error, command)
        try:
            self.services.records.record(kind, instrument, performed_at, valid_for, performed_by,
                                         known=self.services.instrument_names())
        except ValueError as error:
            raise_structured(self.journal, "invalid_request", str(error), command=command)
        for state in await self._states():
            if state.instrument == instrument:
                return state
        raise_structured(self.journal, "invalid_request", "instrument is not configured", command=command)


class FaultInjection(_Base):
    """Deterministic fault scenarios for mock-only deployments (fault_injection: true).

    Faults act at the CubOS API boundary, so every other feature behaves exactly as it
    would against a real fault.
    """

    def _require(self, command: str):
        if self.services.faults is None:
            raise_structured(self.journal, "fault_injection_disabled", "fault injection is disabled", command=command)
        return self.services.faults

    @sila.UnobservableCommand(errors=(FaultInjectionDisabled,))
    async def list_fault_scenarios(self) -> str:
        """Return the supported scenarios and operations.

        Returns:
          ScenariosJson: Scenario descriptions and the operations each can target.
        """
        self._require("ListFaultScenarios")
        return _json({"scenarios": SCENARIOS, "operations": list(OPERATIONS)})

    @sila.UnobservableCommand(errors=(FaultInjectionDisabled, InvalidRequest, *CONTROL_ERRORS))
    async def inject_fault(
        self,
        scenario: Annotated[str, sila.constraints.Set(list(SCENARIOS))],
        operation: Annotated[str, sila.constraints.Set(list(OPERATIONS))],
        count: Annotated[int, sila.constraints.MinimalInclusive(1), sila.constraints.MaximalInclusive(100)],
    ) -> None:
        """Arm a fault for the next Count calls of an operation.

        Args:
          Scenario: Fault scenario from ListFaultScenarios.
          Operation: Backend operation the fault applies to, or any.
          Count: Number of calls that fail.
        """
        injector = self._require("InjectFault")
        if scenario == "lock_conflict":
            try:
                self.services.fault_session = self.services.control.acquire("fault-injector", 3600)
            except ControlError as error:
                self.control_error(error, "InjectFault")
            self.services.monitor.notify()
            return
        try:
            injector.inject(scenario, operation, count)
        except ValueError as error:
            raise_structured(self.journal, "invalid_request", str(error), command="InjectFault")

    @sila.UnobservableCommand(errors=(FaultInjectionDisabled,))
    async def clear_faults(self) -> str:
        """Disarm all faults, release an injected lock conflict, and return what was triggered.

        Returns:
          TriggeredJson: Faults that fired since the last ClearFaults.
        """
        injector = self._require("ClearFaults")
        injector.clear()
        session = self.services.fault_session
        if session is not None:
            try:
                self.services.control.release(session.token)
            except ControlError:
                pass
            self.services.fault_session = None
        triggered, injector.triggered = injector.triggered, []
        self.services.monitor.notify()
        return _json(triggered)

