"""Instrument calibration, qualification, and usage state with explicit unknown/stale."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any

import yaml

from .config import InstrumentRecord, Settings, parse_timestamp
from .journal import utc_iso


NOT_REPORTED = "not_reported"


class InstrumentRecords:
    """Configured records overlaid by records added at runtime (persisted in state_dir)."""

    def __init__(self, settings: Settings):
        self._records: dict[str, dict[str, Any]] = {
            record.instrument: asdict(record) for record in settings.instrument_records
        }
        self._sources = {name: "configuration" for name in self._records}
        self._path = settings.state_dir / "instrument_records.json" if settings.state_dir else None
        if self._path is not None and self._path.is_file():
            try:
                stored = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stored = {}
            for name, record in stored.items() if isinstance(stored, dict) else ():
                if isinstance(record, dict):
                    self._records.setdefault(name, asdict(InstrumentRecord(name))).update(record)
                    self._sources[name] = "runtime_record"

    def get(self, name: str) -> tuple[dict[str, Any] | None, str]:
        return self._records.get(name), self._sources.get(name, "none")

    def record(self, kind: str, instrument: str, performed_at: str, valid_days: float, performed_by: str,
               *, known: set[str], now: datetime | None = None) -> None:
        if instrument not in known:
            raise ValueError(f"instrument {instrument!r} is not in any configured preset")
        now = now or datetime.now(timezone.utc)
        when = parse_timestamp(performed_at) if performed_at else now
        if when is None:
            raise ValueError("PerformedAt must be an ISO 8601 timestamp")
        if when > now + timedelta(minutes=5):
            raise ValueError("PerformedAt must not be in the future")
        record = self._records.setdefault(instrument, asdict(InstrumentRecord(instrument)))
        prefix = "calibrated" if kind == "calibration" else "qualified"
        record[f"{prefix}_at"] = when.isoformat()
        record[f"{kind}_valid_days"] = float(valid_days)
        record[f"{kind}_performed_by"] = performed_by
        self._sources[instrument] = "runtime_record"
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._path.with_suffix(".tmp")
            runtime = {name: value for name, value in self._records.items() if self._sources.get(name) == "runtime_record"}
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(runtime, handle, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self._path)


def _validity(at: str | None, days: float | None, now: datetime) -> tuple[str, str, str]:
    if not at:
        return "unknown", "", ""
    when = parse_timestamp(at)
    if when is None:
        return "unknown", "", ""
    if not days:
        return "unknown", utc_iso(when.timestamp()), ""
    due = when + timedelta(days=days)
    return ("current" if now < due else "stale"), utc_iso(when.timestamp()), utc_iso(due.timestamp())


def configured_instruments(settings: Settings) -> dict[str, dict[str, Any]]:
    instruments: dict[str, dict[str, Any]] = {}
    for preset in settings.presets:
        try:
            gantry = yaml.safe_load(preset.bundle.gantry_config) or {}
        except yaml.YAMLError:
            continue
        for name, config in (gantry.get("instruments") or {}).items() if isinstance(gantry, dict) else ():
            entry = instruments.setdefault(str(name), {"config": config if isinstance(config, dict) else {}, "presets": []})
            entry["presets"].append(preset.name)
    return instruments


def instrument_states(settings: Settings, records: InstrumentRecords, runs: list[dict] | None, usage_source: str,
                      *, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    states = []
    for name, entry in sorted(configured_instruments(settings).items()):
        config = entry["config"]
        record, source = records.get(name)
        record = record or {}
        calibration = _validity(record.get("calibrated_at"), record.get("calibration_valid_days"), now)
        qualification = _validity(record.get("qualified_at"), record.get("qualification_valid_days"), now)
        if runs is None:
            count, last = -1, ""
        else:
            used = [run for run in runs if ((run.get("metadata") or {}).get("cubos_sila") or {}).get("preset") in entry["presets"]
                    and ((run.get("metadata") or {}).get("cubos_sila") or {}).get("server_uuid") == settings.server_uuid
                    and run.get("started_at") is not None]
            count = len(used)
            last = utc_iso(max(run["started_at"] for run in used)) if used else ""
        states.append({
            "instrument": name,
            "instrument_type": str(config.get("type", NOT_REPORTED)),
            "vendor": str(config.get("vendor", NOT_REPORTED)),
            "serial_number": str(record.get("serial_number") or config.get("serial_number") or NOT_REPORTED),
            "firmware_version": str(record.get("firmware_version") or config.get("firmware_version") or NOT_REPORTED),
            "calibration_state": calibration[0], "calibrated_at": calibration[1], "calibration_due_at": calibration[2],
            "qualification_state": qualification[0], "qualified_at": qualification[1],
            "qualification_due_at": qualification[2],
            "record_source": source,
            "usage_run_count": count, "usage_last_run_at": last,
            "usage_source": usage_source if runs is not None else "unavailable",
        })
    return states
