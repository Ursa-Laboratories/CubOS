"""Transfer volumes must fail preflight before any earlier protocol step runs."""

from pathlib import Path

import pytest
import serial
import yaml
from cubos.gantry.gantry import Gantry
from cubos.protocol_engine.setup import run_on_hardware
from cubos.protocol_engine.setup_validator import run_setup_validation
from cubos.tools import run_protocol
from cubos.validation.errors import ProtocolSemanticValidationError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/configs/fluid_state_resume"
INVALID_VOLUMES = [
    pytest.param(-1.0, id="negative"),
    pytest.param(0.0, id="zero"),
    pytest.param(1.0, id="below-model-minimum"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
]


@pytest.fixture(autouse=True)
def forbid_serial(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A software-only preflight test attempted serial I/O")

    monkeypatch.setattr(serial.Serial, "open", forbidden)


def write_protocol(tmp_path, volume):
    path = tmp_path / "protocol.yaml"
    path.write_text(yaml.safe_dump({"protocol": [
        {"pick_up_tip": {"position": "tip_rack.A1"}},
        {"transfer": {
            "source": "reagents.buffer", "destination": "assay_plate.A1",
            "volume_ul": 50.0,
        }},
        {"transfer": {
            "source": "reagents.buffer", "destination": "assay_plate.A2",
            "volume_ul": volume,
        }},
        {"drop_tip": {"position": "tip_disposal.discard"}},
    ]}), encoding="utf-8")
    return path


@pytest.mark.parametrize("volume", INVALID_VOLUMES)
def test_cli_rejects_invalid_transfer_before_connecting(
    tmp_path, monkeypatch, capsys, volume,
):
    protocol = write_protocol(tmp_path, volume)
    database = tmp_path / "state.db"
    connections = []
    original_connect = Gantry.connect

    def record_connect(self):
        connections.append(self)
        return original_connect(self)

    monkeypatch.setattr(Gantry, "connect", record_connect)
    monkeypatch.setattr(run_protocol, "project_root", tmp_path)

    with pytest.raises(SystemExit) as exc:
        run_protocol.main([
            str(FIXTURES / "gantry.yaml"), str(FIXTURES / "deck.yaml"),
            str(protocol), "--mock", "--database", str(database),
            "--initial-fluids", str(FIXTURES / "initial_fluids.yaml"),
        ])

    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert "Aborting — validation did not pass." in output
    assert "step 2 (transfer)" in output
    assert not connections
    assert not database.exists()


@pytest.mark.parametrize("volume", INVALID_VOLUMES)
def test_shared_run_rejects_invalid_transfer_before_connecting(
    tmp_path, monkeypatch, volume,
):
    from cubos.data import DataStore

    protocol = write_protocol(tmp_path, volume)
    connections = []
    monkeypatch.setattr(Gantry, "connect", lambda self: connections.append(self))
    store = DataStore(tmp_path / "shared.db")
    try:
        with pytest.raises(ProtocolSemanticValidationError):
            run_on_hardware(
                FIXTURES / "gantry.yaml", FIXTURES / "deck.yaml", protocol,
                mock_mode=True, data_store=store,
                initial_fluids=FIXTURES / "initial_fluids.yaml",
            )
        assert not connections
        assert store._conn.execute("SELECT COUNT(*) FROM fluid_state_sessions").fetchone()[0] == 0
    finally:
        store.close()


@pytest.mark.parametrize("volume", [20.0, 50.0, 200.0, 201.0, 600.0])
def test_transfer_preflight_accepts_model_bounds_and_splittable_volumes(tmp_path, volume):
    result = run_setup_validation(
        FIXTURES / "gantry.yaml", FIXTURES / "deck.yaml",
        write_protocol(tmp_path, volume),
    )
    assert result.passed, result.output
