"""Tests for STATE-08 (hold-resumption lockout) and CAUSAL-03 (camera rejection cooldown guard)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.presence_detection_designer.const import OccupancyState
from custom_components.presence_detection_designer.engine.camera_guard import (
    DEFAULT_CAM_REJECT_COOLDOWN_SEC,
    is_camera_verification_rejected,
)
from custom_components.presence_detection_designer.engine.evidence_snapshot import (
    RoomEvidenceSnapshot,
)
from custom_components.presence_detection_designer.engine.state_machine import (
    RoomPresenceStateMachine,
)


@pytest.mark.requirement("STATE-08", category="STATE", req_type="FailClosedGuardrail")
def test_llm_room_empty_always_vacates_even_when_tv_hold_active() -> None:
    """@requirement STATE-08: OCCUPIED_VERIFYING ignores hold_snap and LLM_EMPTY vacates."""
    sm = RoomPresenceStateMachine(
        name="Family Room",
        inactivity_timeout=60,
        extend_timeout=30,
        max_hold_timeout=600,
        verify_timeout=30,
        llm_enabled=True,
    )
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.fr_floor_person"}),
            human_present=True,
            camera_confirmed=True,
        ),
        now_ts=100.0,
    )
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED

    sm.apply_evidence(RoomEvidenceSnapshot(), now_ts=110.0)
    assert sm.state == OccupancyState.OCCUPIED_COOLING

    # Boundary t - 1 (59s): still cooling
    assert sm.advance_time(59.0, now_ts=169.0) is None
    assert sm.state == OccupancyState.OCCUPIED_COOLING

    # Boundary t (60s): enters OCCUPIED_VERIFYING
    assert sm.advance_time(1.0, now_ts=170.0) == "REQUEST_LLM_VERIFY"
    assert sm.state == OccupancyState.OCCUPIED_VERIFYING

    # Even if TV condition / BLE hold is present, apply_evidence in VERIFYING must NOT override verification
    hold_snap = RoomEvidenceSnapshot(
        active_conditions=("media_player.family_room_tv equals playing",),
        bayesian_occupied=True,
        bayesian_probability=0.814,
        bayesian_probability_pct=81.4,
    )
    sm.apply_evidence(hold_snap, now_ts=171.0)
    assert sm.state == OccupancyState.OCCUPIED_VERIFYING

    sm.handle_llm_result(False, "Empty room; occupant left TV playing", now_ts=172.0)
    assert sm.state == OccupancyState.VACANT
    assert sm.is_present is False


@pytest.mark.requirement("STATE-08", category="STATE", req_type="FailClosedGuardrail")
def test_hold_expired_locks_out_cooling_hold_resumption() -> None:
    """@requirement STATE-08: After HOLD_EXPIRED, hold_snap cannot resume holding during cooling."""
    sm = RoomPresenceStateMachine(
        name="Family Room",
        inactivity_timeout=60,
        extend_timeout=30,
        max_hold_timeout=600,
        verify_timeout=30,
        llm_enabled=True,
    )
    hold_snap = RoomEvidenceSnapshot(
        active_conditions=("media_player.family_room_tv equals playing",),
        bayesian_occupied=True,
        bayesian_probability=0.814,
        bayesian_probability_pct=81.4,
    )
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.fr_floor_person"}),
            human_present=True,
            camera_confirmed=True,
        ),
        now_ts=200.0,
    )
    sm.apply_evidence(hold_snap, now_ts=210.0)
    assert sm.state == OccupancyState.OCCUPIED_HOLDING

    # Boundary t - 1 (599s): still holding
    assert sm.advance_time(599.0, now_ts=809.0) is None
    assert sm.state == OccupancyState.OCCUPIED_HOLDING

    # Boundary t (600s): HOLD_EXPIRED -> OCCUPIED_COOLING
    assert sm.advance_time(1.0, now_ts=810.0) == "HOLD_EXPIRED"
    assert sm.state == OccupancyState.OCCUPIED_COOLING

    # Subsequent hold_snap during cooling must NOT resume OCCUPIED_HOLDING
    sm.apply_evidence(hold_snap, now_ts=820.0)
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.advance_time(50.0, now_ts=870.0) == "REQUEST_LLM_VERIFY"
    sm.handle_llm_result(False, "Still empty after hold timeout", now_ts=872.0)
    assert sm.state == OccupancyState.VACANT


@pytest.mark.requirement("CAUSAL-03", category="CAUSAL", req_type="FailClosedGuardrail")
def test_camera_verification_rejected_cooldown_boundaries() -> None:
    """@requirement CAUSAL-03: is_camera_verification_rejected enforces strict now < rejected_until."""
    assert DEFAULT_CAM_REJECT_COOLDOWN_SEC == 180.0

    # No rejection set (0.0 or None) -> False
    assert (
        is_camera_verification_rejected(
            SimpleNamespace(_cam_verify_rejected_until=0.0), now_ts=100.0
        )
        is False
    )
    assert (
        is_camera_verification_rejected(
            SimpleNamespace(_cam_verify_rejected_until=None), now_ts=100.0
        )
        is False
    )
    assert is_camera_verification_rejected(SimpleNamespace(), now_ts=100.0) is False

    coord = SimpleNamespace(_cam_verify_rejected_until=280.0)
    assert is_camera_verification_rejected(coord, now_ts=279.99) is True
    # Exact boundary: now == rejected_until is expired (False)
    assert is_camera_verification_rejected(coord, now_ts=280.0) is False
    assert is_camera_verification_rejected(coord, now_ts=280.01) is False
