"""Tests for RoomPresenceStateMachine core lifecycle, holding, LLM verification, and overrides."""

import pytest

from custom_components.presence_detection_designer.const import OccupancyState
from custom_components.presence_detection_designer.engine.evidence_snapshot import (
    RoomEvidenceSnapshot,
)
from custom_components.presence_detection_designer.engine.state_machine import (
    RoomPresenceStateMachine,
)


@pytest.mark.requirement("STATE-01", category="STATE", req_type="PositiveFeature")
def test_open_mode_trigger_and_timeout():
    """@requirement STATE-01: Trigger activation, cooling entry, t-1 boundary, and vacancy."""
    sm = RoomPresenceStateMachine(
        name="Living Room",
        inactivity_timeout=10,
        llm_enabled=False,
    )
    assert sm.is_present is False
    assert sm.state == OccupancyState.VACANT

    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.pir"}),
            human_present=True,
            last_trigger_entity="binary_sensor.pir",
        ),
        now_ts=100.0,
    )
    assert sm.is_present is True
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED
    assert sm.last_trigger_entity == "binary_sensor.pir"

    sm.apply_evidence(RoomEvidenceSnapshot(), now_ts=110.0)
    assert sm.is_present is True
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.cooling_remaining_sec == 10

    # Boundary t - 1 (9s total) still cooling
    assert sm.advance_time(9.0, now_ts=119.0) is None
    assert sm.cooling_remaining_sec == 1
    assert sm.is_present is True
    assert sm.state == OccupancyState.OCCUPIED_COOLING

    # Boundary t (10s total) vacates
    action = sm.advance_time(1.0, now_ts=120.0)
    assert action == "VACATED"
    assert sm.is_present is False
    assert sm.state == OccupancyState.VACANT


@pytest.mark.requirement("GUARD-01", category="GUARD", req_type="FailClosedGuardrail")
def test_sustaining_condition_holds_with_finite_max_hold_cap():
    """@requirement GUARD-01: Sustaining condition holds in occupied_holding and expires at max_hold_timeout."""
    sm = RoomPresenceStateMachine(
        name="Living Room",
        inactivity_timeout=10,
        max_hold_timeout=60,
        llm_enabled=False,
    )
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.pir"}),
            active_conditions=("media_player.tv == playing",),
            human_present=True,
        ),
        now_ts=100.0,
    )
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED

    sm.apply_evidence(
        RoomEvidenceSnapshot(active_conditions=("media_player.tv == playing",)),
        now_ts=110.0,
    )
    assert sm.is_present is True
    assert sm.state == OccupancyState.OCCUPIED_HOLDING

    # Boundary t - 1 (59s) still holding
    assert sm.advance_time(59.0, now_ts=169.0) is None
    assert sm.state == OccupancyState.OCCUPIED_HOLDING

    # Boundary t (60s) expires holding -> OCCUPIED_COOLING even while condition remains active
    sm.advance_time(1.0, now_ts=170.0)
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.cooling_remaining_sec == 10

    assert sm.advance_time(10.0, now_ts=180.0) == "VACATED"
    assert sm.state == OccupancyState.VACANT


@pytest.mark.requirement("GUARD-05", category="GUARD", req_type="FailClosedGuardrail")
def test_llm_verification_extension():
    """@requirement GUARD-05: Cooling expiration triggers LLM verification; confirmation extends cooling."""
    sm = RoomPresenceStateMachine(
        name="Den",
        inactivity_timeout=5,
        extend_timeout=60,
        llm_enabled=True,
    )
    sm.apply_evidence(
        RoomEvidenceSnapshot(active_triggers=frozenset({"binary_sensor.pir"}), human_present=True),
        now_ts=100.0,
    )
    sm.apply_evidence(RoomEvidenceSnapshot(), now_ts=105.0)

    action = sm.advance_time(5.0, now_ts=110.0)
    assert action == "REQUEST_LLM_VERIFY"
    assert sm.state == OccupancyState.OCCUPIED_VERIFYING
    assert sm.is_present is True

    sm.handle_llm_result(
        person_detected=True, reasoning="Person reading book on sofa", now_ts=112.0
    )
    assert sm.is_present is True
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.cooling_remaining_sec == 60
    assert sm.last_llm_result["reason"] == "Person reading book on sofa"


@pytest.mark.requirement("GUARD-05", category="GUARD", req_type="FailClosedGuardrail")
def test_llm_verification_empty_vacates():
    """@requirement GUARD-05: Negative LLM verification vacates immediately."""
    sm = RoomPresenceStateMachine(
        name="Den",
        inactivity_timeout=5,
        verify_timeout=30,
        llm_enabled=True,
    )
    sm.apply_evidence(
        RoomEvidenceSnapshot(active_triggers=frozenset({"binary_sensor.pir"}), human_present=True),
        now_ts=100.0,
    )
    sm.apply_evidence(RoomEvidenceSnapshot(), now_ts=105.0)
    assert sm.advance_time(5.0, now_ts=110.0) == "REQUEST_LLM_VERIFY"
    assert sm.state == OccupancyState.OCCUPIED_VERIFYING

    sm.handle_llm_result(person_detected=False, reasoning="Empty room", now_ts=112.0)
    assert sm.state == OccupancyState.VACANT
    assert sm.is_present is False


@pytest.mark.requirement("GUARD-04", category="GUARD", req_type="FailClosedGuardrail")
def test_manual_override_isolation_and_recovery():
    """@requirement GUARD-04: Manual override ignores sensor/timer events and re-evaluates live evidence on release."""
    sm = RoomPresenceStateMachine(name="Guest Room", inactivity_timeout=10, llm_enabled=False)
    assert sm.is_present is False

    sm.set_override(True, now_ts=10.0)
    assert sm.is_present is True
    assert sm.state == OccupancyState.OVERRIDE

    # Empty evidence and time advance do not clear override
    sm.apply_evidence(RoomEvidenceSnapshot(), now_ts=15.0)
    sm.advance_time(100.0, now_ts=115.0)
    assert sm.state == OccupancyState.OVERRIDE
    assert sm.is_present is True

    # Releasing override with empty evidence -> VACANT
    sm.set_override(False, now_ts=120.0)
    assert sm.is_present is False
    assert sm.state == OccupancyState.VACANT

    # Releasing override with active evidence -> OCCUPIED_CONFIRMED
    sm.set_override(True, now_ts=130.0)
    sm.apply_evidence(
        RoomEvidenceSnapshot(active_triggers=frozenset({"binary_sensor.pir"}), human_present=True),
        now_ts=135.0,
    )
    sm.set_override(False, now_ts=140.0)
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED
    assert sm.is_present is True


@pytest.mark.requirement("STATE-06", category="STATE", req_type="PositiveFeature")
def test_adjacent_handoff_clears_cooling_room_and_blocks_on_camera():
    """@requirement STATE-06: Adjacent room vacates cooling room unless active camera blocks handoff."""
    sm = RoomPresenceStateMachine(name="Master Bathroom", inactivity_timeout=60, llm_enabled=False)
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.motion"}), human_present=True
        ),
        now_ts=100.0,
    )
    sm.apply_evidence(RoomEvidenceSnapshot(), now_ts=105.0)
    assert sm.state == OccupancyState.OCCUPIED_COOLING

    cleared = sm.handle_adjacent_room_occupied("Master Bedroom", now_ts=110.0)
    assert cleared is True
    assert sm.is_present is False
    assert sm.state == OccupancyState.VACANT
    assert sm.last_handoff_room == "Master Bedroom"

    # Active camera confirmation blocks adjacent handoff
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.cam_person"}),
            camera_confirmed=True,
            human_present=True,
        ),
        now_ts=200.0,
    )
    assert sm.handle_adjacent_room_occupied("Master Bedroom", now_ts=205.0) is False
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED
