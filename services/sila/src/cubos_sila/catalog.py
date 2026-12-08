"""Machine-readable contracts: error codes, recovery taxonomy, quantities, and states."""

from __future__ import annotations

from typing import Any


CATALOG_VERSION = "1"

RECOVERY_CATEGORIES: dict[str, str] = {
    "retry_same_request": "Repeating the identical request is safe; RunId submission is idempotent.",
    "inspect_then_retry": "The outcome is uncertain. Query the run by RunId first; resubmitting the same RunId never starts a second run.",
    "wait_and_retry": "A resource is busy or owned by another client. Wait for the active run or control session to end, then retry.",
    "fix_request": "The request is invalid. Change its parameters before retrying.",
    "reacquire_control": "The control session is missing, expired, or held by someone else. Acquire control before commanding the instrument.",
    "operator_intervention": "A person must inspect the instrument or configuration before further runs. CubOS never homes, moves, or resumes automatically.",
    "operator_decision": "The run ended because it was asked to. Decide whether to start a new run with a new RunId.",
}

_ERRORS: list[tuple[str, str, str, str, tuple[str, ...], str]] = [
    # code, SiLA defined error, category, recovery category, allowed next actions, description
    ("invalid_protocol", "InvalidProtocol", "request", "fix_request",
     ("ProtocolExecution.ListProtocols",), "The named preset is unknown or its bundle is invalid."),
    ("busy", "CubBusy", "availability", "wait_and_retry",
     ("RunRecovery.GetActiveRun", "RunRecovery.ObserveRun", "retry with the same RunId after the active run ends"),
     "The CubOS runtime is already running another run or the control session is held by another client."),
    ("auth", "BackendAuthenticationFailed", "configuration", "operator_intervention",
     ("fix the SiLA service's CubOS API credentials",), "The CubOS API rejected this service's credentials."),
    ("unavailable", "BackendUnavailable", "communication", "inspect_then_retry",
     ("RunResults.GetRun with the same RunId", "ProtocolExecution.ExecuteProtocol with the same RunId", "ApplianceState.GetStatus"),
     "The CubOS API did not answer in time or returned an invalid response."),
    ("unknown_run", "UnknownRun", "request", "fix_request",
     ("RunRecovery.ListRuns",), "No run with that RunId is persisted."),
    ("unknown_artifact", "UnknownArtifact", "request", "fix_request",
     ("RunResults.GetArtifacts",), "The artifact does not belong to the run."),
    ("invalid_request", "InvalidRequest", "request", "fix_request",
     (), "A parameter or the server configuration prevents the operation."),
    ("conflict", "RunConflict", "request", "fix_request",
     ("RunResults.GetRun with the same RunId", "submit with a new RunId"),
     "The RunId already belongs to a different submission."),
    ("artifact_too_large", "ArtifactTooLarge", "resource", "operator_intervention",
     ("raise max_artifact_bytes in the SiLA service configuration",),
     "The artifact exceeds the configured transfer limit."),
    ("run_failed", "RunFailed", "execution", "operator_intervention",
     ("RunResults.GetRun", "RunData.GetRunData", "inspect the instrument", "submit with a new RunId"),
     "CubOS recorded a failed run; RunData.GetRunData returns its failure code."),
    ("run_cancelled", "RunCancelled", "execution", "operator_decision",
     ("RunResults.GetRun", "submit with a new RunId"), "CubOS confirmed the run was cancelled."),
    ("control_locked", "ControlLocked", "access", "wait_and_retry",
     ("ControlSession.GetControlState", "wait for release or lease expiry", "ControlSession.ForceReleaseControl (attributed)"),
     "Another client holds the control session."),
    ("invalid_control_token", "InvalidControlToken", "access", "reacquire_control",
     ("ControlSession.AcquireControl",), "The control token is not the active session's token."),
    ("control_loss_latched", "ControlLossLatched", "access", "operator_intervention",
     ("ControlSession.GetControlState", "ControlSession.AcquireControl", "ControlSession.AcknowledgeLoss"),
     "A control session was lost and nobody has acknowledged it; new runs are refused until then."),
    ("fault_injection_disabled", "FaultInjectionDisabled", "configuration", "fix_request",
     (), "Fault injection is only available in mock-only deployments with fault_injection: true."),
]

# code -> (transience, execution effect, post-error device state)
_TAXONOMY: dict[str, tuple[str, str, str]] = {
    "invalid_protocol": ("permanent", "not_executed", "unchanged"),
    "busy": ("transient", "not_executed", "busy"),
    "auth": ("permanent", "not_executed", "unchanged"),
    "unavailable": ("transient", "unknown", "unknown"),
    "unknown_run": ("permanent", "not_executed", "unchanged"),
    "unknown_artifact": ("permanent", "not_executed", "unchanged"),
    "invalid_request": ("permanent", "not_executed", "unchanged"),
    "conflict": ("permanent", "not_executed", "unchanged"),
    "artifact_too_large": ("permanent", "not_executed", "unchanged"),
    "run_failed": ("permanent", "partially_executed", "see_failure_code"),
    "run_cancelled": ("permanent", "partially_executed", "stopped_or_unknown"),
    "control_locked": ("transient", "not_executed", "unchanged"),
    "invalid_control_token": ("permanent", "not_executed", "unchanged"),
    "control_loss_latched": ("permanent", "not_executed", "unchanged"),
    "fault_injection_disabled": ("permanent", "not_executed", "unchanged"),
}

ERROR_CATALOG: dict[str, dict[str, Any]] = {
    code: {
        "code": code, "sila_error": sila_error, "category": category,
        "transience": _TAXONOMY[code][0], "execution_effect": _TAXONOMY[code][1],
        "post_error_device_state": _TAXONOMY[code][2], "recovery_involves_motion": False,
        "recovery_category": recovery, "allowed_next_actions": list(actions), "description": description,
    }
    for code, sila_error, category, recovery, actions, description in _ERRORS
}

_RUN_FAILURES: list[tuple[str, str, str, tuple[str, ...]]] = [
    # API run failure code, category, recovery category, next actions
    ("gantry_not_connected", "controller", "operator_intervention", ("connect the controller from the operator UI", "submit with a new RunId")),
    ("gantry_alarm", "controller", "operator_intervention", ("clear the alarm and home at the instrument", "submit with a new RunId")),
    ("motion_out_of_bounds", "validation", "fix_request", ("correct the protocol or deck", "submit with a new RunId")),
    ("feed_hold_timeout", "controller", "operator_intervention", ("confirm the gantry has stopped", "inspect the deck")),
    ("controller_health_check_failed", "controller", "operator_intervention", ("inspect the controller connection",)),
    ("controller_error", "controller", "operator_intervention", ("inspect the controller",)),
    ("instrument_error", "instrument", "operator_intervention", ("inspect the instrument", "submit with a new RunId")),
    ("protocol_invalid", "validation", "fix_request", ("correct the protocol",)),
    ("protocol_execution_error", "execution", "operator_intervention", ("RunData.GetRunData", "inspect the deck")),
    ("fluid_state_error", "state", "operator_intervention", ("reconcile fluid state",)),
    ("tip_state_error", "state", "operator_intervention", ("reconcile tip state",)),
    ("cap_state_error", "state", "operator_intervention", ("reconcile cap state",)),
    ("timeout", "communication", "operator_intervention", ("inspect the instrument", "submit with a new RunId")),
    ("connection_lost", "communication", "operator_intervention", ("restore the connection", "inspect the deck")),
    ("io_error", "communication", "operator_intervention", ("inspect storage and connections",)),
    ("internal_error", "internal", "operator_intervention", ("RunResults.GetArtifact error.txt", "report the failure")),
    ("run_interrupted_by_restart", "interruption", "operator_intervention", ("inspect the deck; motion state at interruption is unknown", "submit with a new RunId")),
    ("run_cancelled", "cancellation", "operator_decision", ("submit with a new RunId",)),
]

_MOTION_RECOVERY = {"gantry_alarm", "feed_hold_timeout", "gantry_not_connected", "run_interrupted_by_restart"}
_TRANSIENT_FAILURES = {"timeout", "connection_lost"}

RUN_FAILURE_CATALOG: dict[str, dict[str, Any]] = {
    code: {
        "code": code, "category": category,
        "transience": "transient" if code in _TRANSIENT_FAILURES else "permanent",
        "execution_effect": "not_executed" if category == "validation" else "partially_executed",
        "post_error_device_state": "unknown" if category in {"controller", "communication", "interruption", "internal"}
        else "stopped" if category in {"instrument", "cancellation", "execution", "state"} else "unchanged",
        "recovery_involves_motion": code in _MOTION_RECOVERY,
        "recovery_category": recovery, "allowed_next_actions": list(actions),
    }
    for code, category, recovery, actions in _RUN_FAILURES
}


def describe_error(code: str) -> dict[str, Any]:
    return ERROR_CATALOG.get(code) or ERROR_CATALOG["unavailable"]


def describe_failure(code: str | None) -> dict[str, Any]:
    if code and code in RUN_FAILURE_CATALOG:
        return RUN_FAILURE_CATALOG[code]
    return {"code": code or "not_reported", "category": "unknown", "transience": "unknown",
            "execution_effect": "unknown", "post_error_device_state": "unknown", "recovery_involves_motion": False,
            "recovery_category": "operator_intervention",
            "allowed_next_actions": ["RunResults.GetRun", "inspect the instrument"]}


def error_catalog() -> dict[str, Any]:
    return {
        "schema": "cubos.sila.error-catalog/v1",
        "catalog_version": CATALOG_VERSION,
        "recovery_categories": RECOVERY_CATEGORIES,
        "taxonomy_fields": {
            "transience": "transient (may clear without intervention) or permanent",
            "execution_effect": "not_executed, partially_executed, or unknown",
            "post_error_device_state": "state of the instrument after the error, or unknown",
            "recovery_involves_motion": "true when recovery requires a person to move or home the gantry; CubOS never does it automatically",
        },
        "errors": list(ERROR_CATALOG.values()),
        "run_failures": list(RUN_FAILURE_CATALOG.values()),
    }


def _quantity(measurement_type, field, quantity, unit, *, data_type="real", minimum=None, maximum=None, nullable=False,
              notes="", quality_threshold=None):
    return {
        "measurement_type": measurement_type,
        "field": field,
        "quantity": quantity,
        "unit_ucum": unit,
        "unit_status": "declared" if unit is not None else "not_declared",
        "data_type": data_type,
        "representation": {"real": "IEEE 754 binary64", "real_array": "array of IEEE 754 binary64",
                           "integer": "signed 64-bit integer"}.get(data_type, data_type),
        "resolution": None,
        "resolution_status": "not_reported_by_driver",
        "minimum": minimum,
        "maximum": maximum,
        "nullable": nullable,
        "quality_threshold": quality_threshold,
        "notes": notes,
    }


QUANTITIES: list[dict[str, Any]] = [
    _quantity("filmetrics_thickness", "thickness_nm", "film thickness", "nm", minimum=0.0, nullable=True,
              notes="null when the instrument returned no fit"),
    _quantity("filmetrics_thickness", "goodness_of_fit", "fit quality", "1", minimum=0.0, maximum=1.0, nullable=True,
              quality_threshold=0.6, notes="CubOS treats values below quality_threshold as invalid measurements"),
    _quantity("uvvis_spectrum", "wavelengths", "wavelength", "nm", data_type="real_array", minimum=0.0),
    _quantity("uvvis_spectrum", "intensities", "detector intensity", None, data_type="real_array",
              notes="raw detector counts; the vendor driver does not declare a unit"),
    _quantity("uvvis_spectrum", "integration_time_s", "integration time", "s", minimum=0.0),
    _quantity("uv_curing_exposure", "intensity_percent", "lamp intensity setpoint", "%", minimum=0.0, maximum=100.0),
    _quantity("uv_curing_exposure", "exposure_time_s", "exposure duration", "s", minimum=0.0),
    _quantity("uv_curing_exposure", "timestamp", "exposure time (Unix epoch, UTC)", "s"),
    _quantity("asmi_indentation", "z_positions_mm", "indenter Z position (deck frame)", "mm", data_type="real_array"),
    _quantity("asmi_indentation", "raw_forces_n", "raw force", "N", data_type="real_array"),
    _quantity("asmi_indentation", "corrected_forces_n", "baseline-corrected force", "N", data_type="real_array"),
    _quantity("asmi_indentation", "sample_timestamps", "sample time (Unix epoch, UTC)", "s", data_type="real_array"),
]
for _technique in ("ocp", "ca", "cp", "cv"):
    _kind = f"potentiostat_{_technique}"
    QUANTITIES.append(_quantity(_kind, "time_s", "elapsed time", "s", data_type="real_array", minimum=0.0))
    QUANTITIES.append(_quantity(_kind, "voltage_v", "cell potential", "V", data_type="real_array"))
    if _technique != "ocp":
        QUANTITIES.append(_quantity(_kind, "current_a", "cell current", "A", data_type="real_array"))
    if _technique in ("ocp", "ca", "cp"):
        QUANTITIES.append(_quantity(_kind, "sample_period_s", "sample period", "s", minimum=0.0))
        QUANTITIES.append(_quantity(_kind, "duration_s", "duration", "s", minimum=0.0))
QUANTITIES += [
    _quantity("potentiostat_ca", "step_potential_v", "step potential", "V"),
    _quantity("potentiostat_cp", "step_current_a", "step current", "A"),
    _quantity("potentiostat_cv", "scan_rate_v_s", "scan rate", "V/s", minimum=0.0),
    _quantity("potentiostat_cv", "step_size_v", "step size", "V", minimum=0.0),
    _quantity("potentiostat_cv", "cycles", "cycle count", "1", data_type="integer", minimum=1),
]

PARAMETERS: list[dict[str, Any]] = [
    {"feature": "ControlSession", "command": "AcquireControl", "parameter": "LeaseTimeout", "unit_ucum": "s",
     "data_type": "integer", "minimum": 1, "maximum": 3600, "resolution": 1},
    {"feature": "FaultInjection", "command": "InjectFault", "parameter": "Count", "unit_ucum": "1",
     "data_type": "integer", "minimum": 1, "maximum": 100, "resolution": 1},
    {"feature": "RunRecovery", "command": "ListRuns", "parameter": "Limit", "unit_ucum": "1",
     "data_type": "integer", "minimum": 1, "maximum": 1000, "resolution": 1},
    {"feature": "ProtocolExecution", "command": "ExecuteProtocol", "parameter": "RunId", "unit_ucum": None,
     "data_type": "string", "pattern": "[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"},
]


def quantity_contract() -> dict[str, Any]:
    return {
        "schema": "cubos.sila.quantity-contract/v1",
        "catalog_version": CATALOG_VERSION,
        "unit_system": "UCUM (case-sensitive); unit_ucum null means the driver declares no unit",
        "quantities": QUANTITIES,
        "parameters": PARAMETERS,
        "protocol_parameters": "Preset protocol parameters are fixed per preset bundle; heights are millimetres in the CubOS deck frame (docs/protocol-yaml.md).",
    }


def _matches(value: dict[str, Any]) -> str | None:
    keys = set(value)
    best, best_count = None, 0
    for measurement_type in {item["measurement_type"] for item in QUANTITIES}:
        fields = {item["field"] for item in QUANTITIES if item["measurement_type"] == measurement_type}
        required = fields - {"timestamp", "sample_period_s", "duration_s", "step_potential_v", "step_current_a",
                             "scan_rate_v_s", "step_size_v", "cycles", "integration_time_s", "sample_timestamps"}
        if required and required <= keys and len(fields & keys) > best_count:
            best, best_count = measurement_type, len(fields & keys)
    return best


def _quality_flags(value: dict[str, Any], descriptors: dict[str, dict[str, Any]]) -> list[str]:
    flags = []
    for field, descriptor in descriptors.items():
        if field not in value:
            continue
        item = value[field]
        numbers = item if isinstance(item, list) else [item]
        if item is None or any(number is None for number in numbers):
            flags.append(f"{field}:missing_value")
            continue
        numeric = [n for n in numbers if isinstance(n, (int, float)) and not isinstance(n, bool)]
        low, high = descriptor["minimum"], descriptor["maximum"]
        if any((low is not None and n < low) or (high is not None and n > high) for n in numeric):
            flags.append(f"{field}:out_of_range")
        threshold = descriptor.get("quality_threshold")
        if threshold is not None and any(n < threshold for n in numeric):
            flags.append(f"{field}:below_quality_threshold")
    return flags


def extract_measurements(result: Any) -> list[dict[str, Any]]:
    """Find recognised measurement payloads in a run result; unknown fields stay explicit."""
    found: list[dict[str, Any]] = []

    def visit(value: Any, path: str) -> None:
        if isinstance(value, dict):
            measurement_type = _matches(value)
            if measurement_type is not None:
                descriptors = {item["field"]: item for item in QUANTITIES if item["measurement_type"] == measurement_type}
                values = []
                for key, item in value.items():
                    descriptor = descriptors.get(key)
                    values.append({
                        "field": key,
                        "value": item,
                        "unit_ucum": descriptor["unit_ucum"] if descriptor else None,
                        "unit_status": descriptor["unit_status"] if descriptor else "not_in_contract",
                        "resolution_status": "not_reported_by_driver" if descriptor else "not_in_contract",
                    })
                found.append({"measurement_type": measurement_type, "path": path, "values": values,
                              "quality_flags": _quality_flags(value, descriptors)})
                return
            for key, item in value.items():
                visit(item, f"{path}.{key}")
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}[{index}]")

    visit(result, "result")
    return found


RUN_STATES: dict[str, str] = {
    "queued": "Accepted and persisted; execution has not started.",
    "running": "The protocol engine is executing steps.",
    "cancel_requested": "Cancellation was requested; mounted instrument calls may still finish.",
    "succeeded": "Terminal. All steps completed; results are persisted.",
    "failed": "Terminal. See failure.code; partial step results stay in events.jsonl.",
    "cancelled": "Terminal. Cancellation was confirmed.",
}

RUN_TRANSITIONS: list[tuple[str, str, str]] = [
    ("queued", "running", "execution thread started"),
    ("queued", "failed", "API restarted before execution started"),
    ("running", "succeeded", "all steps completed"),
    ("running", "failed", "a step raised an error, or the API restarted"),
    ("running", "cancel_requested", "CancelRun accepted"),
    ("cancel_requested", "cancelled", "execution stopped after cancellation"),
    ("cancel_requested", "succeeded", "the last step finished before cancellation took effect"),
    ("cancel_requested", "failed", "the API restarted before cancellation was confirmed"),
]

READINESS_STATES: dict[str, str] = {
    "ready": "The API is healthy, nothing is running, and no control loss is latched.",
    "busy": "A run owns execution (see ActiveRunId).",
    "not_ready": "Reachable but blocked, for example by a latched control loss.",
    "degraded": "The API answered but reported unhealthy storage or schema checks.",
    "unavailable": "The CubOS API did not answer the last status poll.",
    "unknown": "The cached status is older than status_stale_after_s or was never observed.",
}

MOTION_STATES: dict[str, str] = {
    "active": "The controller reports Run, Jog, or Home.",
    "stopped": "The controller reports Idle, Hold, Alarm, Door, or Sleep.",
    "unknown": "No controller connection, the API is unreachable, or the controller status is unrecognised. Mock runs move nothing physical.",
}


def state_model() -> dict[str, Any]:
    return {
        "schema": "cubos.sila.state-model/v1",
        "run_states": RUN_STATES,
        "run_transitions": [{"from": a, "to": b, "trigger": why} for a, b, why in RUN_TRANSITIONS],
        "readiness_states": READINESS_STATES,
        "motion_states": MOTION_STATES,
        "readiness_recovery": [
            {"from": "unavailable", "to": "ready", "action": "restore the CubOS API; status polling resumes automatically"},
            {"from": "degraded", "to": "ready", "action": "fix storage or schema checks reported by /api/v1/health"},
            {"from": "busy", "to": "ready", "action": "the active run reaches a terminal state, or CancelRun"},
            {"from": "not_ready", "to": "ready", "action": "AcquireControl then AcknowledgeLoss"},
            {"from": "unknown", "to": "ready", "action": "a fresh status poll succeeds"},
        ],
        "activity_sources": {
            "command": "busy with active_run_id set: a client-started run",
            "internal": "none; CubOS has no autonomous warm-up or self-calibration activity",
        },
        "control_loss_states": {
            "none": "No unacknowledged control loss.",
            "lost": "A control session's lease expired. Latched until AcknowledgeLoss; new runs are refused.",
        },
    }
