"""Single-owner asynchronous execution for versioned CubOS runs."""

from __future__ import annotations

import logging
import os
import platform
import sys
import tempfile
import threading
import time
import traceback
import uuid
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version as distribution_version
from pathlib import Path
from typing import Any

import yaml

from cubos.data import DataStore
from cubos.deck import load_deck_from_yaml
from cubos.deck.errors import DeckLoaderError

from cubos_api.config import CubOSSettings, get_settings
from cubos_api.models.runs import RunRecord, RunSubmission
from cubos_api.models.state import RunStateSelection
from cubos_api.services.run_store import RunStore, sha256_text
from cubos_api.services.step_observer import RunStoreStepObserver
from cubos_api.services.yaml_io import resolve_config_path


log = logging.getLogger(__name__)

NOT_REPORTED = "not_reported"

# Stable failure codes; the SiLA error catalog and docs/sila.md mirror these.
FAILURE_CODES = (
    ("GantryNotConnectedError", "gantry_not_connected", "controller"),
    ("GantryAlarmError", "gantry_alarm", "controller"),
    ("MovementOutOfBoundsError", "motion_out_of_bounds", "validation"),
    ("InterruptFeedHoldTimeoutError", "feed_hold_timeout", "controller"),
    ("GantrySessionHealthCheckError", "controller_health_check_failed", "controller"),
    ("GantryHealthCheckError", "controller_health_check_failed", "controller"),
    ("GantrySessionError", "controller_error", "controller"),
    ("InstrumentError", "instrument_error", "instrument"),
    ("ProtocolLoaderError", "protocol_invalid", "validation"),
    ("ProtocolExecutionError", "protocol_execution_error", "execution"),
    ("FluidStateError", "fluid_state_error", "state"),
    ("TipStateError", "tip_state_error", "state"),
    ("CapStateError", "cap_state_error", "state"),
    ("TimeoutError", "timeout", "communication"),
    ("ConnectionError", "connection_lost", "communication"),
    ("OSError", "io_error", "communication"),
)


def _utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def classify_failure(exc: BaseException) -> tuple[str, str]:
    names = [cls.__name__ for cls in type(exc).__mro__]
    for name, code, category in FAILURE_CODES:
        if name in names:
            return code, category
    return "internal_error", "internal"


def _package_version(name: str) -> str:
    try:
        return distribution_version(name)
    except PackageNotFoundError:
        return NOT_REPORTED


def _instrument_identity(name: str, config: Any) -> dict[str, Any]:
    config = config if isinstance(config, dict) else {}
    identity: dict[str, Any] = {
        "name": name,
        "type": config.get("type", NOT_REPORTED),
        "vendor": config.get("vendor", NOT_REPORTED),
        "offline": config.get("offline") is True,
    }
    for field in ("model", "serial_number", "firmware_version"):
        value = config.get(field)
        identity[field] = str(value) if value not in (None, "") else NOT_REPORTED
    identity["identity_source"] = "gantry_config"
    return identity


def build_execution_context(gantry_yaml: str, *, mock_mode: bool, started_at: float) -> dict[str, Any]:
    try:
        gantry = yaml.safe_load(gantry_yaml)
    except yaml.YAMLError:
        gantry = None
    gantry = gantry if isinstance(gantry, dict) else {}
    instruments = gantry.get("instruments")
    instruments = instruments if isinstance(instruments, dict) else {}
    return {
        "captured_at": _utc_iso(started_at),
        "mode": "mock" if mock_mode else "hardware",
        "software": {
            "cubos": _package_version("cubos"),
            "cubos_api": _package_version("cubos-api"),
            "build_version": os.environ.get("CUBOS_BUILD_VERSION") or NOT_REPORTED,
            "image_digest": os.environ.get("CUBOS_IMAGE_DIGEST") or NOT_REPORTED,
            "python": platform.python_version(),
            "platform": sys.platform,
        },
        "controller": {
            "gantry_type": gantry.get("gantry_type", NOT_REPORTED),
            "firmware_version": NOT_REPORTED,
            "connection": "simulated" if mock_mode else "serial",
        },
        "instruments": [
            _instrument_identity(str(name), config) for name, config in sorted(instruments.items())
        ],
    }


class RunConflictError(RuntimeError):
    pass


class RunPolicyError(ValueError):
    pass


def _jsonable(value: Any) -> Any:
    if is_dataclass(value):
        return _jsonable(asdict(value))
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump())
    cubos_result_fields = ("status", "steps_executed", "campaign_id", "results")
    if any(hasattr(value, name) for name in cubos_result_fields):
        return {
            name: _jsonable(getattr(value, name))
            for name in cubos_result_fields
            if hasattr(value, name)
        }
    if hasattr(value, "__dict__") and vars(value):
        return {
            str(key): _jsonable(item)
            for key, item in vars(value).items()
            if not str(key).startswith("_")
        }
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _check_protocol_policy(
    protocol_yaml: str,
    *,
    allowed_commands: set[str],
    allowed_instruments: set[str],
) -> None:
    try:
        document = yaml.safe_load(protocol_yaml)
    except yaml.YAMLError as exc:
        raise RunPolicyError(f"protocol YAML is not parseable: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("protocol"), list):
        raise RunPolicyError("protocol YAML must contain a top-level protocol list")
    if not document["protocol"]:
        raise RunPolicyError("protocol list must not be empty")

    for index, step in enumerate(document["protocol"]):
        if not isinstance(step, dict) or len(step) != 1:
            raise RunPolicyError(f"step {index} must be a single-command mapping")
        command, body = next(iter(step.items()))
        if allowed_commands and command not in allowed_commands:
            raise RunPolicyError(f"step {index}: command {command!r} is not allowed")
        if isinstance(body, dict):
            instrument = body.get("instrument")
            if allowed_instruments and instrument is not None and instrument not in allowed_instruments:
                raise RunPolicyError(f"step {index}: instrument {instrument!r} is not allowed")


def _mock_execute(
    *,
    gantry_path: Path,
    deck_path: Path,
    protocol_path: Path,
    step_observer: Any | None = None,
) -> Any:
    from cubos.protocol_engine.setup import setup_protocol

    protocol, context = setup_protocol(
        str(gantry_path),
        str(deck_path),
        str(protocol_path),
        gantry=None,
        mock_mode=True,
        step_observer=step_observer,
    )
    context.gantry.connect_instruments()
    try:
        return protocol.execute(context)
    finally:
        context.gantry.disconnect_instruments()


class RunManager:
    def __init__(self, settings: CubOSSettings):
        self.settings = settings
        self.store = RunStore(settings.ensure_run_dir())
        self._lock = threading.Lock()
        self._active_run_id: str | None = None
        self._recover_interrupted_runs()

    def _recover_interrupted_runs(self) -> None:
        for record in self.store.incomplete_records():
            record.state = "failed"
            record.finished_at = time.time()
            record.error = "server restarted before the run reached a terminal state"
            record.failure = {
                "code": "run_interrupted_by_restart",
                "category": "interruption",
                "message": record.error,
                "exception_type": None,
                "step_index": None,
                "command": None,
                "occurred_at": _utc_iso(record.finished_at),
                "motion_state_at_failure": "unknown",
            }
            self.store.write_error(record, record.error)
            self.store.append_event(record.run_id, state="failed", message=record.error)
            self.store.write(record)

    @property
    def active_run_id(self) -> str | None:
        with self._lock:
            return self._active_run_id

    def submit(self, submission: RunSubmission) -> RunRecord:
        run_id = submission.run_id or uuid.uuid4().hex
        with self._lock:
            if self._active_run_id is not None:
                raise RunConflictError(f"server busy with run {self._active_run_id!r}")
            if self.store.exists(run_id) or self.store.run_dir(run_id).exists():
                raise RunConflictError(f"run {run_id!r} already exists")

            gantry_yaml, deck_yaml, protocol_yaml = self._resolve_bundle(submission)
            self._validate_bundle(gantry_yaml, deck_yaml, protocol_yaml)
            fluid_state_id = self._resolve_run_state(deck_yaml, submission.state)
            record = RunRecord(
                run_id=run_id,
                state="queued",
                created_at=time.time(),
                mock_mode=submission.mock_mode,
                metadata=submission.metadata,
                fluid_state_id=fluid_state_id,
            )
            self.store.create(
                record,
                gantry_yaml=gantry_yaml,
                deck_yaml=deck_yaml,
                protocol_yaml=protocol_yaml,
            )
            self._active_run_id = run_id

        thread = threading.Thread(
            target=self._execute,
            args=(run_id,),
            name=f"cubos-run-{run_id}",
            daemon=True,
        )
        thread.start()
        return record

    def get(self, run_id: str) -> RunRecord | None:
        return self.store.read(run_id)

    def list(self, *, state: str | None = None, limit: int = 100) -> tuple[list[RunRecord], int]:
        records = [record for record in self.store.records() if state is None or record.state == state]
        records.sort(key=lambda record: (record.created_at, record.run_id), reverse=True)
        return records[: max(limit, 0)], len(records)

    def _failed_step(self, run_id: str) -> tuple[int | None, str | None]:
        for event in reversed(self.store.events(run_id)):
            data = event.data or {}
            if event.kind == "step" and data.get("outcome") == "failed":
                return data.get("index"), data.get("command")
        return None, None

    def events(self, run_id: str):
        return self.store.events(run_id)

    def cancel(self, run_id: str) -> RunRecord:
        from cubos_api.routers import gantry as gantry_router

        with self._lock:
            record = self.store.read(run_id)
            if record is None:
                raise KeyError(run_id)
            if record.state in {"succeeded", "failed", "cancelled"}:
                raise RunConflictError(f"run {run_id!r} is already {record.state}")
            if self._active_run_id != run_id:
                raise RunConflictError(f"run {run_id!r} is not active")
            record.state = "cancel_requested"
            self.store.append_event(
                run_id,
                state="cancel_requested",
                message="operator requested cancellation",
            )
            self.store.write(record)

        if not record.mock_mode:
            gantry_router.request_feed_hold_interrupt()
        return record

    def _resolve_bundle(self, submission: RunSubmission) -> tuple[str, str, str]:
        if submission.gantry_config is not None:
            assert submission.deck_config is not None
            assert submission.protocol_yaml is not None
            return submission.gantry_config, submission.deck_config, submission.protocol_yaml

        assert submission.gantry_file is not None
        assert submission.deck_file is not None
        assert submission.protocol_file is not None
        base = self.settings.configs_dir
        paths = (
            resolve_config_path(base, "gantry", submission.gantry_file),
            resolve_config_path(base, "deck", submission.deck_file),
            resolve_config_path(base, "protocol", submission.protocol_file),
        )
        for path in paths:
            if not path.is_file():
                raise RunPolicyError(f"configuration file not found: {path.name}")
        return tuple(path.read_text(encoding="utf-8") for path in paths)  # type: ignore[return-value]

    def _validate_bundle(self, gantry_yaml: str, deck_yaml: str, protocol_yaml: str) -> None:
        _check_protocol_policy(
            protocol_yaml,
            allowed_commands=set(self.settings.allowed_commands),
            allowed_instruments=set(self.settings.allowed_instruments),
        )
        expected_gantry = self.settings.expected_gantry_sha256
        if expected_gantry and sha256_text(gantry_yaml) != expected_gantry:
            raise RunPolicyError("gantry configuration digest does not match the device pin")
        expected_deck = self.settings.expected_deck_sha256
        if expected_deck and sha256_text(deck_yaml) != expected_deck:
            raise RunPolicyError("deck configuration digest does not match the device pin")

    def _resolve_run_state(
        self, deck_yaml: str, state: RunStateSelection | None
    ) -> int | None:
        """Create or resume the run's fluid state, ahead of hardware execution.

        Returns ``None`` for a stateless run (``state`` omitted entirely —
        every run submitted before Feature 07 keeps behaving exactly as it
        did). ``cubos.data`` state exceptions (not-found, deck-fingerprint
        mismatch, reconciliation-required) propagate unchanged so the router
        can map each to a distinct HTTP status.
        """
        if state is None:
            return None

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", suffix=".yaml", delete=False, encoding="utf-8"
            ) as tmp:
                tmp.write(deck_yaml)
                tmp_path = Path(tmp.name)
            try:
                deck = load_deck_from_yaml(tmp_path)
            except DeckLoaderError as exc:
                raise RunPolicyError(f"cannot load run deck: {exc}") from exc

            store = DataStore(self.settings.data_db_path)
            try:
                if state.initial_state is not None:
                    fluids = {
                        key: {
                            "volume_ul": item.volume_ul,
                            "composition": item.composition,
                        }
                        for key, item in state.initial_state.fluids.items()
                    }
                    return store.create_fluid_state(
                        str(tmp_path),
                        deck,
                        label=state.initial_state.label,
                        initial_fluids=fluids,
                    )
                assert state.fluid_state_id is not None
                return store.resume_fluid_state(
                    state.fluid_state_id, str(tmp_path), deck
                )
            finally:
                store.close()
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def _execute(self, run_id: str) -> None:
        from cubos_api.routers import gantry as gantry_router

        record = self.store.read(run_id)
        if record is None:
            return
        directory = self.store.run_dir(run_id)
        record.state = "running"
        record.started_at = time.time()
        try:
            gantry_yaml = (directory / "gantry.yaml").read_text(encoding="utf-8")
        except OSError:
            gantry_yaml = ""
        record.execution_context = build_execution_context(
            gantry_yaml, mock_mode=record.mock_mode, started_at=record.started_at,
        )
        self.store.append_event(run_id, state="running", message="execution started")
        self.store.write(record)

        # Advisory progress reporting; see cubos.protocol_engine.observer for
        # why an observer can never fail a run.
        step_observer = RunStoreStepObserver(self.store, run_id)
        gate_acquired = False
        try:
            gantry_router.begin_run(protocol_file="protocol.yaml")
            gate_acquired = True
            if record.mock_mode:
                raw_result = _mock_execute(
                    gantry_path=directory / "gantry.yaml",
                    deck_path=directory / "deck.yaml",
                    protocol_path=directory / "protocol.yaml",
                    step_observer=step_observer,
                )
            else:
                # Manual bring-up handles (Camera view preview, lighting) hold
                # the vendor device open; the run's own instruments must be
                # able to claim it.
                from cubos_api.routers.instruments import reset_manual_instruments
                reset_manual_instruments()
                raw_result = gantry_router.run_protocol_on_session(
                    gantry_path=str(directory / "gantry.yaml"),
                    deck_path=str(directory / "deck.yaml"),
                    protocol_path=str(directory / "protocol.yaml"),
                    gantry_file="gantry.yaml",
                    deck_file="deck.yaml",
                    protocol_file="protocol.yaml",
                    db_path=self.settings.data_db_path,
                    fluid_state_id=record.fluid_state_id,
                    step_observer=step_observer,
                )
            result = _jsonable(raw_result)
            record = self.store.read(run_id) or record
            record.state = "succeeded"
            record.result = result
            record.finished_at = time.time()
            self.store.write_result(record, result)
            self.store.append_event(run_id, state="succeeded", message="execution completed")
            self.store.write(record)
        except Exception as exc:  # noqa: BLE001 - persist complete failure details
            log.exception("CubOS run %s failed", run_id)
            record = self.store.read(run_id) or record
            cancelled = record.state == "cancel_requested"
            record.state = "cancelled" if cancelled else "failed"
            record.finished_at = time.time()
            record.error = f"{type(exc).__name__}: {exc}"
            code, category = classify_failure(exc)
            step_index, step_command = self._failed_step(run_id)
            record.failure = {
                "code": "run_cancelled" if cancelled else code,
                "category": "cancellation" if cancelled else category,
                "message": record.error,
                "exception_type": type(exc).__name__,
                "step_index": step_index,
                "command": step_command,
                "occurred_at": _utc_iso(record.finished_at),
                "motion_state_at_failure": "simulated" if record.mock_mode else "unknown",
            }
            self.store.write_error(record, traceback.format_exc())
            self.store.append_event(
                run_id,
                state=record.state,
                message=record.error,
            )
            self.store.write(record)
        finally:
            if gate_acquired:
                gantry_router.end_run()
            with self._lock:
                if self._active_run_id == run_id:
                    self._active_run_id = None


_manager: RunManager | None = None
_manager_lock = threading.Lock()


def get_run_manager() -> RunManager:
    global _manager
    with _manager_lock:
        settings = get_settings()
        desired = settings.run_dir.expanduser().resolve()
        if _manager is None or _manager.store.base_dir != desired:
            _manager = RunManager(settings)
        return _manager


def reset_run_manager() -> None:
    global _manager
    with _manager_lock:
        _manager = None
