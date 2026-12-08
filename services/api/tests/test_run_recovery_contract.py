"""Run listing, execution identity, structured failures, and durable replay."""

from __future__ import annotations

import hashlib
import json
import time

from tests.api_client import api_request
from cubos_api.app import create_app
from cubos_api.config import get_settings
from cubos_api.models.runs import RunRecord
from cubos_api.services.run_manager import RunManager, classify_failure, reset_run_manager
from cubos_api.services.run_store import RunStore


GANTRY_YAML = """\
name: test-gantry
gantry_type: cub
instruments:
  filmetrics:
    type: filmetrics
    vendor: kla
    serial_number: FM-0042
  camera:
    type: camera
    vendor: mount_only
"""
DECK_YAML = "labware: {}\n"
PROTOCOL_YAML = "protocol:\n  - home: null\n"


def _payload(run_id: str) -> dict:
    return {
        "run_id": run_id,
        "gantry_config": GANTRY_YAML,
        "deck_config": DECK_YAML,
        "protocol_yaml": PROTOCOL_YAML,
        "metadata": {"client": "c1"},
    }


def _wait(app, run_id: str, *states: str) -> dict:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        body = api_request(app, "GET", f"/api/v1/runs/{run_id}").json()
        if body["state"] in states:
            return body
        time.sleep(0.01)
    raise AssertionError(f"run {run_id} did not reach {states}")


def test_listing_reports_active_run_and_newest_first(monkeypatch):
    from cubos_api.routers import gantry as gantry_router

    released = []

    def slow(**_kwargs):
        while not released:
            time.sleep(0.01)
        return {"status": "ok"}

    monkeypatch.setattr(gantry_router, "run_protocol_on_session", slow)
    app = create_app()
    assert api_request(app, "POST", "/api/v1/runs", json=_payload("older")).status_code == 202
    listing = api_request(app, "GET", "/api/v1/runs").json()
    assert listing["active_run_id"] == "older"
    assert listing["runs"][0]["run_id"] == "older"
    assert listing["runs"][0]["metadata"] == {"client": "c1"}
    released.append(True)
    _wait(app, "older", "succeeded")
    assert api_request(app, "POST", "/api/v1/runs", json=_payload("newer")).status_code == 202
    _wait(app, "newer", "succeeded")

    listing = api_request(app, "GET", "/api/v1/runs").json()
    assert listing["active_run_id"] is None
    assert [run["run_id"] for run in listing["runs"]] == ["newer", "older"]
    assert listing["total"] == 2
    only = api_request(app, "GET", "/api/v1/runs", params={"state": "succeeded", "limit": 1}).json()
    assert [run["run_id"] for run in only["runs"]] == ["newer"]
    assert only["total"] == 2
    polled = api_request(app, "GET", "/api/v1/runs", params={"limit": 0}).json()
    assert polled == {"active_run_id": None, "total": 2, "runs": []}
    assert api_request(app, "GET", "/api/v1/runs", params={"limit": 5000}).status_code == 422
    assert api_request(app, "GET", "/api/v1/runs", params={"state": "bogus"}).status_code == 422


def test_execution_context_snapshots_identity_without_inventing_fields(monkeypatch):
    from cubos_api.routers import gantry as gantry_router

    monkeypatch.setattr(gantry_router, "run_protocol_on_session", lambda **_kwargs: {"status": "ok"})
    monkeypatch.setenv("CUBOS_BUILD_VERSION", "v9.9.9")
    app = create_app()
    api_request(app, "POST", "/api/v1/runs", json=_payload("ctx"))
    record = _wait(app, "ctx", "succeeded")
    context = record["execution_context"]
    assert context["mode"] == "hardware"
    assert context["captured_at"].endswith("Z")
    assert context["software"]["build_version"] == "v9.9.9"
    assert context["software"]["image_digest"] == "not_reported"
    assert context["controller"] == {
        "gantry_type": "cub", "firmware_version": "not_reported", "connection": "serial",
    }
    instruments = {item["name"]: item for item in context["instruments"]}
    assert instruments["filmetrics"]["serial_number"] == "FM-0042"
    assert instruments["filmetrics"]["firmware_version"] == "not_reported"
    assert instruments["camera"]["model"] == "not_reported"
    assert instruments["camera"]["vendor"] == "mount_only"


def test_failure_is_structured_with_stable_code(monkeypatch):
    from cubos.instruments.base_instrument import InstrumentError
    from cubos_api.routers import gantry as gantry_router

    def fail(**_kwargs):
        raise InstrumentError("probe did not answer")

    monkeypatch.setattr(gantry_router, "run_protocol_on_session", fail)
    app = create_app()
    api_request(app, "POST", "/api/v1/runs", json=_payload("broken"))
    record = _wait(app, "broken", "failed")
    failure = record["failure"]
    assert failure["code"] == "instrument_error"
    assert failure["category"] == "instrument"
    assert failure["exception_type"] == "InstrumentError"
    assert failure["occurred_at"].endswith("Z")
    assert failure["motion_state_at_failure"] == "unknown"
    listing = api_request(app, "GET", "/api/v1/runs").json()
    assert listing["runs"][0]["failure_code"] == "instrument_error"


def test_failure_classification_falls_back_to_internal_error():
    assert classify_failure(TimeoutError()) == ("timeout", "communication")
    assert classify_failure(KeyError("x")) == ("internal_error", "internal")


def test_artifact_details_carry_size_digest_and_media_type(monkeypatch):
    from cubos_api.routers import gantry as gantry_router

    monkeypatch.setattr(gantry_router, "run_protocol_on_session", lambda **_kwargs: {"status": "ok"})
    app = create_app()
    api_request(app, "POST", "/api/v1/runs", json=_payload("art"))
    _wait(app, "art", "succeeded")
    details = {
        item["name"]: item
        for item in api_request(app, "GET", "/api/v1/runs/art/artifacts").json()["details"]
    }
    protocol = details["protocol.yaml"]
    assert protocol["size_bytes"] == len(PROTOCOL_YAML.encode())
    assert protocol["sha256"] == hashlib.sha256(PROTOCOL_YAML.encode()).hexdigest()
    assert protocol["media_type"] == "application/yaml"
    assert protocol["role"] == "input"
    assert details["result.json"]["role"] == "output"
    assert details["result.json"]["media_type"] == "application/json"
    assert details["events.jsonl"]["media_type"] == "application/x-ndjson"


def test_torn_event_line_is_skipped_and_next_append_stays_parseable(tmp_path):
    store = RunStore(tmp_path / "runs")
    record = RunRecord(run_id="torn", state="queued", created_at=time.time())
    store.create(record, gantry_yaml="g: 1\n", deck_yaml="d: 1\n", protocol_yaml="p: 1\n")
    store.append_event("torn", state="running", message="started")
    with (store.run_dir("torn") / "events.jsonl").open("a", encoding="utf-8") as handle:
        handle.write('{"sequence": 3, "timest')

    reopened = RunStore(tmp_path / "runs")
    assert [event.sequence for event in reopened.events("torn")] == [1, 2]
    appended = reopened.append_event("torn", state="failed", message="after crash")
    assert appended.sequence == 3
    assert [event.message for event in RunStore(tmp_path / "runs").events("torn")] == [
        "run accepted", "started", "after crash",
    ]


def test_unreadable_record_and_stale_temp_files_do_not_break_listing(tmp_path):
    store = RunStore(tmp_path / "runs")
    record = RunRecord(run_id="good", state="succeeded", created_at=time.time())
    store.create(record, gantry_yaml="g: 1\n", deck_yaml="d: 1\n", protocol_yaml="p: 1\n")
    bad = store.run_dir("bad")
    bad.mkdir()
    (bad / "run.json").write_text("{not json", encoding="utf-8")
    (store.run_dir("good") / "result.json.tmp").write_text("partial", encoding="utf-8")
    assert [item.run_id for item in store.records()] == ["good"]
    assert store.artifact_path("good", "result.json.tmp") is None


def test_restart_marks_interrupted_run_failed_with_structured_code(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "run_dir", tmp_path / "runs")
    store = RunStore(tmp_path / "runs")
    record = RunRecord(run_id="cut", state="running", created_at=time.time())
    store.create(record, gantry_yaml="g: 1\n", deck_yaml="d: 1\n", protocol_yaml="p: 1\n")
    store.write(record)

    reset_run_manager()
    manager = RunManager(settings)
    recovered = manager.get("cut")
    assert recovered.state == "failed"
    assert recovered.failure["code"] == "run_interrupted_by_restart"
    assert recovered.failure["motion_state_at_failure"] == "unknown"
    events = [json.loads(line) for line in (store.run_dir("cut") / "events.jsonl").read_text().splitlines()]
    assert events[-1]["state"] == "failed"
