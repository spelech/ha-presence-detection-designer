"""Tests for BAYES-01..BAYES-04: Score/hold-only Bayesian, explicit obs, single-pass tempering, and asymmetric negative evidence."""

from __future__ import annotations

import pytest

from custom_components.presence_detection_designer.const import (
    CONF_BAYESIAN_OBSERVATIONS,
    CONF_ROOM_NAME,
    CONF_SUSTAINING_CONDITIONS,
    CONF_TRIGGER_ENTITIES,
    OccupancyState,
)
from custom_components.presence_detection_designer.engine.bayesian_engine import (
    build_effective_observations,
    evaluate_bayesian,
    resolve_observation_weights,
)
from custom_components.presence_detection_designer.engine.evidence_snapshot import (
    RoomEvidenceSnapshot,
)
from custom_components.presence_detection_designer.engine.sensor_reliability import (
    apply_cooldown_weight,
    apply_signal_weight,
    temper_observation_dict_reliability,
)
from custom_components.presence_detection_designer.engine.state_machine import (
    RoomPresenceStateMachine,
)


@pytest.mark.requirement("BAYES-01", category="BAYESIAN", req_type="FailClosedGuardrail")
def test_bayesian_never_starts_occupancy_from_vacant() -> None:
    """@requirement BAYES-01: RoomEvidenceSnapshot with only bayesian_occupied stays vacant."""
    sm = RoomPresenceStateMachine(
        name="Office", inactivity_timeout=20, max_hold_timeout=120, bayesian_threshold=0.70
    )
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            bayesian_occupied=True,
            bayesian_probability=0.91,
            bayesian_probability_pct=91.0,
        ),
        now_ts=10.0,
    )
    assert sm.state == OccupancyState.VACANT
    assert sm.is_present is False


@pytest.mark.requirement("BAYES-01", category="BAYESIAN", req_type="FailClosedGuardrail")
def test_bayesian_holds_when_occupied_and_respects_threshold_and_timeout_boundaries() -> None:
    """@requirement BAYES-01: Once occupied, bayesian_occupied holds until below threshold or max_hold_timeout."""
    sm = RoomPresenceStateMachine(
        name="Office",
        inactivity_timeout=20,
        max_hold_timeout=120,
        bayesian_threshold=0.70,
        llm_enabled=False,
    )
    # Direct trigger enters occupied_confirmed
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.office_desk_person_occupancy"}),
            camera_confirmed=True,
            bayesian_occupied=True,
            bayesian_probability=0.95,
            bayesian_probability_pct=95.0,
        ),
        now_ts=20.0,
    )
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED
    assert sm.verified_by == "camera"

    # Trigger clears while Bayesian stays above threshold -> occupied_holding
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            bayesian_occupied=True,
            bayesian_probability=0.70,
            bayesian_probability_pct=70.0,
        ),
        now_ts=30.0,
    )
    assert sm.state == OccupancyState.OCCUPIED_HOLDING
    assert sm.verified_by == "bayesian"

    # Boundary t - 1 (119s) remains in OCCUPIED_HOLDING
    assert sm.advance_time(119.0, now_ts=149.0) is None
    assert sm.state == OccupancyState.OCCUPIED_HOLDING

    # Boundary t (120s) expires holding -> OCCUPIED_COOLING
    sm.advance_time(1.0, now_ts=150.0)
    assert sm.state == OccupancyState.OCCUPIED_COOLING

    # Boundary t - 1 (19s) remains cooling; t (20s) vacates
    assert sm.advance_time(19.0, now_ts=169.0) is None
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.advance_time(1.0, now_ts=170.0) == "VACATED"
    assert sm.state == OccupancyState.VACANT


@pytest.mark.requirement("BAYES-02", category="BAYESIAN", req_type="PositiveFeature")
def test_build_effective_observations_explicit_list_dedup_and_no_injection() -> None:
    """@requirement BAYES-02: Explicit bayesian_observations deduplicates and blocks silent injection."""
    cfg = {
        CONF_ROOM_NAME: "Guest Room",
        CONF_TRIGGER_ENTITIES: [
            "binary_sensor.guest_room_motion_occupancy",
            "light.guest_room_fan_light",
        ],
        CONF_SUSTAINING_CONDITIONS: [
            {"entity_id": "switch.guest_room_nightstands", "state": "on"},
            {"entity_id": "media_player.guest_tv", "state": "playing"},
        ],
        CONF_BAYESIAN_OBSERVATIONS: [
            {"entity_id": "binary_sensor.guest_room_motion_occupancy", "preset": "strong"},
            {"entity_id": "binary_sensor.guest_room_motion_occupancy", "preset": "strong"},
            {"preset": "moderate"},
        ],
    }
    obs = build_effective_observations(cfg)
    assert [o["entity_id"] for o in obs] == ["binary_sensor.guest_room_motion_occupancy"]


@pytest.mark.requirement("BAYES-02", category="BAYESIAN", req_type="PositiveFeature")
@pytest.mark.parametrize("obs_value", [None, []])
def test_build_effective_observations_empty_bootstrap_demotes_sustaining(obs_value) -> None:
    """@requirement BAYES-02: Empty/omitted bayesian_observations skips non-exclusive triggers and demotes sustaining."""
    bootstrap_cfg = {
        CONF_ROOM_NAME: "Guest Room",
        CONF_TRIGGER_ENTITIES: [
            "binary_sensor.guest_room_motion_occupancy",
            "light.guest_room_fan_light",
        ],
        CONF_SUSTAINING_CONDITIONS: [
            {"entity_id": "switch.guest_room_nightstands", "state": "on"},
            {"entity_id": "media_player.guest_tv", "state": "playing"},
        ],
    }
    if obs_value is not None:
        bootstrap_cfg[CONF_BAYESIAN_OBSERVATIONS] = obs_value

    boot = build_effective_observations(bootstrap_cfg)
    eids = {o["entity_id"]: o for o in boot}
    assert "light.guest_room_fan_light" not in eids
    assert "binary_sensor.guest_room_motion_occupancy" in eids
    assert eids["switch.guest_room_nightstands"]["preset"] == "supporting"
    assert eids["switch.guest_room_nightstands"].get("auto_signal_weight") is True
    assert eids["media_player.guest_tv"]["preset"] == "supporting"
    assert eids["media_player.guest_tv"].get("auto_signal_weight") is True


@pytest.mark.requirement("BAYES-03", category="BAYESIAN", req_type="PositiveFeature")
def test_single_pass_cooldown_tempering_exact_and_no_runtime_double_temper() -> None:
    """@requirement BAYES-03: Cooldown tempering applies exact weights once and is never double-tempered at runtime."""
    eco_motion = {
        "entity_id": "binary_sensor.office_ecobee_motion",
        "preset": "moderate",
        "prob_given_true": 0.78,
        "prob_given_false": 0.08,
    }
    expected_pt, expected_pf = apply_cooldown_weight(0.78, 0.08, 300.0, battery_powered=False)

    assert temper_observation_dict_reliability(eco_motion) is True
    assert eco_motion["cooldown_sec"] == 300.0
    assert eco_motion["cooldown_weighted"] == 300.0
    assert eco_motion["prob_given_true"] == pytest.approx(expected_pt)
    assert eco_motion["prob_given_false"] == pytest.approx(expected_pf)

    # Runtime resolve must NOT temper a second time
    _, pt_rt, pf_rt = resolve_observation_weights(eco_motion)
    assert (pt_rt, pf_rt) == pytest.approx((expected_pt, expected_pf))
    # Second temper call is idempotent
    assert temper_observation_dict_reliability(eco_motion) is False


@pytest.mark.requirement("BAYES-03", category="BAYESIAN", req_type="PositiveFeature")
def test_single_pass_signal_tempering_for_non_human_exclusive() -> None:
    """@requirement BAYES-03: Non-human-exclusive signal tempering applies once with signal_weighted marker."""
    plug = {
        "entity_id": "switch.office_lamp",
        "preset": "strong",
        "prob_given_true": 0.85,
        "prob_given_false": 0.10,
    }
    expected_pt, expected_pf = apply_signal_weight(0.85, 0.10, 0.35)
    assert temper_observation_dict_reliability(plug) is True
    assert plug["signal_weighted"] == "actuator"
    assert plug["preset"] == "supporting"
    assert plug["prob_given_true"] == pytest.approx(expected_pt)
    assert plug["prob_given_false"] == pytest.approx(expected_pf)
    assert temper_observation_dict_reliability(plug) is False


@pytest.mark.requirement("BAYES-03", category="BAYESIAN", req_type="PositiveFeature")
def test_supporting_floor_repair_and_boundary() -> None:
    """@requirement BAYES-03: Legacy < 0.50 supporting floor repairs to 0.55 base before tempering; == 0.50 is not repaired."""
    eco_occ = {
        "entity_id": "binary_sensor.office_ecobee_occupancy",
        "preset": "supporting",
        "prob_given_true": 0.45,
        "prob_given_false": 0.20,
    }
    expected_pt, expected_pf = apply_cooldown_weight(0.55, 0.20, 1800.0, battery_powered=False)
    assert temper_observation_dict_reliability(eco_occ) is True
    assert eco_occ["prob_given_true"] == pytest.approx(expected_pt)
    assert eco_occ["prob_given_false"] == pytest.approx(expected_pf)
    assert eco_occ["cooldown_weighted"] == 1800.0

    # Boundary: prob_given_true == 0.50 is NOT repaired (< 0.50 check)
    at_boundary = {
        "entity_id": "binary_sensor.generic_sensor",
        "preset": "supporting",
        "prob_given_true": 0.50,
        "prob_given_false": 0.20,
    }
    _, pt_b, pf_b = resolve_observation_weights(at_boundary)
    assert pt_b == pytest.approx(0.50)
    assert pf_b == pytest.approx(0.20)


@pytest.mark.requirement("BAYES-04", category="BAYESIAN", req_type="FailClosedGuardrail")
def test_asymmetric_negative_evidence_camera_pir_off_neutral() -> None:
    """@requirement BAYES-04: Camera/PIR off remains strictly neutral (LR=1.0) while penalize_when_off applies negative LR."""
    from types import SimpleNamespace

    obs = [
        {"entity_id": "binary_sensor.office_camera_person_occupancy", "preset": "strong"},
        {"entity_id": "binary_sensor.office_pir", "preset": "moderate"},
        {
            "entity_id": "sensor.resident_a_ble_area",
            "preset": "strong",
            "operator": "equals",
            "state": "Office",
            "penalize_when_off": True,
        },
    ]
    states_neutral = {
        "binary_sensor.office_camera_person_occupancy": SimpleNamespace(state="off", attributes={}),
        "binary_sensor.office_pir": SimpleNamespace(state="off", attributes={}),
        "sensor.resident_a_ble_area": SimpleNamespace(state="unavailable", attributes={}),
    }
    res_neutral = evaluate_bayesian(
        observations=obs,
        state_getter=lambda eid: states_neutral.get(eid),
        prior=0.20,
        threshold=0.70,
    )
    assert all(item["likelihood_ratio"] == 1.0 for item in res_neutral.inactive_observations)
    assert res_neutral.probability == 0.0

    # When BLE is in another known room with penalize_when_off=True, BLE applies negative LR < 1.0
    # while camera/PIR off remain neutral (LR == 1.0)
    states_ble_away = dict(states_neutral)
    states_ble_away["sensor.resident_a_ble_area"] = SimpleNamespace(state="Kitchen", attributes={})
    res_penalized = evaluate_bayesian(
        observations=obs,
        state_getter=lambda eid: states_ble_away.get(eid),
        prior=0.20,
        threshold=0.70,
    )
    by_eid = {item["entity_id"]: item for item in res_penalized.inactive_observations}
    assert by_eid["binary_sensor.office_camera_person_occupancy"]["likelihood_ratio"] == 1.0
    assert by_eid["binary_sensor.office_pir"]["likelihood_ratio"] == 1.0
    assert by_eid["sensor.resident_a_ble_area"]["likelihood_ratio"] < 1.0
    assert by_eid["sensor.resident_a_ble_area"]["probability_delta_pct"] < 0.0
