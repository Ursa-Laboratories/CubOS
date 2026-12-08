"""Persistent structured error journal and clock semantics."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any

from .catalog import describe_error


log = logging.getLogger(__name__)

CLOCK_SEMANTICS = (
    "Timestamps are UTC from the SiLA host's realtime clock, RFC 3339 with millisecond precision and a Z suffix. "
    "The clock can be stepped by NTP; order records by Sequence, which is strictly increasing and survives restarts "
    "when state_dir is configured. CubOS API run timestamps come from the API host's clock (the same host on the appliance)."
)


def utc_now() -> str:
    return utc_iso(time.time())


def utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clock_status() -> dict[str, Any]:
    sync, source = "unknown", "unavailable"
    timedatectl = shutil.which("timedatectl")
    if timedatectl:
        try:
            output = subprocess.run(
                [timedatectl, "show", "-p", "NTPSynchronized", "--value"],
                capture_output=True, text=True, timeout=1.0, check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            output = ""
        if output in {"yes", "no"}:
            sync, source = ("synchronized" if output == "yes" else "unsynchronized"), "timedatectl"
    return {
        "server_time": utc_now(),
        "time_source": "system_realtime_clock",
        "timezone": "UTC",
        "format": "RFC 3339, millisecond precision, Z suffix",
        "sync_status": sync,
        "sync_status_source": source,
        "ordering": "Sequence",
        "semantics": CLOCK_SEMANTICS,
    }


class ErrorJournal:
    def __init__(self, path: Path | None = None, *, server_uuid: str = "", capacity: int = 1000):
        self._path = path
        self._server_uuid = server_uuid
        self._records: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._sequence = 0
        self._lock = threading.Lock()
        self._listeners: list = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._load(path)

    def _load(self, path: Path) -> None:
        if not path.is_file():
            return
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
                sequence = int(record["sequence"])
            except (ValueError, KeyError, TypeError):
                log.warning("skipping unreadable error journal line")
                continue
            self._records.append(record)
            self._sequence = max(self._sequence, sequence)

    @property
    def last_sequence(self) -> int:
        return self._sequence

    def add_listener(self, callback) -> None:
        self._listeners.append(callback)

    def record(
        self, code: str, message: str, *, command: str, run_id: str | None = None,
        origin: str = "cubos_api", details: dict[str, Any] | None = None, injected: bool = False,
    ) -> dict[str, Any]:
        info = describe_error(code)
        with self._lock:
            self._sequence += 1
            record = {
                "sequence": self._sequence,
                "timestamp": utc_now(),
                "code": code,
                "sila_error": info["sila_error"],
                "category": info["category"],
                "recovery_category": info["recovery_category"],
                "allowed_next_actions": list(info["allowed_next_actions"]),
                "message": message,
                "command": command,
                "run_id": run_id or "",
                "origin": origin,
                "server_uuid": self._server_uuid,
                "injected": injected,
                "details": details or {},
            }
            self._records.append(record)
            if self._path is not None:
                try:
                    with self._path.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                        handle.flush()
                        os.fsync(handle.fileno())
                except OSError:
                    log.exception("could not persist error journal record")
        for callback in list(self._listeners):
            callback(record)
        return record

    def list(self, *, after: int = 0, run_id: str = "", limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            records = [
                record for record in self._records
                if record["sequence"] > after and (not run_id or record.get("run_id") == run_id)
            ]
        return records[:limit]
