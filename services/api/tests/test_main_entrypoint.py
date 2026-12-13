"""Tests for the `python -m cubos_api` monorepo entrypoint."""

from __future__ import annotations

import logging
import os
import subprocess
import sys

import pytest


def test_main_warns_when_compiled_web_assets_are_missing(monkeypatch, tmp_path, caplog):
    from cubos_api import __main__ as api_main

    missing = tmp_path / "web" / "dist"
    monkeypatch.setattr(api_main, "FRONTEND_DIST", missing)
    monkeypatch.setattr(
        api_main,
        "CubOSSettings",
        lambda: type(
            "Settings",
            (),
            {"open_browser": False, "host": "127.0.0.1", "port": 8742},
        )(),
    )
    observed = {}
    monkeypatch.setattr(
        api_main.uvicorn,
        "run",
        lambda *args, **kwargs: observed.update({"args": args, "kwargs": kwargs}),
    )

    with caplog.at_level(logging.WARNING):
        api_main.main()

    assert "compiled web assets were not found" in caplog.text
    assert observed["args"] == ("cubos_api.app:create_app",)
    assert observed["kwargs"]["factory"] is True


@pytest.mark.parametrize("assets_exist", [True, False])
def test_main_checks_the_web_dist_served_by_the_app(tmp_path, assets_exist):
    dist = tmp_path / "compiled-ui"
    legacy_web_dir = tmp_path / "legacy-web"
    if assets_exist:
        dist.mkdir()
        (dist / "index.html").write_text("configured operator UI")
    else:
        (legacy_web_dir / "dist").mkdir(parents=True)

    env = {key: value for key, value in os.environ.items() if not key.startswith("CUBOS_")}
    env.update(
        CUBOS_WEB_DIST=str(dist),
        CUBOS_WEB_DIR=str(legacy_web_dir),
        CUBOS_CONFIG_DIR=str(tmp_path / "configs"),
        CUBOS_SETTINGS_FILE=str(tmp_path / "settings.json"),
        CUBOS_RUN_DIR=str(tmp_path / "runs"),
        CUBOS_DATA_DB_PATH=str(tmp_path / "data.sqlite"),
        CUBOS_OPEN_BROWSER="false",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import runpy
import uvicorn
from fastapi.testclient import TestClient

def serve(app_path, *, factory, host, port, reload):
    from cubos_api.app import create_app
    assert app_path == "cubos_api.app:create_app" and factory
    with TestClient(create_app(), base_url=f"http://{host}:{port}") as client:
        response = client.get("/")
        print(response.status_code)
        print(response.text)

uvicorn.run = serve
runpy.run_module("cubos_api", run_name="__main__")
""",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    if assets_exist:
        assert "200\nconfigured operator UI" in result.stdout
        assert "compiled web assets were not found" not in result.stderr
    else:
        assert "404\n" in result.stdout
        assert f"compiled web assets were not found at {dist}" in result.stderr
