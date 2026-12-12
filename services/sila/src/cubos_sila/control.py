"""Control-session ownership, lease expiry, and latched control-loss state."""

from __future__ import annotations

from dataclasses import dataclass
import secrets
import time
from typing import Any, Callable

from .catalog import RECOVERY_CATEGORIES
from .journal import utc_iso


class ControlError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class _Session:
    token: str
    owner: str
    lease_timeout_s: float
    acquired_at: float
    last_heartbeat_at: float
    last_heartbeat_mono: float


class ControlSessionManager:
    """Single owner at a time; a missed heartbeat latches a loss until acknowledged.

    Loss handling never moves hardware: the optional cancel_active_run action
    uses the existing CubOS cancel path (a feed hold on hardware runs).
    """

    def __init__(
        self, *, lease_timeout_s: float, loss_action: str = "observe", required: bool = False,
        monotonic: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
    ):
        self.default_lease_timeout_s = lease_timeout_s
        self.loss_action = loss_action
        self.required = required
        self._monotonic = monotonic
        self._wall = wall
        self._session: _Session | None = None
        self._loss: dict[str, Any] | None = None
        self._listeners: list[Callable[[], None]] = []
        self.audit: list[dict[str, Any]] = []
        self.on_loss: Callable[[dict[str, Any]], None] | None = None
        self.active_run_provider: Callable[[], str] | None = None

    def add_listener(self, callback: Callable[[], None]) -> None:
        self._listeners.append(callback)

    def _changed(self, event: str, **details: Any) -> None:
        self.audit.append({"event": event, "at": utc_iso(self._wall()), **details})
        del self.audit[:-200]
        for callback in list(self._listeners):
            callback()

    def check(self, active_run_id: str | None = None) -> dict[str, Any] | None:
        """Latch a loss if the current lease expired; returns the new loss, if any."""
        session = self._session
        if session is None or self._monotonic() - session.last_heartbeat_mono <= session.lease_timeout_s:
            return None
        if active_run_id is None and self.active_run_provider is not None:
            active_run_id = self.active_run_provider()
        self._session = None
        self._loss = {
            "detected_at": utc_iso(self._wall()),
            "owner": session.owner,
            "last_heartbeat_at": utc_iso(session.last_heartbeat_at),
            "lease_timeout_s": session.lease_timeout_s,
            "run_id_at_loss": active_run_id or "",
            "loss_action": self.loss_action,
            "action_taken": "none",
        }
        self._changed("control_lost", owner=session.owner, run_id=active_run_id or "")
        if self.on_loss is not None:
            self.on_loss(dict(self._loss))
        return self._loss

    def record_loss_action(self, action_taken: str) -> None:
        if self._loss is not None:
            self._loss["action_taken"] = action_taken
            self._changed("loss_action", action_taken=action_taken)

    def acquire(self, owner: str, lease_timeout_s: float | None = None) -> _Session:
        self.check()
        if self._session is not None:
            raise ControlError("control_locked", f"control is held by {self._session.owner!r}")
        now, mono = self._wall(), self._monotonic()
        lease = float(lease_timeout_s or self.default_lease_timeout_s)
        self._session = _Session(secrets.token_urlsafe(24), owner, lease, now, now, mono)
        self._changed("acquired", owner=owner, lease_timeout_s=lease)
        return self._session

    def _require(self, token: str) -> _Session:
        self.check()
        session = self._session
        if session is None or not secrets.compare_digest(session.token, token or ""):
            raise ControlError("invalid_control_token", "the control token does not match an active session")
        return session

    def renew(self, token: str) -> _Session:
        session = self._require(token)
        session.last_heartbeat_at, session.last_heartbeat_mono = self._wall(), self._monotonic()
        return session

    def release(self, token: str) -> None:
        session = self._require(token)
        self._session = None
        self._changed("released", owner=session.owner)

    def force_release(self, requested_by: str, reason: str) -> str:
        self.check()
        previous = self._session.owner if self._session else ""
        self._session = None
        self._changed("force_released", owner=previous, requested_by=requested_by, reason=reason)
        return previous

    def acknowledge_loss(self, token: str, note: str = "") -> None:
        session = self._require(token)
        if self._loss is None:
            return
        self._changed("loss_acknowledged", owner=session.owner, note=note, loss=dict(self._loss))
        self._loss = None

    def authorize(self, token: str | None, *, starts_run: bool) -> None:
        """Gate a command; legacy commands pass token=None."""
        self.check()
        if starts_run and self._loss is not None:
            raise ControlError("control_loss_latched", "a control loss is latched; acknowledge it before starting runs")
        if self._session is None:
            if token:
                raise ControlError("invalid_control_token", "no control session is active")
            if self.required:
                raise ControlError("invalid_control_token", "this deployment requires a control session")
            return
        if token is None:
            raise ControlError("control_locked", f"control is held by {self._session.owner!r}")
        self._require(token)
        self.renew(token)

    @property
    def loss(self) -> dict[str, Any] | None:
        return dict(self._loss) if self._loss else None

    def state(self, *, motion_state: str = "unknown", active_run_id: str = "") -> dict[str, Any]:
        self.check(active_run_id)
        session, loss = self._session, self._loss
        if loss is not None:
            recovery = "operator_intervention"
            actions = ["GetControlState", "RunRecovery.ObserveRun or RunResults.GetRun for run_id_at_loss",
                       "inspect the instrument (motion state is reported, not guaranteed)",
                       "AcquireControl", "AcknowledgeLoss"]
        elif session is not None:
            recovery = "wait_and_retry"
            actions = ["wait for release or lease expiry", "ForceReleaseControl (attributed)"]
        else:
            recovery = "retry_same_request"
            actions = ["AcquireControl", "ProtocolExecution.ExecuteProtocol"]
        remaining = 0.0
        if session is not None:
            remaining = max(0.0, session.lease_timeout_s - (self._monotonic() - session.last_heartbeat_mono))
        return {
            "held": session is not None,
            "owner": session.owner if session else "",
            "acquired_at": utc_iso(session.acquired_at) if session else "",
            "last_heartbeat_at": utc_iso(session.last_heartbeat_at) if session else "",
            "lease_timeout_s": session.lease_timeout_s if session else self.default_lease_timeout_s,
            "lease_remaining_s": round(remaining, 3),
            "control_required": self.required,
            "loss_state": "lost" if loss else "none",
            "loss": loss or {},
            "configured_loss_action": self.loss_action,
            "motion_state": motion_state,
            "recovery_category": recovery,
            "recovery_description": RECOVERY_CATEGORIES[recovery],
            "allowed_next_actions": actions,
        }
