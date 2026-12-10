import math

import pytest

from cubos.gantry.errors import LocationNotFound, MillConnectionError, StatusReturnError
from cubos.gantry.session import (
    CalibrationBlockedError,
    GantryAlarmError,
    GantryNotConnectedError,
    GantrySession,
    GantrySessionHealthCheckError,
    MovementOutOfBoundsError,
)
from cubos.motion_planning import NoRouteError

from .test_session import FakeGantry, GANTRY_YAML


INSTRUMENT = """\
instruments:
  asmi:
    type: asmi
    vendor: vernier
    offset_x: 2
    offset_y: -3
    depth: 5
    motion_envelope:
      box:
        offset: {x: -1, y: -1, z: 0}
        size: {x: 2, y: 2, z: 5}
"""

DECK_YAML = """\
labware:
  plate_holder:
    type: well_plate_holder
    name: Plate holder
    location: {x: 50, y: 100, z: 15}
    well_plate:
      rows: 16
      columns: 24
      calibration:
        a1: {x: 50, y: 100}
        a2: {x: 54.5, y: 100}
      x_offset: 4.5
      y_offset: 4.5
  waste:
    type: tip_disposal
    name: Waste
    location: {x: 250, y: 70, z: 15}
    height: 10
"""

ROUTED_DECK = """\
motion_planning: {clearance_mm: 2}
labware:
  waste:
    type: tip_disposal
    name: Waste
    location: {x: 80, y: 20, z: 15}
    height: 10
    motion:
      box:
        anchor: location
        offset: {x: -4, y: -4, z: -10}
        size: {x: 8, y: 8, z: 10}
  blocker:
    type: tip_disposal
    name: Blocker
    location: {x: 44, y: 20, z: 0}
    height: 80
    motion:
      box:
        anchor: location
        offset: {x: -5, y: -5, z: 0}
        size: {x: 10, y: 10, z: 80}
"""


class DeckMoveGantry(FakeGantry):
    def move_to(self, **kwargs):
        assert kwargs["xy_feed_rate"] == 2000
        self.move_linear_to(kwargs["x"], kwargs["y"], kwargs["z"])

    def move_linear_to(self, x, y, z):
        self.calls.append(("linear", (x, y, z)))
        self.coords = {"x": x, "y": y, "z": z}


@pytest.fixture
def setup(tmp_path):
    gantry_path = tmp_path / "gantry.yaml"
    gantry_path.write_text(GANTRY_YAML.replace("instruments: {}\n", INSTRUMENT))
    deck_path = tmp_path / "deck.yaml"
    deck_path.write_text(DECK_YAML)
    session = GantrySession(gantry_factory=DeckMoveGantry)
    session.connect(gantry_path, filename=gantry_path.name)
    controller = DeckMoveGantry.instances[-1]
    controller.calls.clear()
    return session, controller, deck_path


def move(
    session, deck_path, *, target="plate_holder.plate.P24", instrument="asmi",
    filename="gantry.yaml", expected_position=None,
):
    if expected_position is None:
        expected_position = (
            {"x": 250, "y": 70, "z": 15} if target == "waste"
            else {"x": 153.5, "y": 32.5, "z": 20}
        )
    return session.move_to_deck_target(
        deck_path=deck_path,
        target=target,
        instrument=instrument,
        expected_gantry_filename=filename,
        expected_position=expected_position,
    )


def motions(controller):
    return [coords for command, coords in controller.calls if command == "linear"]


def test_hover_uses_nested_384_well_and_mounted_offsets(setup):
    session, controller, deck = setup
    position = move(session, deck)
    assert motions(controller) == [(10, 20, 80), (151.5, 35.5, 80)]
    assert (position.x, position.y, position.z) == (151.5, 35.5, 80)
    assert all(command in {"linear", "read_grbl_settings"} for command, _ in controller.calls)


def test_hover_resolves_other_protocol_targets_and_stationary_move(setup):
    session, controller, deck = setup
    controller.coords = {"x": 248, "y": 73, "z": 80}
    position = move(session, deck, target="waste")
    assert position.status == "Idle"
    assert motions(controller) == []


@pytest.mark.parametrize("status", ["<Jog|WPos:10,20,30>", "Run", "<Hold:0|WPos:10,20,30>", "Unknown"])
def test_hover_rejects_non_idle_controller(setup, status):
    session, controller, deck = setup
    controller.status = status
    with pytest.raises(GantrySessionHealthCheckError, match="Idle"):
        move(session, deck)
    assert motions(controller) == []


def test_hover_rejects_unverified_position(setup, monkeypatch):
    session, controller, deck = setup
    monkeypatch.setattr(controller, "get_position_info", lambda: {
        "status": "Idle", "coords": controller.coords, "work_pos": None,
    })
    with pytest.raises(GantrySessionHealthCheckError, match="work position"):
        move(session, deck)
    controller.coords["x"] = math.nan
    monkeypatch.undo()
    with pytest.raises(GantrySessionHealthCheckError, match="work position"):
        move(session, deck)
    assert motions(controller) == []


@pytest.mark.parametrize(
    "flag,value",
    [
        ("_calibration_warning", "GRBL settings differ."),
        ("_calibration_jog_bypass_working_volume", True),
        ("_position_reference_untrusted", True),
        ("_calibration_frame_unverified", True),
    ],
)
def test_hover_rejects_untrusted_reference(setup, monkeypatch, flag, value):
    session, controller, deck = setup
    monkeypatch.setattr(session, flag, value)
    with pytest.raises(CalibrationBlockedError):
        move(session, deck)
    assert motions(controller) == []


def test_hover_rejects_other_gantry_and_disconnected_gantry(setup):
    session, controller, deck = setup
    with pytest.raises(GantrySessionHealthCheckError, match="differs"):
        move(session, deck, filename="other.yaml")
    session.disconnect()
    with pytest.raises(GantryNotConnectedError):
        move(session, deck)
    assert motions(controller) == []


def test_hover_rejects_invalid_targets_before_lift(setup):
    session, controller, deck = setup
    with pytest.raises(ValueError, match="Cannot resolve deck target"):
        move(session, deck, target="plate_holder.plate.Q24")
    with pytest.raises(ValueError, match="Cannot resolve deck target"):
        move(session, deck.with_name("missing.yaml"))
    with pytest.raises(ValueError, match="Unknown mounted instrument"):
        move(session, deck, instrument="unknown")
    deck.write_text(DECK_YAML.replace("x: 250", "x: 330"))
    with pytest.raises(MovementOutOfBoundsError, match="X=328"):
        move(session, deck, target="waste", expected_position={"x": 330, "y": 70, "z": 15})
    deck.write_text(DECK_YAML.replace("70, z: 15", "70, z: 76"))
    with pytest.raises(MovementOutOfBoundsError, match="cannot clear"):
        move(session, deck, target="waste", expected_position={"x": 250, "y": 70, "z": 76})
    assert motions(controller) == []


@pytest.mark.parametrize("exception", [None, StatusReturnError("ALARM:1")])
def test_hover_rejects_alarm_and_latches_reference(setup, monkeypatch, exception):
    session, controller, deck = setup

    def alarm_position():
        if exception is not None:
            raise exception
        return {"status": "<Alarm|WPos:10,20,30>"}

    monkeypatch.setattr(controller, "get_position_info", alarm_position)
    with pytest.raises(GantryAlarmError, match="Controller fault"):
        move(session, deck)
    assert session.calibration_warning
    assert motions(controller) == []


def test_hover_stops_if_lift_did_not_complete(setup, monkeypatch):
    session, controller, deck = setup
    monkeypatch.setattr(controller, "move_linear_to", lambda *point: controller.calls.append(("linear", point)))
    with pytest.raises(GantrySessionHealthCheckError, match="did not reach"):
        move(session, deck)
    assert motions(controller) == [(10, 20, 80)]


@pytest.mark.parametrize("exception", [MillConnectionError("unplugged"), StatusReturnError("ALARM:2")])
def test_hover_stops_if_lift_faults(setup, monkeypatch, exception):
    session, controller, deck = setup

    def fault_on_lift(*point):
        controller.calls.append(("linear", point))
        raise exception

    monkeypatch.setattr(controller, "move_linear_to", fault_on_lift)
    expected_error = MillConnectionError if isinstance(exception, MillConnectionError) else GantryAlarmError
    with pytest.raises(expected_error):
        move(session, deck)
    assert motions(controller) == [(10, 20, 80)]


def test_hover_rejects_idle_with_active_limit_input(setup):
    session, controller, deck = setup
    controller.status = "<Idle|WPos:10,20,30|Pn:X>"
    with pytest.raises(GantryAlarmError, match="Controller fault"):
        move(session, deck)
    assert motions(controller) == []


def test_hover_rejects_unreadable_position(setup, monkeypatch):
    session, controller, deck = setup

    def missing_position():
        raise LocationNotFound("no WPos")

    monkeypatch.setattr(controller, "get_position_info", missing_position)
    with pytest.raises(GantrySessionHealthCheckError, match="work position"):
        move(session, deck)
    assert motions(controller) == []


def test_routed_hover_detours_around_blocker(setup):
    session, controller, deck = setup
    deck.write_text(ROUTED_DECK.replace("y: 20, z: 15", "y: 17, z: 15"))
    position = move(session, deck, target="waste", expected_position={"x": 80, "y": 17, "z": 15})
    points = motions(controller)
    assert points[0] == (10, 20, 80)
    assert len(points) >= 4
    assert all(z == 80 for _, _, z in points)
    assert (position.x, position.y, position.z) == (78, 20, 80)


def test_routed_hover_rejects_impassable_blocker_before_lift(setup):
    session, controller, deck = setup
    deck.write_text(ROUTED_DECK.replace("y: -5, z: 0", "y: -25, z: 0").replace("y: 10, z: 80", "y: 240, z: 80"))
    with pytest.raises(NoRouteError):
        move(session, deck, target="waste", expected_position={"x": 80, "y": 20, "z": 15})
    assert motions(controller) == []


def test_hover_rejects_busy_session(setup):
    session, controller, deck = setup
    with session.operation_lock:
        with pytest.raises(GantrySessionHealthCheckError, match="busy"):
            move(session, deck)
    assert motions(controller) == []


def test_hover_rechecks_calibration_before_sending_movement(setup):
    session, controller, deck = setup
    controller.grbl_settings["$132"] = "100"
    with pytest.raises(CalibrationBlockedError, match=r"\$132"):
        move(session, deck)
    assert motions(controller) == []


def test_hover_rejects_stale_selected_coordinates(setup):
    session, controller, deck = setup
    deck.write_text(DECK_YAML.replace("x: 250", "x: 251"))
    with pytest.raises(GantrySessionHealthCheckError, match="Saved deck target changed"):
        move(session, deck, target="waste")
    assert motions(controller) == []


def test_hover_compares_rounded_position_but_moves_to_saved_coordinates(setup):
    session, controller, deck = setup
    position = move(session, deck, expected_position={"x": 153.5008, "y": 32.5, "z": 20})
    assert (position.x, position.y, position.z) == (151.5, 35.5, 80)


def test_operator_feed_hold_interrupts_active_hover_without_waiting_for_lock(setup, monkeypatch):
    session, controller, deck = setup
    lift = controller.move_linear_to
    interrupts = []
    monkeypatch.setattr(controller, "feed_hold_realtime", lambda: interrupts.append("hold"), raising=False)

    def hold_during_lift(*point):
        lift(*point)
        session.feed_hold()

    monkeypatch.setattr(controller, "move_linear_to", hold_during_lift)
    with pytest.raises(GantrySessionHealthCheckError, match="stopped by feed hold"):
        move(session, deck)
    assert interrupts == ["hold"]
    assert motions(controller) == [(10, 20, 80)]
