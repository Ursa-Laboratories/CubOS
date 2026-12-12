"""Run summaries must agree with persisted outcomes after offline failures."""

import sqlite3
from pathlib import Path

import pytest
import serial
import yaml
from cubos.data import DataStore, FluidStateReconciliationRequiredError
from cubos.deck.loader import load_deck_from_yaml_safe
from cubos.gantry import Gantry
from cubos.instruments.pipette.exceptions import (
    PipetteConnectionError,
    PipetteTimeoutError,
)
from cubos.instruments.pipette.vendors.opentrons import OpentronsPipette
from cubos.tools import run_protocol

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/configs/pipette_tip_transfer"


@pytest.fixture
def mock_run(tmp_path, monkeypatch):
    def forbid_serial(*args, **kwargs):
        pytest.fail("Mock CLI test attempted to open a serial transport")

    monkeypatch.setattr(serial.Serial, "open", forbid_serial)
    monkeypatch.setattr(run_protocol, "project_root", tmp_path)
    for filename in ("gantry.yaml", "deck.yaml"):
        (tmp_path / filename).write_text(
            (FIXTURES / filename).read_text(encoding="utf-8"), encoding="utf-8",
        )
    protocol = {"protocol": [
        {"home": None},
        {"pick_up_tip": {"position": "tip_rack.A1"}},
        {"transfer": {
            "source": "plate.A1", "destination": "plate.B1", "volume_ul": 50.0,
        }},
        {"transfer": {
            "source": "plate.A1", "destination": "plate.B2", "volume_ul": 25.0,
        }},
        {"drop_tip": {"position": "tip_disposal.discard"}},
        {"home": None},
    ]}
    (tmp_path / "protocol.yaml").write_text(yaml.safe_dump(protocol), encoding="utf-8")
    (tmp_path / "water.yaml").write_text(yaml.safe_dump({"fluids": {
        "plate.A1": {"volume_ul": 150.0, "composition": {"water": 150.0}},
    }}), encoding="utf-8")
    return [
        str(tmp_path / "gantry.yaml"),
        str(tmp_path / "deck.yaml"),
        str(tmp_path / "protocol.yaml"),
        "--mock", "--database", str(tmp_path / "run.db"),
        "--initial-fluids", str(tmp_path / "water.yaml"),
    ]


def _read_outcome(tmp_path):
    store = DataStore(tmp_path / "run.db")
    try:
        snapshot = store.get_fluid_snapshot(1)
    finally:
        store.close()
    with sqlite3.connect(tmp_path / "run.db") as connection:
        status, = connection.execute("SELECT status FROM campaigns").fetchone()
    volumes = {
        item["location_id"]: item["current_volume_ul"]
        for item in snapshot["containers"]
        if item["labware_key"] == "plate"
    }
    return status, snapshot, volumes


@pytest.mark.parametrize("error_type,exit_code", [
    (PipetteTimeoutError, 1),
    (PipetteConnectionError, 1),
    (KeyboardInterrupt, 130),
])
def test_interrupted_cli_does_not_claim_zero_executed_steps(
    mock_run, tmp_path, monkeypatch, capsys, error_type, exit_code,
):
    events = []
    dispense = OpentronsPipette.dispense
    disconnect_pipette = OpentronsPipette.disconnect
    disconnect_gantry = Gantry.disconnect

    def fail_second_dispense(self, volume_ul, speed=50.0):
        assert self._offline
        events.append(("dispense", volume_ul))
        if volume_ul == 25.0:
            raise error_type("injected second-dispense interruption")
        return dispense(self, volume_ul, speed)

    def record_pipette_disconnect(self):
        assert self._offline
        events.append(("pipette_disconnect", None))
        return disconnect_pipette(self)

    def record_gantry_disconnect(self):
        assert self._offline
        events.append(("gantry_disconnect", None))
        return disconnect_gantry(self)

    monkeypatch.setattr(OpentronsPipette, "dispense", fail_second_dispense)
    monkeypatch.setattr(OpentronsPipette, "disconnect", record_pipette_disconnect)
    monkeypatch.setattr(Gantry, "disconnect", record_gantry_disconnect)

    with pytest.raises(SystemExit) as error:
        run_protocol.main(mock_run)
    assert error.value.code == exit_code
    assert events == [
        ("dispense", 50.0), ("dispense", 25.0),
        ("pipette_disconnect", None), ("gantry_disconnect", None),
    ]
    status, snapshot, volumes = _read_outcome(tmp_path)
    assert status == "failed"
    assert {key: volumes[key] for key in ("A1", "B1", "B2")} == {
        "A1": 100.0, "B1": 50.0, "B2": 0.0,
    }
    assert [op["status"] for op in snapshot["operations"]] == [
        "applied", "reconciliation_required",
    ]
    store = DataStore(tmp_path / "run.db")
    try:
        deck_path = tmp_path / "deck.yaml"
        with pytest.raises(FluidStateReconciliationRequiredError):
            store.resume_fluid_state(1, deck_path, load_deck_from_yaml_safe(deck_path))
    finally:
        store.close()
    output = capsys.readouterr().out
    assert "Protocol did not complete" in output
    assert "0 steps executed" not in output
    assert "Protocol complete" not in output
    assert "Linked fluid state ID: 1" in output


@pytest.mark.parametrize("export_fails", [False, True])
def test_cli_reports_completed_execution_even_if_export_fails(
    mock_run, tmp_path, monkeypatch, capsys, export_fails,
):
    if export_fails:
        def fail_export(*args, **kwargs):
            raise OSError("injected export failure")

        monkeypatch.setattr(run_protocol, "export_campaign_results_csvs", fail_export)
        with pytest.raises(SystemExit) as error:
            run_protocol.main(mock_run)
        assert error.value.code == 1
    else:
        run_protocol.main(mock_run)

    status, snapshot, volumes = _read_outcome(tmp_path)
    assert status == "completed"
    assert {key: volumes[key] for key in ("A1", "B1", "B2")} == {
        "A1": 75.0, "B1": 50.0, "B2": 25.0,
    }
    assert [op["status"] for op in snapshot["operations"]] == ["applied", "applied"]
    output = capsys.readouterr().out
    assert "Protocol complete — 6 steps executed." in output
    assert "Protocol did not complete" not in output
    assert ("ERROR exporting result CSVs" in output) is export_fails
