"""Crash-readable on-disk storage for versioned CubOS run resources."""

from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from pydantic import ValidationError

from cubos_api.models.runs import ArtifactInfo, RunEvent, RunRecord


log = logging.getLogger(__name__)


INPUT_ARTIFACTS = ("gantry.yaml", "deck.yaml", "protocol.yaml")
OUTPUT_ARTIFACTS = ("result.json", "error.txt", "events.jsonl", "run.json")
ALLOWED_ARTIFACTS = frozenset((*INPUT_ARTIFACTS, *OUTPUT_ARTIFACTS))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_MEDIA_TYPES = {
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".yaml": "application/yaml",
    ".txt": "text/plain",
}


def _fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass  # Directory fsync is unsupported on some platforms (e.g. Windows).
    finally:
        os.close(descriptor)


def _ends_without_newline(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                return False
            handle.seek(-1, os.SEEK_END)
            return handle.read(1) != b"\n"
    except OSError:
        return False


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)
    _fsync_directory(path.parent)


class RunStore:
    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir).expanduser().resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        # Last emitted sequence per run, so appending an event does not have
        # to re-read and re-parse the whole log to number it. A step-level
        # event stream emits ~2 events per protocol step (plus substeps), so
        # the previous count-the-file approach was O(n^2) in events -- on the
        # execution thread, between motion commands. Seeded lazily from disk
        # (see `_next_sequence`) so restarts and crash recovery stay correct;
        # events.jsonl remains the source of truth.
        self._sequence_cache: dict[str, int] = {}
        self._sequence_lock = threading.Lock()
        self._tail_checked: set[str] = set()

    def run_dir(self, run_id: str) -> Path:
        return self.base_dir / run_id

    def exists(self, run_id: str) -> bool:
        return (self.run_dir(run_id) / "run.json").is_file()

    def create(
        self,
        record: RunRecord,
        *,
        gantry_yaml: str,
        deck_yaml: str,
        protocol_yaml: str,
    ) -> RunRecord:
        directory = self.run_dir(record.run_id)
        directory.mkdir(parents=True, exist_ok=False)
        inputs = {
            "gantry.yaml": gantry_yaml,
            "deck.yaml": deck_yaml,
            "protocol.yaml": protocol_yaml,
        }
        for name, content in inputs.items():
            _atomic_write(directory / name, content)
        record.digests = {
            "gantry_sha256": sha256_text(gantry_yaml),
            "deck_sha256": sha256_text(deck_yaml),
            "protocol_sha256": sha256_text(protocol_yaml),
        }
        record.artifacts = list(INPUT_ARTIFACTS) + ["events.jsonl", "run.json"]
        self.write(record)
        self.append_event(record.run_id, state="queued", message="run accepted")
        return record

    def read(self, run_id: str) -> RunRecord | None:
        path = self.run_dir(run_id) / "run.json"
        if not path.is_file():
            return None
        return RunRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def write(self, record: RunRecord) -> None:
        _atomic_write(
            self.run_dir(record.run_id) / "run.json",
            record.model_dump_json(indent=2) + "\n",
        )

    def _next_sequence(self, run_id: str) -> int:
        """Return the next event sequence number for *run_id*.

        Cached in memory; seeded from the on-disk log the first time a run is
        touched by this process so a restart mid-run continues the numbering
        instead of colliding with existing events.
        """
        cached = self._sequence_cache.get(run_id)
        if cached is None:
            cached = len(self.events(run_id))
        cached += 1
        self._sequence_cache[run_id] = cached
        return cached

    def append_event(
        self,
        run_id: str,
        *,
        state: str,
        message: str,
        kind: str = "lifecycle",
        data: dict[str, Any] | None = None,
    ) -> RunEvent:
        path = self.run_dir(run_id) / "events.jsonl"
        # Sequence assignment and the append share one lock: the step
        # observer runs on the execution thread while the API thread can
        # still append lifecycle events (e.g. a cancel request).
        with self._sequence_lock:
            event = RunEvent(
                sequence=self._next_sequence(run_id),
                timestamp=time.time(),
                state=state,
                message=message,
                kind=kind,
                data=data,
            )
            with path.open("a", encoding="utf-8") as handle:
                if run_id not in self._tail_checked:
                    self._tail_checked.add(run_id)
                    if _ends_without_newline(path):
                        handle.write("\n")
                handle.write(event.model_dump_json() + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        return event

    def events(self, run_id: str) -> list[RunEvent]:
        path = self.run_dir(run_id) / "events.jsonl"
        if not path.is_file():
            return []
        events = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                events.append(RunEvent.model_validate_json(line))
            except ValidationError:
                # A crash mid-append leaves at most a torn final line.
                log.warning("skipping unreadable event line for run %s", run_id)
        return events

    def write_result(self, record: RunRecord, result: Any) -> None:
        path = self.run_dir(record.run_id) / "result.json"
        _atomic_write(path, json.dumps(result, indent=2, sort_keys=True, default=str) + "\n")
        if "result.json" not in record.artifacts:
            record.artifacts.append("result.json")

    def write_error(self, record: RunRecord, error: str) -> None:
        _atomic_write(self.run_dir(record.run_id) / "error.txt", error + "\n")
        if "error.txt" not in record.artifacts:
            record.artifacts.append("error.txt")

    def artifact_path(self, run_id: str, name: str) -> Path | None:
        if name not in ALLOWED_ARTIFACTS:
            return None
        path = self.run_dir(run_id) / name
        return path if path.is_file() else None

    def artifact_info(self, run_id: str) -> list[ArtifactInfo]:
        record = self.read(run_id)
        if record is None:
            return []
        details = []
        for name in record.artifacts:
            path = self.artifact_path(run_id, name)
            if path is None:
                continue
            content = path.read_bytes()
            suffix = path.suffix.lower()
            details.append(ArtifactInfo(
                name=name,
                size_bytes=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                media_type=_MEDIA_TYPES.get(suffix) or mimetypes.guess_type(name)[0] or "application/octet-stream",
                modified_at=path.stat().st_mtime,
                role="input" if name in INPUT_ARTIFACTS else "output",
            ))
        return details

    def count(self) -> int:
        return sum(1 for _ in self.base_dir.glob("*/run.json"))

    def records(self) -> list[RunRecord]:
        records = []
        for path in self.base_dir.glob("*/run.json"):
            try:
                records.append(RunRecord.model_validate_json(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                log.warning("skipping unreadable run record %s", path)
        records.sort(key=lambda record: (record.created_at, record.run_id))
        return records

    def incomplete_records(self) -> Iterable[RunRecord]:
        for path in self.base_dir.glob("*/run.json"):
            try:
                record = RunRecord.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if record.state in {"queued", "running", "cancel_requested"}:
                yield record
