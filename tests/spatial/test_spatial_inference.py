"""Tests for negative-space spatial inference and whole-house timeline reconstruction."""

from __future__ import annotations

import pytest

from custom_components.presence_detection_designer.diagnostics.spatial_inference import (
    evaluate_spatial_frame,
    reconstruct_house_timeline,
)
from custom_components.presence_detection_designer.spatial.spatial_topology import (
    compile_floorplan_topology,
)
from tests.golden.floorplan_snapshot import load_golden_floorplan


@pytest.mark.requirement("SPATIAL-02", category="SPATIAL", req_type="PositiveFeature")
def test_positive_subzone_localization() -> None:
    """Active Frigate sub-zone localizes directly to the sub-zone 2D box."""
    fp = load_golden_floorplan()
    compiled = compile_floorplan_topology(fp)

    states = {
        "binary_sensor.office_desk_person_occupancy": "on",
        "binary_sensor.office_person_occupancy": "on",
    }
    frame = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: states.get(eid, "off"),
        now_ts=1000.0,
        negative_space_enabled=True,
    )

    office_est = frame["room_estimates"]["Office"]
    assert office_est["occupied"] is True
    assert "Office Desk" in (office_est["inferred_subregion"] or "")
    # Office Desk sub-zone is at x=725..835, y=360..455 -> center ~(780, 407.5)
    assert 610 <= office_est["inferred_x"] <= 950
    assert 290 <= office_est["inferred_y"] <= 530


def test_negative_space_uncovered_subregion_in_kitchen() -> None:
    """When Kitchen has BLE/entry evidence but camera.kitchen (Island cone) is off, localize to uncovered counter."""
    fp = load_golden_floorplan()
    compiled = compile_floorplan_topology(fp)

    # Step 1: Person enters Kitchen via Kitchen Entryway
    states_t1 = {
        "binary_sensor.kitchen_entryway_person_occupancy": "on",
        "sensor.resident_a_tablet_ble_area": "Kitchen",
        "binary_sensor.kitchen_person_occupancy": "on",
        "binary_sensor.kitchen_island_person_occupancy": "off",
    }
    frame_t1 = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: states_t1.get(eid, "off"),
        now_ts=1000.0,
        negative_space_enabled=True,
        ble_decider_enabled=True,
    )

    # Step 2: Person moves to the north prep counter (outside camera.kitchen Island cone);
    # camera.kitchen and camera.family_room and camera.living_room are all OFF, BLE still in Kitchen.
    states_t2 = {
        "binary_sensor.kitchen_entryway_person_occupancy": "off",
        "binary_sensor.kitchen_person_occupancy": "off",
        "binary_sensor.kitchen_island_person_occupancy": "off",
        "binary_sensor.family_room_person_occupancy": "off",
        "binary_sensor.living_room_person_occupancy": "off",
        "sensor.resident_a_tablet_ble_area": "Kitchen",
    }
    frame_on = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: states_t2.get(eid, "off"),
        prev_frame=frame_t1,
        now_ts=1030.0,
        negative_space_enabled=True,
        ble_decider_enabled=True,
    )
    frame_off = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: states_t2.get(eid, "off"),
        prev_frame=frame_t1,
        now_ts=1030.0,
        negative_space_enabled=False,
        ble_decider_enabled=True,
    )

    k_on = frame_on["room_estimates"]["Kitchen"]
    k_off = frame_off["room_estimates"]["Kitchen"]

    assert k_on["probability_boost"] > 0.0
    assert k_off["probability_boost"] == 0.0
    assert "camera.family_room" in k_on["negative_exclusions"]
    assert k_on["inferred_subregion"] is not None
    assert "Uncovered" in k_on["inferred_subregion"] or "Prep" in k_on["inferred_subregion"]


def test_negative_space_blind_pocket_master_bathroom() -> None:
    """Crossing master_bathroom_person_occupancy then clearing Master Bedroom camera holds Master Bathroom."""
    fp = load_golden_floorplan()
    compiled = compile_floorplan_topology(fp)

    # T1: Person seen at Master Bathroom doorway zone on camera.master_bedroom
    states_t1 = {
        "binary_sensor.master_bathroom_person_occupancy": "on",
        "binary_sensor.master_bedroom_person_occupancy": "on",
    }
    frame_t1 = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: states_t1.get(eid, "off"),
        now_ts=2000.0,
        negative_space_enabled=True,
    )

    # T2: Doorway sensor and Master Bedroom camera both go OFF; Upstairs Hallway is also OFF.
    # The person must be inside the Master Bathroom blind pocket!
    states_t2 = {
        "binary_sensor.master_bathroom_person_occupancy": "off",
        "binary_sensor.master_bedroom_person_occupancy": "off",
        "binary_sensor.master_bed_person_occupancy": "off",
        "binary_sensor.upstairs_hallway_motion": "off",
    }
    frame_on = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: states_t2.get(eid, "off"),
        prev_frame=frame_t1,
        now_ts=2045.0,
        negative_space_enabled=True,
    )
    frame_off = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: states_t2.get(eid, "off"),
        prev_frame=frame_t1,
        now_ts=2045.0,
        negative_space_enabled=False,
    )

    mbath_on = frame_on["room_estimates"]["Master Bathroom"]
    mbath_off = frame_off["room_estimates"]["Master Bathroom"]

    assert mbath_on["should_hold_occupied"] is True
    assert mbath_on["probability_boost"] >= 0.25
    assert "camera.master_bedroom" in mbath_on["negative_exclusions"]
    assert mbath_off["should_hold_occupied"] is False
    assert mbath_off["probability_boost"] == 0.0


@pytest.mark.requirement("DIAG-01", category="DIAG", req_type="PositiveFeature")
def test_reconstruct_house_timeline_ab_comparison() -> None:
    """Whole-house timeline reconstructs movement across rooms and blind pockets."""
    fp = load_golden_floorplan()
    entity_timelines = {
        "binary_sensor.office_desk_person_occupancy": [
            (1000.0, "on"),
            (1060.0, "off"),
        ],
        "binary_sensor.office_person_occupancy": [
            (1000.0, "on"),
            (1060.0, "off"),
        ],
        "binary_sensor.upstairs_hallway_motion": [
            (1062.0, "on"),
            (1075.0, "off"),
        ],
        "binary_sensor.master_bedroom_person_occupancy": [
            (1075.0, "on"),
            (1110.0, "off"),
        ],
        "binary_sensor.master_bathroom_person_occupancy": [
            (1100.0, "on"),
            (1110.0, "off"),
        ],
    }

    res_on = reconstruct_house_timeline(
        floorplan=fp,
        room_configs={},
        entity_timelines=entity_timelines,
        start_ts=1000.0,
        end_ts=1200.0,
        negative_space_enabled=True,
    )
    res_off = reconstruct_house_timeline(
        floorplan=fp,
        room_configs={},
        entity_timelines=entity_timelines,
        start_ts=1000.0,
        end_ts=1200.0,
        negative_space_enabled=False,
    )

    assert res_on["negative_space_enabled"] is True
    assert res_off["negative_space_enabled"] is False
    assert len(res_on["frames"]) >= 4
    assert len(res_on["transitions"]) >= 3

    # At t=1110+, with negative_space_enabled=True, Master Bathroom remains occupied via negative space
    final_frame_on = res_on["frames"][-1]
    final_frame_off = res_off["frames"][-1]
    assert "Master Bathroom" in final_frame_on["active_rooms"]
    assert "Master Bathroom" not in final_frame_off["active_rooms"]
    assert res_on["comparison_summary"]["blind_pocket_holds_count"] >= 1


def test_moving_shades_and_sunlight_exclusion_vs_corroborated_pir():
    """Verify moving shades / open window sun transients are excluded unless corroborated by thermal PIR or BLE."""
    fp = load_golden_floorplan()
    compiled = compile_floorplan_topology(fp, {})

    # 1. Afternoon sun + moving bedside_shade triggers master_bed & master_bedroom_walkway while PIR is off
    uncorroborated_states = {
        "cover.bedside_shade": "moving",
        "binary_sensor.master_bed_person_occupancy": "on",
        "binary_sensor.master_bedroom_walkway_person_occupancy": "on",
        "binary_sensor.master_bedroom_person_occupancy": "on",
        "binary_sensor.master_bedroom_motion": "off",
        "binary_sensor.master_open_area_person_occupancy": "off",
    }
    frame_excluded = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: uncorroborated_states.get(eid, "off"),
        prev_frame=None,
        now_ts=2000.0,
        negative_space_enabled=True,
    )
    mb_est = frame_excluded["room_estimates"]["Master Bedroom"]
    assert mb_est["occupied"] is False
    assert "binary_sensor.master_bed_person_occupancy" in mb_est["shade_sunlight_excluded_entities"]
    assert "Excluded moving-shade / sunlight transient" in mb_est["explanation"]

    # When negative_space_enabled=False, baseline accepts the raw sub-zone trigger
    frame_baseline = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: uncorroborated_states.get(eid, "off"),
        prev_frame=None,
        now_ts=2000.0,
        negative_space_enabled=False,
    )
    assert frame_baseline["room_estimates"]["Master Bedroom"]["occupied"] is True

    # 2. When physical thermal PIR (binary_sensor.master_bedroom_motion_occupancy) is ON, Master Bed IS corroborated
    corroborated_states = dict(uncorroborated_states)
    corroborated_states["binary_sensor.master_bedroom_motion_occupancy"] = "on"
    frame_corroborated = evaluate_spatial_frame(
        floorplan=fp,
        compiled_topology=compiled,
        state_getter=lambda eid: corroborated_states.get(eid, "off"),
        prev_frame=None,
        now_ts=2010.0,
        negative_space_enabled=True,
    )
    mb_corr_est = frame_corroborated["room_estimates"]["Master Bedroom"]
    assert mb_corr_est["occupied"] is True
    assert mb_corr_est["shade_sunlight_excluded_entities"] == []


def test_replay_comparison_eliminates_moving_shade_false_positives():
    """Verify single-room What-If Replay eliminates moving-shade false positives when negative_space_enabled is toggled on."""
    from custom_components.presence_detection_designer.diagnostics.replay_engine import (
        simulate_replay_comparison,
    )

    base_cfg = {
        "room_name": "Master Bedroom",
        "mode": "open",
        "bayesian_enabled": True,
        "bayesian_prior": 0.15,
        "bayesian_threshold": 0.75,
        "inactivity_timeout": 60,
        "negative_space_enabled": False,
        "trigger_entities": ["binary_sensor.master_bed_person_occupancy"],
        "bayesian_observations": [
            {
                "entity_id": "binary_sensor.master_bed_person_occupancy",
                "preset": "decisive",
            },
            {
                "entity_id": "binary_sensor.master_bedroom_motion",
                "preset": "moderate",
            },
        ],
    }
    cand_cfg = dict(base_cfg, negative_space_enabled=True)

    timelines = {
        "cover.bedside_shade": [
            {"ts": 1000.0, "state": "moving", "attributes": {"is_moving": True}},
            {"ts": 1300.0, "state": "open", "attributes": {"is_moving": False}},
        ],
        "binary_sensor.master_bed_person_occupancy": [
            {"ts": 1000.0, "state": "off", "attributes": {}},
            {"ts": 1020.0, "state": "on", "attributes": {}},
            {"ts": 1080.0, "state": "off", "attributes": {}},
        ],
        "binary_sensor.master_bedroom_motion": [
            {"ts": 1000.0, "state": "off", "attributes": {}},
        ],
    }

    comp = simulate_replay_comparison(
        base_cfg, cand_cfg, timelines, 1000.0, 1300.0, floorplan=load_golden_floorplan()
    )
    assert comp["baseline"]["summary"]["occupied_minutes"] > 0.0
    assert comp["candidate"]["summary"]["occupied_minutes"] == 0.0
    assert comp["deltas"]["false_positive_eliminated_minutes"] > 0.0


def test_ble_decider_disabled_excludes_floor_bleed_while_logging_telemetry() -> None:
    """Verify phone BLE bouncing to Basement does NOT trigger occupancy or pin Resident A when ble_decider_enabled=False."""
    states_bleed = {
        "sensor.resident_a_phone_ble_area": "Basement",
        "binary_sensor.basement_camera_person_occupancy": "off",
        "binary_sensor.basement_stairs_ring_motion": "off",
        "binary_sensor.basement_ecobee_motion": "off",
    }

    # 1. Default mode: ble_decider_enabled=False
    frame_passive = evaluate_spatial_frame(
        floorplan=load_golden_floorplan(),
        state_getter=lambda eid: states_bleed.get(eid, "off"),
        now_ts=3000.0,
        ble_decider_enabled=False,
    )
    b_passive = frame_passive["room_estimates"]["Basement Play Area"]

    # Basement is NOT occupied and has no negative space probability boost
    assert b_passive["occupied"] is False
    assert b_passive["probability_boost"] == 0.0
    assert "Basement Play Area" not in frame_passive["resident_a_pinned_rooms"]
    assert "sensor.resident_a_phone_ble_area" not in frame_passive["active_positive_sensors"]

    # BUT BLE telemetry is continuously gathered, logged, and surfaced in estimate
    assert frame_passive["telemetry_ble_by_room"].get("Basement Play Area") == [
        "sensor.resident_a_phone_ble_area"
    ]
    assert frame_passive["raw_ble_positions"].get("sensor.resident_a_phone_ble_area") == "Basement"
    assert frame_passive["prev_ble_states"].get("sensor.resident_a_phone_ble_area") == "Basement"
    assert "sensor.resident_a_phone_ble_area" in b_passive["ble_telemetry"]

    # 2. When ble_decider_enabled=True: BLE acts as decider, pinning Resident A to Basement
    frame_decider = evaluate_spatial_frame(
        floorplan=load_golden_floorplan(),
        state_getter=lambda eid: states_bleed.get(eid, "off"),
        now_ts=3010.0,
        ble_decider_enabled=True,
    )
    b_decider = frame_decider["room_estimates"]["Basement Play Area"]

    assert b_decider["occupied"] is True
    assert b_decider["probability_boost"] > 0.0
    assert "Basement Play Area" in frame_decider["resident_a_pinned_rooms"]
    assert "sensor.resident_a_phone_ble_area" in frame_decider["active_positive_sensors"]


def test_timeline_conservation_prunes_stale_inferred_keeps_confirmed_and_ble_hint() -> None:
    """Conservation prunes stale inferred holds when another room is confirmed, keeps all confirmed rooms, and hints BLE identity."""
    fp = load_golden_floorplan()
    entity_timelines = {
        "binary_sensor.master_bathroom_person_occupancy": [
            (1000.0, "on"),
            (1010.0, "off"),  # Master Bathroom becomes negative_space blind-pocket hold
        ],
        "binary_sensor.office_person_occupancy": [
            (1030.0, "on"),
            (1080.0, "on"),
        ],
        "sensor.resident_a_phone_ble_area": [
            (1030.0, "Office"),
        ],
    }

    res = reconstruct_house_timeline(
        floorplan=fp,
        room_configs={},
        entity_timelines=entity_timelines,
        start_ts=1000.0,
        end_ts=1090.0,
        negative_space_enabled=True,
        house_occupant_count=1,
        conservation_enabled=True,
        guest_mode_enabled=False,
        ble_decider_enabled=False,
    )

    assert res["house_occupant_count"] == 1
    # Frame at t=1010: 0 confirmed -> Master Bathroom inferred hold is kept (1 occupant)
    frame_hold = next(f for f in res["frames"] if f["ts"] >= 1010.0)
    assert frame_hold["active_rooms"] == ["Master Bathroom"]
    assert frame_hold["occupant_estimates"][0]["method"] == "negative_space"

    # Frame at t=1030+: Office is confirmed -> stale Master Bathroom hold is pruned
    frame_office = next(f for f in res["frames"] if f["ts"] >= 1030.0)
    assert frame_office["active_rooms"] == ["Office"]
    assert "Master Bathroom" in frame_office["pruned_inferred_rooms"]
    assert len(frame_office["occupant_estimates"]) == 1
    occ = frame_office["occupant_estimates"][0]
    assert occ["occupant_label"] == "Resident A"
    assert occ["method"] == "positive"
    assert occ["from_room"] == "Master Bathroom"

    # Subsequent frame still in Office keeps persistent from_room leg
    final_occ = res["frames"][-1]["occupant_estimates"][0]
    assert final_occ["room"] == "Office"
    assert final_occ["from_room"] == "Master Bathroom"

    # Confirmed detections are NEVER hidden even if 2 rooms are confirmed while count=1
    dual_confirmed_timelines = {
        "binary_sensor.office_person_occupancy": [(2000.0, "on")],
        "binary_sensor.dining_room_person_occupancy": [(2000.0, "on")],
    }
    res_dual = reconstruct_house_timeline(
        floorplan=fp,
        room_configs={},
        entity_timelines=dual_confirmed_timelines,
        start_ts=2000.0,
        end_ts=2010.0,
        negative_space_enabled=True,
        house_occupant_count=1,
        conservation_enabled=True,
    )
    assert sorted(res_dual["frames"][0]["active_rooms"]) == ["Dining Room", "Office"]
    assert len(res_dual["frames"][0]["occupant_estimates"]) == 2


def test_reconstruct_house_timeline_from_component_logs() -> None:
    """Component-log playback preserves coordinator states, probabilities, BLE labels, and movement legs."""
    fp = load_golden_floorplan()
    room_configs = {
        "e_kit": {"room_name": "Kitchen"},
        "e_off": {"room_name": "Office"},
    }
    coord_logs = {
        "e_kit": [
            {
                "ts": 1000.0,
                "is_present": True,
                "occupancy_state": "occupied_confirmed",
                "probability_pct": 96.0,
                "camera_confirmed": True,
                "entity_states": {
                    "binary_sensor.kitchen_island_person_occupancy": "on",
                    "sensor.resident_a_phone_ble_area": "Kitchen",
                },
            },
            {
                "ts": 1030.0,
                "is_present": False,
                "occupancy_state": "vacant",
                "probability_pct": 0.0,
                "entity_states": {},
            },
        ],
        "e_off": [
            {
                "ts": 1030.0,
                "is_present": True,
                "occupancy_state": "occupied_cooling",
                "probability_pct": 64.0,
                "entity_states": {"sensor.resident_a_phone_ble_area": "Office"},
            },
        ],
    }

    res_on = reconstruct_house_timeline(
        floorplan=fp,
        room_configs=room_configs,
        entity_timelines={},
        start_ts=1000.0,
        end_ts=1040.0,
        negative_space_enabled=True,
        coordinator_timelines=coord_logs,
    )
    assert res_on["source"] == "component_logs"
    assert len(res_on["frames"]) >= 2
    final_occ = res_on["frames"][-1]["occupant_estimates"][0]
    assert final_occ["room"] == "Office"
    assert final_occ["method"] == "negative_space"
    assert final_occ["occupancy_state"] == "occupied_cooling"
    assert final_occ["probability_pct"] == 64.0
    assert final_occ["occupant_label"] == "Resident A"
    assert final_occ["from_room"] == "Kitchen"

    # When negative_space_enabled=False, cooling/holding inferred states are filtered while confirmed remain
    res_off = reconstruct_house_timeline(
        floorplan=fp,
        room_configs=room_configs,
        entity_timelines={},
        start_ts=1000.0,
        end_ts=1040.0,
        negative_space_enabled=False,
        coordinator_timelines=coord_logs,
    )
    assert res_off["frames"][0]["active_rooms"] == ["Kitchen"]
    assert res_off["frames"][-1]["active_rooms"] == []
