"""Backend failures and the declared SiLA execution errors."""

import json


class BackendError(Exception):
    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class InvalidProtocol(Exception):
    """The named preset is unknown or its protocol bundle is invalid."""


class CubBusy(Exception):
    """The CubOS runtime is already performing an incompatible operation."""


class BackendAuthenticationFailed(Exception):
    """The CubOS API rejected this service's credentials."""


class BackendUnavailable(Exception):
    """The CubOS API could not be reached or returned an invalid response."""


class UnknownRun(Exception):
    """The run identifier is not present in CubOS persistence."""


class UnknownArtifact(Exception):
    """The requested artifact does not belong to the run."""


class InvalidRequest(Exception):
    """A request parameter or configuration prevents this operation."""


class RunConflict(Exception):
    """The run identifier is already associated with a different submission."""


class ArtifactTooLarge(Exception):
    """The artifact exceeds the configured transfer size limit."""


class RunFailed(Exception):
    """CubOS recorded a failed protocol run; retrieve GetRun for its details."""


class RunCancelled(Exception):
    """CubOS confirmed that the protocol run was cancelled."""


class ControlLocked(Exception):
    """Another client holds the control session; see ControlSession.GetControlState."""


class InvalidControlToken(Exception):
    """The control token does not belong to the active control session."""


class ControlLossLatched(Exception):
    """A control session was lost and not yet acknowledged; new runs are refused."""


class FaultInjectionDisabled(Exception):
    """Fault injection is disabled; it requires a mock-only deployment with fault_injection: true."""


BACKEND_ERRORS = (
    InvalidProtocol, CubBusy, BackendAuthenticationFailed, BackendUnavailable,
    UnknownRun, UnknownArtifact, InvalidRequest, RunConflict, ArtifactTooLarge,
)

ERROR_TYPES = dict(zip(
    ("invalid_protocol", "busy", "auth", "unavailable", "unknown_run",
     "unknown_artifact", "invalid_request", "conflict", "artifact_too_large"),
    BACKEND_ERRORS,
))


CONTROL_ERRORS = (ControlLocked, InvalidControlToken, ControlLossLatched)

ERROR_TYPES.update({
    "control_locked": ControlLocked,
    "invalid_control_token": InvalidControlToken,
    "control_loss_latched": ControlLossLatched,
    "fault_injection_disabled": FaultInjectionDisabled,
    "run_failed": RunFailed,
    "run_cancelled": RunCancelled,
})


def raise_structured(journal, code: str, message: str, *, command: str, run_id: str | None = None,
                     details: dict | None = None, structured: bool = True):
    """Journal the error, then raise its SiLA defined error.

    Structured features carry the journal record as the JSON error message;
    v1 features keep their original plain-text messages.
    """
    error_type = ERROR_TYPES.get(code, BackendUnavailable)
    if journal is None:
        raise error_type(message) from None
    injected = message.startswith("injected fault:")
    record = journal.record(code, message, command=command, run_id=run_id, details=details, injected=injected,
                            origin="sila_service" if code in {"control_locked", "invalid_control_token",
                                                              "control_loss_latched", "fault_injection_disabled"}
                            else "cubos_api")
    if structured:
        raise error_type(json.dumps(record, ensure_ascii=False, sort_keys=True)) from None
    raise error_type(message) from None


async def backend_call(awaitable, *, journal=None, command: str = "", run_id: str | None = None,
                       structured: bool = False):
    try:
        return await awaitable
    except BackendError as error:
        raise_structured(journal, error.code if error.code in ERROR_TYPES else "unavailable", str(error),
                         command=command, run_id=run_id,
                         details={"http_status": error.status_code} if error.status_code else None,
                         structured=structured)
