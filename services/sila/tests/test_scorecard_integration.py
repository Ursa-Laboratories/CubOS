"""Independent SiLA clients exercise recovery, typed data, errors, control, state, and faults.

The real CubOS API app and mock protocol engine run in-process; nothing touches hardware.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import time
import xml.etree.ElementTree as ET

import pytest
from sila.framework import CommandExecutionStatus, DefinedExecutionError, ValidationError

from cubos_api.services import run_manager
from cubos_api.services.run_manager import reset_run_manager
from cubos_sila.backend import CubOSBackend
from cubos_sila.config import ProtocolBundle, ProtocolPreset
from cubos_sila.connector import CubOSConnector

from test_integration import DECK_YAML, GANTRY_YAML, SERVER_UUID, _client, _finish, appliance  # noqa: F401 - fixture

SLOW = ProtocolPreset("slow-demo", ProtocolBundle(
    GANTRY_YAML, DECK_YAML, "protocol:\n  - pause:\n      seconds: 2.0\n      reason: lease expiry window\n",
), "Long mock pause")


NS = "ai.ursalabs/cubos.appliance"
ADMIN = "admin-secret-token"


@asynccontextmanager
async def _serve(appliance, **overrides):
    settings = replace(
        appliance.settings, port=0, status_refresh_interval_s=0.05, control_admin_token=ADMIN, **overrides,
    )
    connector = CubOSConnector(settings, backend=CubOSBackend(settings, client=appliance.http))
    await connector.start()
    try:
        yield int(connector.sila_server._address.rsplit(":", 1)[1]), connector
    finally:
        await connector.stop()


def _cmd(client, feature, command, *, observable=False):
    identifier = f"{NS}/{feature}/v1/Command/{command}"
    return (client.get_observable_command if observable else client.get_unobservable_command)(identifier)


def _error(failure) -> tuple[str, dict]:
    name = str(failure.value.fully_qualified_identifier).rsplit("/", 1)[1]
    try:
        payload = json.loads(failure.value.message)
    except ValueError:
        payload = {}
    return name, payload


def _posts(appliance) -> int:
    return sum(1 for method, path in appliance.requests if method == "POST" and path == "/api/v1/runs")


async def _run(client, run_id, preset="wire-demo"):
    execution = await _cmd(client, "ProtocolExecution", "ExecuteProtocol", observable=True).execute(
        {"ProtocolName": preset, "RunId": run_id},
    )
    return await _finish(execution)


async def test_features_are_discoverable_with_units_ranges_and_sets(appliance):
    async with _serve(appliance) as (port, _), _client(port) as client:
        features = await client.get_implemented_features()
        for name in ("CubStatus", "ProtocolExecution", "RunResults", "RunRecovery", "RunData",
                     "ErrorReporting", "ControlSession", "ApplianceState", "InstrumentState"):
            assert f"{NS}/{name}/v1" in features
        assert f"{NS}/FaultInjection/v1" not in features
        control = await client.get_feature_definition(f"{NS}/ControlSession/v1")
        root = ET.fromstring(control)
        text = ET.tostring(root, encoding="unicode")
        assert "Second" in text and "MaximalInclusive" in text and "MinimalInclusive" in text
        assert "ControlLocked" in text and "InvalidControlToken" in text
        recovery = await client.get_feature_definition(f"{NS}/RunRecovery/v1")
        assert "<Set>" in recovery and "cancel_requested" in recovery
        modules = json.loads((await _cmd(client, "ApplianceState", "GetModules").execute())["ModulesJson"])
        assert modules["presets"][0]["modules"] == [{
            "name": "camera", "type": "camera", "vendor": "mount_only", "simulated": True, "measurement_types": [],
        }]
        assert modules["presets"][0]["protocol_commands"] == ["home", "pause"]


async def test_constraint_violations_are_typed_and_defaults_are_reported(appliance):
    async with _serve(appliance) as (port, _), _client(port) as client:
        with pytest.raises(ValidationError):
            await _cmd(client, "ControlSession", "AcquireControl").execute({"ClientName": "a", "LeaseTimeout": 99999})
        with pytest.raises(ValidationError):
            await _cmd(client, "RunRecovery", "ListRuns").execute({"StateFilter": "bogus", "Limit": 5})
        with pytest.raises(ValidationError):
            await _cmd(client, "RunRecovery", "ListRuns").execute({"StateFilter": "any", "Limit": 0})
        grant = await _cmd(client, "ControlSession", "AcquireControl").execute({"ClientName": "a", "LeaseTimeout": 0})
        assert grant["AppliedLeaseTimeout"] == 30
        with pytest.raises(DefinedExecutionError) as failure:
            await _run(client, "x-run", preset="no-such-preset")
        assert _error(failure)[0] == "CubBusy"


async def test_reconnecting_client_finds_and_observes_run_without_submitting(appliance):
    async with _serve(appliance) as (port, _), _client(port) as first:
        execution = await _cmd(first, "ProtocolExecution", "ExecuteProtocol", observable=True).execute(
            {"ProtocolName": "wire-demo", "RunId": "headless-run"},
        )
        async with _client(port) as second:
            async with asyncio.timeout(5):
                while not (active := (await _cmd(second, "RunRecovery", "GetActiveRun").execute())["RunId"]):
                    await asyncio.sleep(0.01)
            assert active == "headless-run"
            runs = (await _cmd(second, "RunRecovery", "ListRuns").execute({"StateFilter": "any", "Limit": 10}))["Runs"]
            assert runs[0]["RunId"] == "headless-run"
            assert runs[0]["ProtocolName"] == "wire-demo"
            assert runs[0]["SubmittedByThisServer"] is True
            assert runs[0]["ExecutionId"] == str(execution.command_execution_uuid)
            observed = await _cmd(second, "RunRecovery", "ObserveRun", observable=True).execute({"RunId": "headless-run"})
            statuses, result = await _finish(observed)
            assert statuses[-1].status == CommandExecutionStatus.FINISHED_SUCCESSFULLY
            assert result["State"] == "succeeded"
        await _finish(execution)
    assert _posts(appliance) == 1


async def test_lost_acknowledgement_reattaches_same_run_id_without_second_execution(appliance):
    async with _serve(appliance, fault_injection=True) as (port, _), _client(port) as client:
        await _cmd(client, "FaultInjection", "InjectFault").execute(
            {"Scenario": "ack_lost", "Operation": "submit", "Count": 1},
        )
        with pytest.raises(DefinedExecutionError) as failure:
            await _run(client, "ack-run")
        assert _error(failure)[0] == "BackendUnavailable"
        statuses, result = await _run(client, "ack-run")
        assert result["State"] == "succeeded"
        triggered = json.loads((await _cmd(client, "FaultInjection", "ClearFaults").execute())["TriggeredJson"])
        assert triggered == [{"kind": "ack_lost", "operation": "submit"}]
    events = (await appliance.http.get("/api/v1/runs/ack-run/events")).json()["events"]
    assert [event["message"] for event in events].count("execution started") == 1
    listing = (await appliance.http.get("/api/v1/runs")).json()
    assert [run["run_id"] for run in listing["runs"]] == ["ack-run"]


async def test_run_data_has_units_identity_and_artifact_digests(appliance):
    async with _serve(appliance) as (port, _), _client(port) as client:
        await _run(client, "data-run")
        data = json.loads((await _cmd(client, "RunData", "GetRunData").execute({"RunId": "data-run"}))["RunDataJson"])
        assert data["schema"] == "cubos.sila.run-data/v1"
        assert data["terminal"] is True and data["mode"] == "mock"
        assert data["submission"]["preset"] == "wire-demo"
        assert data["submission"]["sila_service_version"]
        context = data["execution_context"]
        assert context["mode"] == "mock" and context["captured_at"].endswith("Z")
        assert context["controller"]["firmware_version"] == "not_reported"
        assert context["instruments"][0]["serial_number"] == "not_reported"
        assert context["software"]["cubos"]
        metadata = (await _cmd(client, "RunData", "GetArtifactMetadata").execute({"RunId": "data-run"}))["Artifacts"]
        by_name = {item["Name"]: item for item in metadata}
        content = (await _cmd(client, "RunResults", "GetArtifact").execute(
            {"RunId": "data-run", "ArtifactName": "protocol.yaml"},
        ))["Content"]
        assert by_name["protocol.yaml"]["Sha256"] == hashlib.sha256(content).hexdigest()
        assert by_name["protocol.yaml"]["SizeBytes"] == len(content)
        assert by_name["result.json"]["MediaType"] == "application/json"
        contract = json.loads((await _cmd(client, "RunData", "GetQuantityContract").execute())["ContractJson"])
        thickness = next(item for item in contract["quantities"] if item["field"] == "thickness_nm")
        assert thickness["unit_ucum"] == "nm" and thickness["nullable"] is True
        assert thickness["resolution_status"] == "not_reported_by_driver"
        intensities = next(item for item in contract["quantities"] if item["field"] == "intensities")
        assert intensities["unit_ucum"] is None and intensities["unit_status"] == "not_declared"


async def test_errors_are_structured_persisted_and_timestamped(appliance, monkeypatch, tmp_path):
    from cubos.instruments.base_instrument import InstrumentError

    def fail_mock(**_kwargs):
        raise InstrumentError("probe did not answer")

    async with _serve(appliance, state_dir=tmp_path / "state") as (port, _), _client(port) as client:
        with pytest.raises(DefinedExecutionError) as failure:
            await _finish(await _cmd(client, "RunRecovery", "ObserveRun", observable=True).execute(
                {"RunId": "missing-run"},
            ))
        name, payload = _error(failure)
        assert name == "UnknownRun"
        assert payload["code"] == "unknown_run" and payload["command"] == "ObserveRun"
        assert payload["run_id"] == "missing-run" and payload["timestamp"].endswith("Z")
        assert payload["recovery_category"] == "fix_request"
        monkeypatch.setattr(run_manager, "_mock_execute", fail_mock)
        with pytest.raises(DefinedExecutionError) as failure:
            await _run(client, "failing-run")
        assert _error(failure)[0] == "RunFailed"
        errors = (await _cmd(client, "ErrorReporting", "GetErrors").execute(
            {"AfterSequence": 0, "RunId": "", "Limit": 100},
        ))["Errors"]
        assert [item["Sequence"] for item in errors] == sorted({item["Sequence"] for item in errors})
        operational = next(item for item in errors if item["Code"] == "run_failed")
        assert operational["RunId"] == "failing-run" and operational["Command"] == "ExecuteProtocol"
        assert json.loads(operational["DetailsJson"])["failure_code"] == "instrument_error"
        assert operational["Transience"] == "permanent"
        clock = (await _cmd(client, "ErrorReporting", "GetClockStatus").execute())["Clock"]
        assert clock["Timezone"] == "UTC" and clock["Ordering"] == "Sequence"
        assert clock["SyncStatus"] in {"synchronized", "unsynchronized", "unknown"}
        catalog = json.loads((await _cmd(client, "ErrorReporting", "GetErrorCatalog").execute())["CatalogJson"])
        assert {item["code"] for item in catalog["errors"]} >= {"unknown_run", "run_failed", "control_locked"}
        assert all({"transience", "execution_effect", "post_error_device_state", "recovery_category",
                    "recovery_involves_motion"} <= set(item) for item in catalog["errors"] + catalog["run_failures"])
        last = errors[-1]["Sequence"]
    async with _serve(appliance, state_dir=tmp_path / "state") as (port, _), _client(port) as client:
        reloaded = (await _cmd(client, "ErrorReporting", "GetErrors").execute(
            {"AfterSequence": 0, "RunId": "failing-run", "Limit": 100},
        ))["Errors"]
        assert reloaded and all(item["RunId"] == "failing-run" for item in reloaded)
        with pytest.raises(DefinedExecutionError):
            await _cmd(client, "RunData", "GetRunData").execute({"RunId": "missing-again"})
        newer = (await _cmd(client, "ErrorReporting", "GetErrors").execute(
            {"AfterSequence": last, "RunId": "", "Limit": 100},
        ))["Errors"]
        assert [item["Sequence"] for item in newer] == [last + 1]


async def test_concurrent_acquire_is_atomic_and_admin_clear_is_role_gated(appliance):
    async with _serve(appliance) as (port, _), _client(port) as first, _client(port) as second:
        acquire = _cmd(first, "ControlSession", "AcquireControl")
        other = _cmd(second, "ControlSession", "AcquireControl")
        outcomes = await asyncio.gather(
            acquire.execute({"ClientName": "client-a", "LeaseTimeout": 60}),
            other.execute({"ClientName": "client-b", "LeaseTimeout": 60}),
            return_exceptions=True,
        )
        winners = [item for item in outcomes if isinstance(item, dict)]
        losers = [item for item in outcomes if isinstance(item, DefinedExecutionError)]
        assert len(winners) == 1 and len(losers) == 1
        assert str(losers[0].fully_qualified_identifier).endswith("/ControlLocked")
        state = (await _cmd(second, "ControlSession", "GetControlState").execute())["State"]
        assert state["Held"] is True and state["Owner"] in {"client-a", "client-b"}
        with pytest.raises(DefinedExecutionError) as failure:
            await _run(second, "blocked-run")
        assert _error(failure)[0] == "CubBusy"
        with pytest.raises(DefinedExecutionError) as failure:
            await _cmd(second, "ControlSession", "ForceReleaseControl").execute(
                {"AdminToken": "wrong", "RequestedBy": "intruder", "Reason": "test"},
            )
        assert _error(failure)[0] == "InvalidControlToken"
        previous = await _cmd(second, "ControlSession", "ForceReleaseControl").execute(
            {"AdminToken": ADMIN, "RequestedBy": "operator", "Reason": "shift change"},
        )
        assert previous["PreviousOwner"] == state["Owner"]
        audit = (await _cmd(second, "ErrorReporting", "GetErrors").execute(
            {"AfterSequence": 0, "RunId": "", "Limit": 100},
        ))["Errors"]
        assert any(json.loads(item["DetailsJson"]).get("requested_by") == "operator" for item in audit)
        statuses, result = await _run(second, "unblocked-run")
        assert result["State"] == "succeeded"
    assert _posts(appliance) == 1


async def test_lease_expiry_latches_loss_without_moving_and_requires_acknowledgement(appliance):
    presets = (*appliance.settings.presets, SLOW)
    async with _serve(appliance, presets=presets) as (port, connector), _client(port) as client:
        token = (await _cmd(client, "ControlSession", "AcquireControl").execute(
            {"ClientName": "orchestrator", "LeaseTimeout": 1},
        ))["ControlToken"]
        execution = await _cmd(client, "ControlSession", "ExecuteProtocolWithControl", observable=True).execute(
            {"ProtocolName": "slow-demo", "RunId": "lease-run", "ControlToken": token},
        )
        async with asyncio.timeout(5):
            while (await _cmd(client, "ControlSession", "GetControlState").execute())["State"]["LossState"] != "lost":
                await asyncio.sleep(0.05)
        state = (await _cmd(client, "ControlSession", "GetControlState").execute())["State"]
        assert state["LossOwner"] == "orchestrator"
        assert state["RunIdAtLoss"] == "lease-run"
        assert state["ConfiguredLossAction"] == "observe" and state["LossActionTaken"] == "none"
        assert state["MotionState"] == "unknown"
        assert state["RecoveryCategory"] == "operator_intervention"
        assert "AcknowledgeLoss" in state["AllowedNextActions"]
        await _finish(execution)
        prop = client.get_unobservable_property(f"{NS}/ApplianceState/v1/Property/CurrentStatus")
        async with asyncio.timeout(5):
            while (status := await prop.read())["Readiness"] == "busy":
                await asyncio.sleep(0.02)
        assert status["Readiness"] == "not_ready" and "control_loss_unacknowledged" in status["Reasons"]
        assert status["ControlLoss"] == "lost"
        with pytest.raises(DefinedExecutionError) as failure:
            await _run(client, "after-loss")
        assert _error(failure)[0] == "CubBusy"
        token = (await _cmd(client, "ControlSession", "AcquireControl").execute(
            {"ClientName": "orchestrator", "LeaseTimeout": 60},
        ))["ControlToken"]
        with pytest.raises(DefinedExecutionError) as failure:
            await _finish(await _cmd(client, "ControlSession", "ExecuteProtocolWithControl", observable=True).execute(
                {"ProtocolName": "wire-demo", "RunId": "after-loss", "ControlToken": token},
            ))
        assert _error(failure)[0] == "ControlLossLatched"
        await _cmd(client, "ControlSession", "AcknowledgeLoss").execute({"ControlToken": token, "Note": "deck inspected"})
        assert (await _cmd(client, "ControlSession", "GetControlState").execute())["State"]["LossState"] == "none"
        execution = await _cmd(client, "ControlSession", "ExecuteProtocolWithControl", observable=True).execute(
            {"ProtocolName": "wire-demo", "RunId": "after-loss", "ControlToken": token},
        )
        _, result = await _finish(execution)
        assert result["State"] == "succeeded"
        assert any(entry["event"] == "control_lost" for entry in connector.services.control.audit)
        submission = json.loads((await _cmd(client, "RunData", "GetRunData").execute(
            {"RunId": "after-loss"},
        ))["RunDataJson"])["submission"]
        assert submission["caller"] == {"name": "orchestrator", "authenticated": False,
                                        "source": "control_session_owner"}
        journal = connector.services.journal.list(run_id="lease-run")
        assert [item["code"] for item in journal] == ["control_loss_latched"]
        assert journal[0]["details"]["owner"] == "orchestrator"


async def test_status_reads_stay_bounded_while_a_run_executes(appliance):
    async with _serve(appliance) as (port, _), _client(port) as client, _client(port) as observer:
        prop = observer.get_unobservable_property(f"{NS}/ApplianceState/v1/Property/CurrentStatus")
        stream = await observer.get_observable_property(f"{NS}/ApplianceState/v1/Property/Status").subscribe()
        seen = []

        async def watch():
            async for value in stream:
                seen.append(value["Readiness"])

        watcher = asyncio.create_task(watch())
        execution = await _cmd(client, "ProtocolExecution", "ExecuteProtocol", observable=True).execute(
            {"ProtocolName": "wire-demo", "RunId": "load-run"},
        )
        async with asyncio.timeout(5):
            while (await prop.read())["Readiness"] != "busy":
                await asyncio.sleep(0.01)

        async def timed_read():
            started = time.perf_counter()
            value = await prop.read()
            return time.perf_counter() - started, value

        samples = await asyncio.gather(*(timed_read() for _ in range(50)))
        latencies = sorted(duration for duration, _ in samples)
        assert latencies[-1] < 1.0
        assert latencies[int(len(latencies) * 0.95)] < 0.5
        busy = [value for _, value in samples if value["Readiness"] == "busy"]
        assert busy and all(value["ActiveRunId"] == "load-run" and value["Stale"] is False for value in busy)
        await _finish(execution)
        async with asyncio.timeout(5):
            while (await prop.read())["Readiness"] != "ready":
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)
        watcher.cancel()
        assert "busy" in seen and seen[-1] == "ready"
        model = json.loads((await _cmd(client, "ApplianceState", "GetStateModel").execute())["StateModelJson"])
        assert {"ready", "busy", "not_ready", "degraded", "unavailable", "unknown"} == set(model["readiness_states"])
        assert {"from": "busy", "to": "ready", "action": "the active run reaches a terminal state, or CancelRun"} in model["readiness_recovery"]


async def test_self_state_moves_from_unknown_to_current_and_stale(appliance, tmp_path):
    async with _serve(appliance, state_dir=tmp_path / "state") as (port, _), _client(port) as client:
        states = (await _cmd(client, "InstrumentState", "GetInstrumentStates").execute())["Instruments"]
        camera = states[0]
        assert camera["Instrument"] == "camera"
        assert camera["CalibrationState"] == "unknown" and camera["QualificationState"] == "unknown"
        assert camera["SerialNumber"] == "not_reported" and camera["UsageRunCount"] == 0
        updated = (await _cmd(client, "InstrumentState", "RecordCalibration").execute(
            {"Instrument": "camera", "PerformedAt": "", "ValidFor": 30.0, "PerformedBy": "tech-1"},
        ))["Instrument"]
        assert updated["CalibrationState"] == "current" and updated["RecordSource"] == "runtime_record"
        old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
        updated = (await _cmd(client, "InstrumentState", "RecordQualification").execute(
            {"Instrument": "camera", "PerformedAt": old, "ValidFor": 365.0, "PerformedBy": "qa"},
        ))["Instrument"]
        assert updated["QualificationState"] == "stale"
        with pytest.raises(ValidationError):
            await _cmd(client, "InstrumentState", "RecordCalibration").execute(
                {"Instrument": "camera", "PerformedAt": "", "ValidFor": -1.0, "PerformedBy": "tech-1"},
            )
        with pytest.raises(DefinedExecutionError):
            await _cmd(client, "InstrumentState", "RecordCalibration").execute(
                {"Instrument": "nope", "PerformedAt": "", "ValidFor": 1.0, "PerformedBy": "tech-1"},
            )
        await _run(client, "usage-run")
        camera = (await _cmd(client, "InstrumentState", "GetInstrumentStates").execute())["Instruments"][0]
        assert camera["UsageRunCount"] == 1 and camera["UsageLastRunAt"].endswith("Z")
    async with _serve(appliance, state_dir=tmp_path / "state") as (port, _), _client(port) as client:
        camera = (await _cmd(client, "InstrumentState", "GetInstrumentStates").execute())["Instruments"][0]
        assert camera["CalibrationState"] == "current" and camera["QualificationState"] == "stale"


async def test_fault_scenarios_raise_typed_errors_through_the_public_surface(appliance):
    async with _serve(appliance, fault_injection=True, request_timeout_s=0.2) as (port, _), _client(port) as client:
        await _run(client, "fault-run")
        inject = _cmd(client, "FaultInjection", "InjectFault")
        scenarios = json.loads((await _cmd(client, "FaultInjection", "ListFaultScenarios").execute())["ScenariosJson"])
        assert set(scenarios["scenarios"]) == {"timeout", "disconnect", "busy", "ack_lost", "interrupted_result", "lock_conflict"}

        await inject.execute({"Scenario": "timeout", "Operation": "get_run", "Count": 1})
        with pytest.raises(DefinedExecutionError) as failure:
            await _cmd(client, "RunData", "GetRunData").execute({"RunId": "fault-run"})
        name, payload = _error(failure)
        assert name == "BackendUnavailable" and payload["injected"] is True
        assert payload["recovery_category"] == "inspect_then_retry"

        await inject.execute({"Scenario": "disconnect", "Operation": "list_runs", "Count": 1})
        with pytest.raises(DefinedExecutionError) as failure:
            await _cmd(client, "RunRecovery", "ListRuns").execute({"StateFilter": "any", "Limit": 5})
        assert _error(failure)[0] == "BackendUnavailable"

        await inject.execute({"Scenario": "busy", "Operation": "submit", "Count": 1})
        with pytest.raises(DefinedExecutionError) as failure:
            await _run(client, "busy-run")
        assert _error(failure)[0] == "CubBusy"

        await inject.execute({"Scenario": "interrupted_result", "Operation": "get_artifact", "Count": 1})
        artifact = _cmd(client, "RunResults", "GetArtifact")
        with pytest.raises(DefinedExecutionError):
            await artifact.execute({"RunId": "fault-run", "ArtifactName": "result.json"})
        content = (await artifact.execute({"RunId": "fault-run", "ArtifactName": "result.json"}))["Content"]
        details = (await _cmd(client, "RunData", "GetArtifactMetadata").execute({"RunId": "fault-run"}))["Artifacts"]
        assert hashlib.sha256(content).hexdigest() == next(d["Sha256"] for d in details if d["Name"] == "result.json")

        await inject.execute({"Scenario": "lock_conflict", "Operation": "any", "Count": 1})
        state = (await _cmd(client, "ControlSession", "GetControlState").execute())["State"]
        assert state["Owner"] == "fault-injector"
        with pytest.raises(DefinedExecutionError) as failure:
            await _run(client, "locked-run")
        assert _error(failure)[0] == "CubBusy"
        triggered = json.loads((await _cmd(client, "FaultInjection", "ClearFaults").execute())["TriggeredJson"])
        assert [item["kind"] for item in triggered] == ["timeout", "disconnect", "busy", "interrupted_result"]
        assert (await _cmd(client, "ControlSession", "GetControlState").execute())["State"]["Held"] is False
        _, result = await _run(client, "after-faults")
        assert result["State"] == "succeeded"
        errors = (await _cmd(client, "ErrorReporting", "GetErrors").execute(
            {"AfterSequence": 0, "RunId": "", "Limit": 100},
        ))["Errors"]
        assert sum(1 for item in errors if item["Injected"]) == 4


async def test_results_survive_api_and_sila_restart_from_a_fresh_client(appliance):
    async with _serve(appliance) as (port, _), _client(port) as client:
        await _run(client, "durable-run")
        before = (await _cmd(client, "RunData", "GetArtifactMetadata").execute({"RunId": "durable-run"}))["Artifacts"]
    reset_run_manager()
    async with _serve(appliance) as (port, _), _client(port) as fresh:
        after = (await _cmd(fresh, "RunData", "GetArtifactMetadata").execute({"RunId": "durable-run"}))["Artifacts"]
        assert {(a["Name"], a["Sha256"]) for a in after} == {(b["Name"], b["Sha256"]) for b in before}
        data = json.loads((await _cmd(fresh, "RunData", "GetRunData").execute({"RunId": "durable-run"}))["RunDataJson"])
        assert data["state"] == "succeeded" and data["result_status"] == "present"
        assert SERVER_UUID == data["submission"]["server_uuid"]
