"""Cached appliance status so status reads never wait on the CubOS API or hardware."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from .errors import BackendError
from .journal import utc_iso


log = logging.getLogger(__name__)

_ACTIVE_MOTION = ("run", "jog", "home")
_STOPPED_MOTION = ("idle", "hold", "alarm", "door", "sleep")


def motion_state(status: dict[str, Any]) -> str:
    position = status.get("position")
    if not isinstance(position, dict) or position.get("connected") is not True:
        return "unknown"
    text = str(position.get("status") or "").strip().lower()
    if text.startswith(_ACTIVE_MOTION):
        return "active"
    if text.startswith(_STOPPED_MOTION):
        return "stopped"
    return "unknown"


class StatusMonitor:
    def __init__(self, backend, control, *, refresh_interval_s: float, stale_after_s: float):
        self.backend = backend
        self.control = control
        self.refresh_interval_s = refresh_interval_s
        self.stale_after_s = stale_after_s
        self._snapshot: dict[str, Any] | None = None
        self._observed_mono: float | None = None
        self._task: asyncio.Task | None = None
        self._version = 0
        self._changed = asyncio.Event()
        self.on_loss = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="cubos-sila-status-monitor")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the monitor must keep polling
                log.exception("status refresh failed")
            await asyncio.sleep(self.refresh_interval_s)

    async def refresh(self) -> dict[str, Any]:
        try:
            status = await self.backend.status()
            reachable = True
        except BackendError as error:
            status, reachable = {"error": error.code}, False
        active = str(status.get("active_run_id") or "")
        loss = self.control.check(active)
        if loss is not None and self.on_loss is not None:
            await self.on_loss(loss)
        health = status.get("health") if isinstance(status.get("health"), dict) else {}
        reasons = []
        if not reachable or not status.get("api_available") and not health:
            readiness = "unavailable"
            reasons.append("cubos_api_unreachable")
        elif health.get("status") != "ok":
            readiness = "degraded"
            reasons.append("cubos_api_health_" + str(health.get("status") or "unknown"))
        elif active:
            readiness = "busy"
        elif self.control.loss is not None:
            readiness = "not_ready"
            reasons.append("control_loss_unacknowledged")
        else:
            readiness = "ready"
        connected = status.get("hardware_connected")
        snapshot = {
            "readiness": readiness,
            "operation_state": "running_protocol" if active else "idle" if reachable else "unknown",
            "active_run_id": active,
            "motion_state": motion_state(status),
            "hardware_connection": "connected" if connected is True else "disconnected" if connected is False else "unknown",
            "api_available": bool(status.get("api_available")) if reachable else False,
            "software_version": str((status.get("version") or {}).get("cubos_version") or "not_reported")
            if isinstance(status.get("version"), dict) else "not_reported",
            "reasons": reasons,
            "observed_at": utc_iso(time.time()),
        }
        comparable = {key: value for key, value in snapshot.items() if key != "observed_at"}
        previous = {key: value for key, value in (self._snapshot or {}).items() if key != "observed_at"}
        self._snapshot = snapshot
        self._observed_mono = time.monotonic()
        if comparable != previous:
            self.notify()
        return self.current()

    def notify(self) -> None:
        self._version += 1
        self._changed.set()
        self._changed = asyncio.Event()

    def current(self) -> dict[str, Any]:
        if self._snapshot is None or self._observed_mono is None:
            return {
                "readiness": "unknown", "operation_state": "unknown", "active_run_id": "",
                "motion_state": "unknown", "hardware_connection": "unknown", "api_available": False,
                "software_version": "not_reported", "reasons": ["status_not_yet_observed"],
                "observed_at": "", "age_ms": -1, "stale": True,
                "control_loss": "lost" if self.control.loss else "none",
            }
        age = time.monotonic() - self._observed_mono
        snapshot = dict(self._snapshot)
        snapshot["age_ms"] = int(age * 1000)
        snapshot["stale"] = age > self.stale_after_s
        snapshot["control_loss"] = "lost" if self.control.loss else "none"
        if snapshot["stale"]:
            snapshot["readiness"] = "unknown"
            snapshot["reasons"] = [*snapshot["reasons"], "status_stale"]
        elif snapshot["readiness"] == "ready" and self.control.loss is not None:
            snapshot["readiness"] = "not_ready"
            snapshot["reasons"] = [*snapshot["reasons"], "control_loss_unacknowledged"]
        return snapshot

    async def wait_changed(self, timeout: float) -> None:
        event = self._changed
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), timeout)
