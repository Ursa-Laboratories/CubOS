"""Mix strokes must fit the selected pipette before the first protocol step."""

from pathlib import Path

import pytest
import yaml

from cubos.protocol_engine.setup_validator import run_setup_validation
from cubos.tools import run_protocol

FIXTURE = Path(__file__).parents[1] / "fixtures/configs/pipette_tip_transfer"


def mix_protocol(tmp_path, volume):
    protocol = yaml.safe_load((FIXTURE / "protocol.yaml").read_text())
    protocol["protocol"].insert(3, {
        "mix": {"position": "plate.B1", "volume_ul": volume, "cycles": 2},
    })
    path = tmp_path / "mix.yaml"
    path.write_text(yaml.safe_dump(protocol))
    return path


@pytest.mark.parametrize("gantry,volume", [
    ("gantry_sartorius.yaml", 40),
    ("gantry.yaml", 201),
])
def test_cli_rejects_bad_mix_before_preceding_transfer(
    tmp_path, monkeypatch, capsys, gantry, volume,
):
    def unexpected_run(*args, **kwargs):
        pytest.fail("An invalid mix reached protocol execution")

    monkeypatch.setattr(run_protocol, "run_on_hardware", unexpected_run)
    database = tmp_path / "unused.db"
    with pytest.raises(SystemExit) as failure:
        run_protocol.main([
            str(FIXTURE / gantry), str(FIXTURE / "deck.yaml"),
            str(mix_protocol(tmp_path, volume)), "--mock", "--database", str(database),
        ])
    assert failure.value.code == 1
    output = capsys.readouterr().out
    assert "mix" in output and "range" in output and f"{volume}" in output
    assert not database.exists()


@pytest.mark.parametrize("gantry,volume", [
    ("gantry_sartorius.yaml", 50),
    ("gantry_sartorius.yaml", 49.9),  # Rounds to the minimum settable volume.
    ("gantry.yaml", 200),
])
def test_mix_accepts_driver_boundary_volumes(tmp_path, gantry, volume):
    result = run_setup_validation(
        FIXTURE / gantry, FIXTURE / "deck.yaml", mix_protocol(tmp_path, volume),
    )
    assert result.passed, result.output
