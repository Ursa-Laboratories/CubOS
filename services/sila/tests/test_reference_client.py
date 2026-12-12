"""The example reference client reaches its documented end states against a live server."""

from __future__ import annotations

from dataclasses import replace
import importlib.util
import json
from pathlib import Path

from cubos_sila.connector import CubOSConnector

from test_integration import appliance  # noqa: F401 - pytest fixture


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "client.py"


def _load():
    spec = importlib.util.spec_from_file_location("cubos_sila_reference_client", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_hello_world_and_controlled_run_reach_documented_end_states(appliance, monkeypatch):
    client = _load()
    shown = []
    monkeypatch.setattr(client, "show", lambda value: shown.append(json.loads(json.dumps(value, default=str))))

    def _outputs(_ignored=None):
        values = list(shown)
        shown.clear()
        return values
    connector = CubOSConnector(replace(appliance.settings, port=0, status_refresh_interval_s=0.05), backend=appliance.backend)
    await connector.start()
    try:
        port = connector.sila_server._address.rsplit(":", 1)[1]
        base = ["--port", port]
        await client.run(client.parser().parse_args([*base, "inspect"]))
        hello = _outputs()
        assert hello[0]["uuid"] == appliance.settings.server_uuid
        assert "ai.ursalabs/cubos.appliance/ControlSession/v1" in hello[1]["features"]

        await client.run(client.parser().parse_args(
            [*base, "controlled-run", "wire-demo", "--run-id", "ref-run", "--lease", "5"],
        ))
        outputs = _outputs()
        assert {"state": "succeeded"} in outputs
        data = outputs[-1]
        assert data["run_id"] == "ref-run" and data["state"] == "succeeded"
        assert data["execution_context"]["mode"] == "mock"
        assert all(item["sha256"] for item in data["artifacts"])

        await client.run(client.parser().parse_args([*base, "recover", "--run-id", "ref-run"]))
        recovered = _outputs()
        assert {"recovered": "ref-run", "state": "succeeded"} in recovered

        await client.run(client.parser().parse_args([*base, "status"]))
        status, control = _outputs()
        assert status["Readiness"] in {"ready", "unknown"}
        assert control["State"]["Held"] is False

        await client.run(client.parser().parse_args([*base, "errors"]))
        clock, errors = _outputs()
        assert clock["Clock"]["Timezone"] == "UTC"
        assert errors == {"Errors": []}
    finally:
        await connector.stop()
