"""Unit tests for control leases, the error journal, self-state, faults, monitor, and settings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from cubos_sila import catalog
from cubos_sila.config import ConfigurationError, InstrumentRecord, ProtocolBundle, ProtocolPreset, Settings, load_settings
from cubos_sila.control import ControlError, ControlSessionManager
from cubos_sila.errors import BackendError
from cubos_sila.faults import FaultInjector, FaultyBackend
from cubos_sila.journal import ErrorJournal, clock_status
from cubos_sila.monitor import StatusMonitor, motion_state
from cubos_sila.self_state import InstrumentRecords, instrument_states


UUID = "5c260ea8-9589-4647-900b-d14620d831ee"
GANTRY = "instruments:\n  probe:\n    type: filmetrics\n    vendor: kla\n    serial_number: SN-1\n"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _manager(**kwargs):
    clock = Clock()
    return ControlSessionManager(lease_timeout_s=10, monotonic=clock, wall=clock, **kwargs), clock


def test_lease_expiry_latches_loss_with_provider_run_and_blocks_runs_until_acknowledged():
    manager, clock = _manager()
    losses = []
    manager.on_loss = losses.append
    manager.active_run_provider = lambda: "run-7"
    session = manager.acquire("orchestrator", 5)
    manager.authorize(session.token, starts_run=True)
    clock.now += 5.5
    with pytest.raises(ControlError) as error:
        manager.renew(session.token)
    assert error.value.code == "invalid_control_token"
    assert losses[0]["run_id_at_loss"] == "run-7" and losses[0]["owner"] == "orchestrator"
    state = manager.state(motion_state="stopped")
    assert state["loss_state"] == "lost" and state["recovery_category"] == "operator_intervention"
    with pytest.raises(ControlError) as error:
        manager.authorize(None, starts_run=True)
    assert error.value.code == "control_loss_latched"
    manager.authorize(None, starts_run=False)
    new = manager.acquire("orchestrator")
    assert new.lease_timeout_s == 10
    manager.acknowledge_loss(new.token, "inspected")
    assert manager.loss is None
    assert [entry["event"] for entry in manager.audit] == ["acquired", "control_lost", "acquired", "loss_acknowledged"]


def test_session_gates_tokens_and_requirements():
    manager, _ = _manager(required=True)
    with pytest.raises(ControlError) as error:
        manager.authorize(None, starts_run=True)
    assert error.value.code == "invalid_control_token"
    with pytest.raises(ControlError):
        manager.authorize("stale-token", starts_run=False)
    session = manager.acquire("a")
    with pytest.raises(ControlError) as error:
        manager.acquire("b")
    assert error.value.code == "control_locked"
    with pytest.raises(ControlError) as error:
        manager.authorize(None, starts_run=False)
    assert error.value.code == "control_locked"
    with pytest.raises(ControlError):
        manager.release("wrong")
    assert manager.force_release("admin", "test") == "a"
    assert manager.force_release("admin", "again") == ""
    with pytest.raises(ControlError):
        manager.acknowledge_loss(session.token)
    fresh = manager.acquire("c")
    manager.acknowledge_loss(fresh.token)
    manager.release(fresh.token)
    assert manager.state()["held"] is False


def test_loss_action_is_recorded():
    manager, clock = _manager(loss_action="cancel_active_run")
    manager.acquire("a", 1)
    clock.now += 2
    manager.check("run-1")
    manager.record_loss_action("cancel_requested:cancel_requested")
    assert manager.loss["action_taken"] == "cancel_requested:cancel_requested"


def test_journal_persists_orders_and_skips_torn_lines(tmp_path):
    path = tmp_path / "errors.jsonl"
    journal = ErrorJournal(path, server_uuid=UUID)
    seen = []
    journal.add_listener(seen.append)
    first = journal.record("busy", "runtime busy", command="ExecuteProtocol", run_id="r1")
    journal.record("unknown_run", "missing", command="GetRun", run_id="r2")
    assert first["timestamp"].endswith("Z") and first["recovery_category"] == "wait_and_retry"
    assert len(seen) == 2
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"sequence": 3, "co')
    reloaded = ErrorJournal(path, server_uuid=UUID)
    assert [item["sequence"] for item in reloaded.list()] == [1, 2]
    assert reloaded.list(run_id="r2")[0]["code"] == "unknown_run"
    assert reloaded.record("auth", "denied", command="GetRun")["sequence"] == 3
    assert reloaded.list(after=2) and reloaded.list(limit=1)[0]["sequence"] == 1


def test_clock_status_documents_utc_and_sequence_ordering():
    status = clock_status()
    assert status["timezone"] == "UTC" and status["ordering"] == "Sequence"
    assert status["sync_status"] in {"synchronized", "unsynchronized", "unknown"}


def test_catalog_taxonomy_is_complete_and_unknown_failures_stay_unknown():
    for item in catalog.error_catalog()["errors"] + catalog.error_catalog()["run_failures"]:
        assert item["recovery_category"] in catalog.RECOVERY_CATEGORIES
        assert item["transience"] in {"transient", "permanent"}
    assert catalog.describe_failure("not-a-code")["transience"] == "unknown"
    assert catalog.describe_failure(None)["code"] == "not_reported"
    assert catalog.describe_error("nonsense")["code"] == "unavailable"
    assert catalog.RUN_FAILURE_CATALOG["gantry_alarm"]["recovery_involves_motion"] is True
    found = catalog.extract_measurements({"a": [{"wavelengths": [1.0], "intensities": [2.0]}], "b": "x"})
    assert found[0]["measurement_type"] == "uvvis_spectrum" and found[0]["path"] == "result.a[0]"
    assert catalog.extract_measurements({"unrelated": 1}) == []
    flagged = catalog.extract_measurements([
        {"thickness_nm": None, "goodness_of_fit": 0.4},
        {"thickness_nm": -3.0, "goodness_of_fit": 0.9},
    ])
    assert flagged[0]["quality_flags"] == ["thickness_nm:missing_value", "goodness_of_fit:below_quality_threshold"]
    assert flagged[1]["quality_flags"] == ["thickness_nm:out_of_range"]


def _settings(tmp_path, **kwargs):
    preset = ProtocolPreset("p", ProtocolBundle(GANTRY, "labware: {}\n", "protocol: []\n"))
    return Settings(server_uuid=UUID, presets=(preset,), state_dir=tmp_path, **kwargs)


def test_self_state_unknown_current_stale_and_usage(tmp_path):
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    settings = _settings(tmp_path, instrument_records=(InstrumentRecord(
        "probe", calibrated_at="2026-05-01", calibration_valid_days=10,
    ),))
    records = InstrumentRecords(settings)
    runs = [{"started_at": now.timestamp() - 60, "metadata": {"cubos_sila": {"preset": "p", "server_uuid": UUID}}},
            {"started_at": None, "metadata": {"cubos_sila": {"preset": "p", "server_uuid": UUID}}},
            {"started_at": 5.0, "metadata": {"cubos_sila": {"preset": "p", "server_uuid": "other"}}}]
    state = instrument_states(settings, records, runs, "test", now=now)[0]
    assert state["calibration_state"] == "stale" and state["qualification_state"] == "unknown"
    assert state["serial_number"] == "SN-1" and state["firmware_version"] == "not_reported"
    assert state["usage_run_count"] == 1 and state["record_source"] == "configuration"
    records.record("qualification", "probe", "", 30, "qa", known={"probe"}, now=now)
    state = instrument_states(settings, InstrumentRecords(settings), None, "test", now=now)[0]
    assert state["qualification_state"] == "current" and state["usage_run_count"] == -1
    assert state["usage_source"] == "unavailable"
    with pytest.raises(ValueError):
        records.record("calibration", "ghost", "", 1, "x", known={"probe"})
    with pytest.raises(ValueError):
        records.record("calibration", "probe", "not-a-date", 1, "x", known={"probe"})
    with pytest.raises(ValueError):
        records.record("calibration", "probe", (now + timedelta(days=2)).isoformat(), 1, "x", known={"probe"}, now=now)


async def test_fault_plan_is_deterministic_and_validated():
    class Backend:
        settings = "s"

        async def execute_protocol(self, *_args, **_kwargs):
            return {"state": "queued"}

        async def get_run(self, run_id):
            return {"run_id": run_id}

        async def status(self):
            return {"ok": True}

    injector = FaultInjector(timeout_s=0.01)
    backend = FaultyBackend(Backend(), injector)
    assert backend.settings == "s"
    for kind, operation in (("ack_lost", "get_run"), ("interrupted_result", "submit"), ("bogus", "any"),
                            ("busy", "nowhere"), ("lock_conflict", "any")):
        with pytest.raises(ValueError):
            injector.inject(kind, operation, 1)
    injector.inject("ack_lost", "submit", 1)
    with pytest.raises(BackendError) as error:
        await backend.execute_protocol("p", "r", execution_id="e")
    assert error.value.code == "unavailable"
    assert await backend.execute_protocol("p", "r", execution_id="e") == {"state": "queued"}
    injector.inject("timeout", "any", 2)
    for _ in range(2):
        with pytest.raises(BackendError):
            await backend.status()
    assert await backend.get_run("r") == {"run_id": "r"}
    injector.inject("busy", "get_run", 5)
    injector.clear()
    assert await backend.get_run("r") == {"run_id": "r"}
    assert [item["kind"] for item in injector.triggered] == ["ack_lost", "timeout", "timeout"]


@pytest.mark.parametrize("status,expected", [
    ({"position": {"connected": True, "status": "Run"}}, "active"),
    ({"position": {"connected": True, "status": "Hold:0"}}, "stopped"),
    ({"position": {"connected": True, "status": "Alarm"}}, "stopped"),
    ({"position": {"connected": True, "status": "Weird"}}, "unknown"),
    ({"position": {"connected": False, "status": "Not connected"}}, "unknown"),
    ({}, "unknown"),
])
def test_motion_state_never_guesses(status, expected):
    assert motion_state(status) == expected


async def test_monitor_reports_unavailable_degraded_stale_and_unknown():
    class Backend:
        def __init__(self):
            self.value = None

        async def status(self):
            if isinstance(self.value, Exception):
                raise self.value
            return self.value

    backend = Backend()
    manager, _ = _manager()
    monitor = StatusMonitor(backend, manager, refresh_interval_s=1, stale_after_s=60)
    assert monitor.current()["readiness"] == "unknown"
    backend.value = BackendError("unavailable", "down")
    assert (await monitor.refresh())["readiness"] == "unavailable"
    backend.value = {"api_available": False, "health": {"status": "degraded"}, "hardware_connected": None}
    assert (await monitor.refresh())["readiness"] == "degraded"
    backend.value = {"api_available": True, "health": {"status": "ok"}, "active_run_id": "r",
                     "version": {"cubos_version": "1.2.3"}, "hardware_connected": True}
    snapshot = await monitor.refresh()
    assert snapshot["readiness"] == "busy" and snapshot["software_version"] == "1.2.3"
    monitor.stale_after_s = -1
    assert monitor.current()["readiness"] == "unknown" and "status_stale" in monitor.current()["reasons"]


def test_new_settings_are_validated(tmp_path, monkeypatch):
    with pytest.raises(ConfigurationError):
        _settings(tmp_path, control_lease_timeout_s=0.5)
    with pytest.raises(ConfigurationError):
        _settings(tmp_path, control_loss_action="home")
    with pytest.raises(ConfigurationError):
        _settings(tmp_path, fault_injection=True, allow_hardware=True)
    with pytest.raises(ConfigurationError):
        _settings(tmp_path, instrument_records=(InstrumentRecord("x"), InstrumentRecord("x")))
    for name in ("gantry", "deck", "protocol"):
        (tmp_path / f"{name}.yaml").write_text("a: 1\n", encoding="utf-8")
    config = tmp_path / "config.yaml"
    base = {
        "server_uuid": UUID, "state_dir": "state", "control_admin_token_env": "CUB_ADMIN",
        "instrument_records": {"probe": {"calibrated_at": "2026-01-02", "calibration_valid_days": 30,
                                         "serial_number": 42}},
        "presets": {"p": {"gantry_file": "gantry.yaml", "deck_file": "deck.yaml", "protocol_file": "protocol.yaml"}},
    }
    config.write_text(json.dumps(base), encoding="utf-8")
    monkeypatch.setenv("CUB_ADMIN", "secret")
    settings = load_settings(config)
    assert settings.control_admin_token == "secret" and settings.state_dir == (tmp_path / "state").resolve()
    assert settings.instrument_records[0].serial_number == "42"
    assert "secret" not in repr(settings)
    monkeypatch.setenv("CUB_ADMIN", "")
    with pytest.raises(ConfigurationError):
        load_settings(config)
    for bad in ({"probe": {"calibration_valid_days": -1}}, {"probe": {"calibrated_at": "yesterday"}},
                {"probe": {"unknown": 1}}, ["probe"]):
        config.write_text(json.dumps({**base, "control_admin_token_env": None, "instrument_records": bad}),
                          encoding="utf-8")
        with pytest.raises(ConfigurationError):
            load_settings(config)
