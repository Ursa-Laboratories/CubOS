"""Config endpoints must read the UTF-8 files they write in any locale."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(os.name == "nt", reason="Uses the POSIX C locale")

REASON = "Wait for 20 \u00b0C \u2014 \u03bcL sample"
CONTENT = f"# \u00c9chantillon\nprotocol:\n  - pause:\n      seconds: 0\n      reason: {REASON}\n"


def _requests_in_ascii_locale(tmp_path, requests):
    env = {
        **{key: value for key, value in os.environ.items() if not key.startswith("CUBOS_")},
        "LC_ALL": "C",
        "PYTHONCOERCECLOCALE": "0",
        "CUBOS_CONFIG_DIR": str(tmp_path),
        "CUBOS_SETTINGS_FILE": str(tmp_path / "settings.json"),
        "CUBOS_RUN_DIR": str(tmp_path / "runs"),
        "CUBOS_DATA_DB_PATH": str(tmp_path / "data.db"),
    }
    result = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", """
import asyncio
import json
import locale
import sys

import httpx
from cubos_api.app import create_app

assert locale.getpreferredencoding(False).lower() in {"ascii", "ansi_x3.4-1968"}

async def main():
    transport = httpx.ASGITransport(app=create_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8742") as client:
        responses = []
        for request in json.load(sys.stdin):
            response = await client.request(**request)
            responses.append({"status": response.status_code, "body": response.text})
    print(json.dumps(responses))

asyncio.run(main())
"""],
        input=json.dumps(requests),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=True,
    )
    return json.loads(result.stdout)


def test_structured_protocol_save_read_and_resave_preserve_unicode(tmp_path: Path):
    body = {"protocol": [{"command": "pause", "args": {"seconds": 0, "reason": REASON}}]}
    requests = [
        {"method": "PUT", "url": "/api/v1/protocol/sample.yaml", "json": body},
        {"method": "GET", "url": "/api/v1/protocol/sample.yaml"},
        {"method": "PUT", "url": "/api/v1/protocol/sample.yaml", "json": body},
    ]

    responses = _requests_in_ascii_locale(tmp_path, requests)

    assert [response["status"] for response in responses] == [200, 200, 200], responses
    assert json.loads(responses[1]["body"])["steps"][0]["args"]["reason"] == REASON
    assert REASON in (tmp_path / "sample.yaml").read_text(encoding="utf-8")


def test_flat_config_discovery_includes_unicode_protocol(tmp_path: Path):
    (tmp_path / "sample.yaml").write_text(CONTENT, encoding="utf-8")

    response, = _requests_in_ascii_locale(
        tmp_path, [{"method": "GET", "url": "/api/v1/protocol/configs"}],
    )

    assert response["status"] == 200, response
    assert json.loads(response["body"]) == ["sample.yaml"]


@pytest.mark.parametrize("method", ["GET", "PUT"])
def test_raw_config_roundtrip_preserves_unicode(tmp_path: Path, method: str):
    original = CONTENT if method == "GET" else "protocol: []\n"
    (tmp_path / "sample.yaml").write_text(original, encoding="utf-8")
    request = {"method": method, "url": "/api/v1/raw/sample.yaml"}
    if method == "PUT":
        request["json"] = {"content": CONTENT}

    response, = _requests_in_ascii_locale(tmp_path, [request])

    assert response["status"] == 200, response
    assert json.loads(response["body"]) == {"content": CONTENT}
    assert (tmp_path / "sample.yaml").read_text(encoding="utf-8") == CONTENT
