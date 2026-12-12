"""Deterministic, mock-only fault scenarios applied at the CubOS API boundary."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from .errors import BackendError


SCENARIOS: dict[str, str] = {
    "timeout": "The API does not answer within request_timeout_s; the call fails as BackendUnavailable.",
    "disconnect": "The API connection drops immediately; the call fails as BackendUnavailable.",
    "busy": "The API reports another run in progress; the call fails as CubBusy.",
    "ack_lost": "Submission reaches CubOS but its response is lost; re-sending the same RunId re-attaches without a second run.",
    "interrupted_result": "Result transfer is cut off; the call fails as BackendUnavailable and the persisted result is untouched.",
    "lock_conflict": "Another client ('fault-injector') holds the control session until released or force-released.",
}

OPERATIONS = ("submit", "get_run", "get_events", "list_runs", "get_artifact", "get_artifact_details", "status", "any")


@dataclass
class Fault:
    kind: str
    operation: str
    remaining: int


class FaultInjector:
    def __init__(self, timeout_s: float):
        self.timeout_s = timeout_s
        self.faults: list[Fault] = []
        self.triggered: list[dict[str, Any]] = []

    def inject(self, kind: str, operation: str, count: int) -> None:
        if kind not in SCENARIOS or kind == "lock_conflict":
            raise ValueError(f"unknown fault scenario {kind!r}")
        if operation not in OPERATIONS:
            raise ValueError(f"unknown operation {operation!r}")
        if kind == "ack_lost" and operation != "submit":
            raise ValueError("ack_lost applies only to submit")
        if kind == "interrupted_result" and operation not in ("get_run", "get_artifact", "get_artifact_details"):
            raise ValueError("interrupted_result applies only to result retrieval")
        self.faults.append(Fault(kind, operation, count))

    def clear(self) -> None:
        self.faults.clear()

    def take(self, operation: str) -> Fault | None:
        for fault in self.faults:
            if fault.operation in (operation, "any"):
                fault.remaining -= 1
                if fault.remaining <= 0:
                    self.faults.remove(fault)
                self.triggered.append({"kind": fault.kind, "operation": operation})
                return fault
        return None

    async def before(self, fault: Fault | None) -> None:
        if fault is None:
            return
        if fault.kind == "timeout":
            await asyncio.sleep(self.timeout_s)
            raise BackendError("unavailable", "injected fault: CubOS API request timed out")
        if fault.kind == "disconnect":
            raise BackendError("unavailable", "injected fault: CubOS API connection dropped")
        if fault.kind == "busy":
            raise BackendError("busy", "injected fault: CubOS runtime is busy")
        if fault.kind == "interrupted_result":
            raise BackendError("unavailable", "injected fault: result transfer interrupted; retry retrieval")


class FaultyBackend:
    """Wraps CubOSBackend; every public call passes through the fault plan."""

    def __init__(self, backend, injector: FaultInjector):
        self._backend = backend
        self.injector = injector

    def __getattr__(self, name):
        return getattr(self._backend, name)

    async def _call(self, operation: str, method: str, *args, **kwargs):
        fault = self.injector.take(operation)
        await self.injector.before(fault if fault is None or fault.kind != "ack_lost" else None)
        result = await getattr(self._backend, method)(*args, **kwargs)
        if fault is not None and fault.kind == "ack_lost":
            raise BackendError("unavailable", "injected fault: submission response lost after CubOS accepted it")
        return result

    async def execute_protocol(self, *args, **kwargs):
        return await self._call("submit", "execute_protocol", *args, **kwargs)

    async def get_run(self, *args, **kwargs):
        return await self._call("get_run", "get_run", *args, **kwargs)

    async def get_events(self, *args, **kwargs):
        return await self._call("get_events", "get_events", *args, **kwargs)

    async def list_runs(self, *args, **kwargs):
        return await self._call("list_runs", "list_runs", *args, **kwargs)

    async def get_artifact(self, *args, **kwargs):
        return await self._call("get_artifact", "get_artifact", *args, **kwargs)

    async def get_artifact_details(self, *args, **kwargs):
        return await self._call("get_artifact_details", "get_artifact_details", *args, **kwargs)

    async def status(self, *args, **kwargs):
        return await self._call("status", "status", *args, **kwargs)
