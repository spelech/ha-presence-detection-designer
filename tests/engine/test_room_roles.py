"""Unit and regression tests for declarative RoomRoleProfiles, entity capabilities, and graph-derived open-plan groups."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from custom_components.presence_detection_designer.engine.hmm_engine import (
    HouseHMMEngine,
    HouseTopologyModel,
)
from custom_components.presence_detection_designer.engine.room_roles import (
    ROOM_ROLE_PROFILES,
    CameraCoverageScope,
    PIREntryPolicy,
    RoomRole,
    parse_room_role,
    resolve_room_role_profile,
    serialize_room_role_profiles,
)


def _step_seconds(
    engine: HouseHMMEngine,
    states: dict[str, str],
    start_ts: float,
    count: int,
    *,
    ekf_tracks: dict[str, Any] | None = None,
    sleep_mode_enabled: bool = False,
) -> tuple[float, dict[str, Any]]:
    ts = start_ts
    snaps: dict[str, Any] = {}
    for _ in range(count):
        ts += 1.0
        snaps = engine.step(
            now_ts=ts,
            state_getter=lambda eid: states.get(eid, "off"),
            ekf_tracks=ekf_tracks,
            sleep_mode_enabled=sleep_mode_enabled,
        )
    return ts, snaps


def test_room_role_profile_parsing_overrides_and_serialization() -> None:
    assert parse_room_role("sleep") == RoomRole.SLEEP
    assert parse_room_role("BATH") == RoomRole.BATH
    assert parse_room_role("unknown_role") == RoomRole.STANDARD
    assert parse_room_role(None) == RoomRole.STANDARD

    # Overrides mutate only valid numeric/bool profile fields
    custom = resolve_room_role_profile(
        "transit",
        {"exterior_entry_door_boost": True, "hazard_mult": 1.5, "nonexistent": 999},
    )
    assert custom.role == RoomRole.TRANSIT
    assert custom.exterior_entry_door_boost is True
    assert custom.hazard_mult == 1.5
    assert ROOM_ROLE_PROFILES[RoomRole.TRANSIT].exterior_entry_door_boost is False

    serialized = serialize_room_role_profiles()
    assert set(serialized.keys()) == {
        "standard",
        "sleep",
        "bath",
        "transit",
        "exterior_entry",
    }
    assert serialized["sleep"]["pir_self_entry_when_quiet"] is True
    assert serialized["bath"]["dead_end_hold_sec"] == 2700.0


def test_graph_derived_open_plan_groups_and_open_plan_pet_suppression() -> None:
    """Open-plan groups are derived purely from open_passage edges; pet detectors suppress across the group."""
    floorplan = {
        "rooms": [
            {
                "name": "Room Alpha",
                "floor": "main",
                "x": 0,
                "y": 0,
                "width": 300,
                "height": 300,
                "entryways": [{"type": "open_passage", "target_room": "Room Beta"}],
            },
            {
                "name": "Room Beta",
                "floor": "main",
                "x": 300,
                "y": 0,
                "width": 300,
                "height": 300,
                "entryways": [{"type": "open_passage", "target_room": "Room Alpha"}],
            },
            {
                "name": "Room Gamma",
                "floor": "main",
                "x": 600,
                "y": 0,
                "width": 300,
                "height": 300,
                "entryways": [{"type": "door", "target_room": "Room Beta"}],
            },
        ],
        "cameras": [
            {
                "id": "camera.alpha",
                "host_room": "Room Alpha",
                "floor": "main",
                "x": 50,
                "y": 150,
                "heading_deg": 0,
                "fov_deg": 90,
                "range_px": 500,
                "spills_into": ["Room Beta"],
                "sub_zones": [
                    {
                        "entity_id": "binary_sensor.alpha_main_person_occupancy",
                        "room": "Room Alpha",
                    },
                    {
                        "entity_id": "binary_sensor.beta_spill_person_occupancy",
                        "room": "Room Beta",
                    },
                ],
            }
        ],
        "sensors": [
            {
                "entity_id": "binary_sensor.beta_counter_motion_occupancy",
                "host_room": "Room Beta",
                "floor": "main",
                "sensor_type": "pir_motion",
            }
        ],
    }
    room_configs = {
        "Room Alpha": {
            "room_role": "standard",
            "pet_entities": ["binary_sensor.alpha_pet_occupancy"],
        },
        "Room Beta": {
            "room_role": "standard",
        },
        "Room Gamma": {
            "room_role": "standard",
        },
    }
    topo = HouseTopologyModel(floorplan, room_configs)

    assert "Room Alpha" in topo.open_plan_rooms
    assert "Room Beta" in topo.open_plan_rooms
    assert "Room Gamma" not in topo.open_plan_rooms
    assert topo.open_plan_groups["Room Beta"] == frozenset({"Room Alpha", "Room Beta"})
    assert topo.room_camera_scope["Room Alpha"] == CameraCoverageScope.FULL_ROOM
    assert topo.room_camera_scope["Room Beta"] == CameraCoverageScope.ADJACENT_SPILLOVER

    # Pet active in Room Alpha suppresses Room Beta's cold PIR trigger across the open-plan group
    engine = HouseHMMEngine(topology=topo)
    states = {
        "binary_sensor.alpha_pet_occupancy": "on",
        "binary_sensor.beta_counter_motion_occupancy": "on",
        "binary_sensor.alpha_main_person_occupancy": "off",
        "binary_sensor.beta_spill_person_occupancy": "off",
    }
    _, snaps = _step_seconds(engine, states, 1000.0, 5)
    assert snaps["Room Beta"].is_occupied is False
    assert snaps["Room Beta"].is_open_plan is True
    assert snaps["Room Beta"].camera_scope == "adjacent_spillover"


def test_adjacent_spillover_room_cold_pir_triggers_immediately_and_holds_outside_camera_cone() -> (
    None
):
    """Room with only an adjacent spillover camera triggers on tick 1 of PIR and holds while PIR is latched."""
    floorplan = {
        "rooms": [
            {
                "name": "Lounge",
                "floor": "main",
                "x": 0,
                "y": 0,
                "width": 300,
                "height": 300,
                "entryways": [{"type": "open_passage", "target_room": "Prep Area"}],
            },
            {
                "name": "Prep Area",
                "floor": "main",
                "x": 300,
                "y": 0,
                "width": 300,
                "height": 300,
                "entryways": [{"type": "open_passage", "target_room": "Lounge"}],
            },
        ],
        "cameras": [
            {
                "id": "camera.lounge",
                "host_room": "Lounge",
                "floor": "main",
                "x": 40,
                "y": 150,
                "heading_deg": 0,
                "fov_deg": 80,
                "range_px": 450,
                "spills_into": ["Prep Area"],
                "sub_zones": [
                    {"entity_id": "binary_sensor.lounge_person_occupancy", "room": "Lounge"},
                    {
                        "entity_id": "binary_sensor.prep_island_person_occupancy",
                        "room": "Prep Area",
                    },
                ],
            }
        ],
        "sensors": [
            {
                "entity_id": "binary_sensor.prep_sink_motion_occupancy",
                "host_room": "Prep Area",
                "floor": "main",
                "sensor_type": "pir_motion",
            }
        ],
    }
    topo = HouseTopologyModel(floorplan, {"Prep Area": {"room_role": "standard"}})
    assert topo.room_camera_scope["Prep Area"] == CameraCoverageScope.ADJACENT_SPILLOVER
    pir = topo.room_fast_pirs["Prep Area"][0]
    assert pir.entry_policy == PIREntryPolicy.SOLO_ALLOWED
    assert pir.can_hold_when_camera_clear is True

    engine = HouseHMMEngine(topology=topo)
    states = {
        "binary_sensor.lounge_person_occupancy": "off",
        "binary_sensor.prep_island_person_occupancy": "off",
        "binary_sensor.prep_sink_motion_occupancy": "off",
    }
    ts, _ = _step_seconds(engine, states, 2000.0, 3)

    # Walk to sink (outside camera.lounge cone) -> PIR fires -> occupied on tick 1
    states["binary_sensor.prep_sink_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 1)
    assert snaps["Prep Area"].is_occupied is True

    # Stay at sink for 30s with camera clear and PIR still latched -> stays occupied
    ts, snaps = _step_seconds(engine, states, ts, 30)
    assert snaps["Prep Area"].is_occupied is True


def test_sleep_role_holds_under_covers_retriggers_on_pir_and_releases_on_other_camera() -> None:
    """Sleep role resists clear-camera rapid decay under covers, re-triggers on in-bed PIR, and releases on exit."""
    floorplan = {
        "rooms": [
            {
                "name": "Bedroom One",
                "floor": "upstairs",
                "x": 0,
                "y": 0,
                "width": 300,
                "height": 300,
            },
            {
                "name": "Hallway One",
                "floor": "upstairs",
                "x": 300,
                "y": 0,
                "width": 200,
                "height": 300,
            },
        ],
        "connections": [
            {"from_room": "Bedroom One", "to_room": "Hallway One", "type": "door"},
        ],
        "cameras": [
            {
                "id": "camera.bedroom_one",
                "host_room": "Bedroom One",
                "floor": "upstairs",
                "x": 20,
                "y": 20,
                "heading_deg": 45,
                "fov_deg": 90,
                "range_px": 400,
                "sub_zones": [
                    {
                        "entity_id": "binary_sensor.bedroom_one_bed_person_occupancy",
                        "room": "Bedroom One",
                    }
                ],
            },
            {
                "id": "camera.hallway_one",
                "host_room": "Hallway One",
                "floor": "upstairs",
                "x": 320,
                "y": 20,
                "heading_deg": 90,
                "fov_deg": 90,
                "range_px": 300,
                "sub_zones": [
                    {
                        "entity_id": "binary_sensor.hallway_one_person_occupancy",
                        "room": "Hallway One",
                    }
                ],
            },
        ],
        "sensors": [
            {
                "entity_id": "binary_sensor.bedroom_one_motion_occupancy",
                "host_room": "Bedroom One",
                "floor": "upstairs",
                "sensor_type": "pir_motion",
            }
        ],
    }
    topo = HouseTopologyModel(
        floorplan,
        {
            "Bedroom One": {"room_role": "sleep"},
            "Hallway One": {"room_role": "transit"},
        },
    )
    assert topo.room_role["Bedroom One"] == "sleep"
    assert topo.room_camera_scope["Bedroom One"] == CameraCoverageScope.FULL_ROOM

    engine = HouseHMMEngine(topology=topo)
    states = {
        "binary_sensor.bedroom_one_bed_person_occupancy": "on",
        "binary_sensor.bedroom_one_motion_occupancy": "on",
        "binary_sensor.hallway_one_person_occupancy": "off",
    }
    ts, snaps = _step_seconds(engine, states, 3000.0, 5, sleep_mode_enabled=True)
    assert snaps["Bedroom One"].is_occupied is True
    assert snaps["Bedroom One"].room_role == "sleep"

    # Climb under covers: camera loses person detection, PIR goes clear -> holds occupied past 25s
    states["binary_sensor.bedroom_one_bed_person_occupancy"] = "off"
    states["binary_sensor.bedroom_one_motion_occupancy"] = "off"
    ts, snaps = _step_seconds(engine, states, ts, 25, sleep_mode_enabled=True)
    assert snaps["Bedroom One"].is_occupied is True
    assert "quiet_role_hold" in snaps["Bedroom One"].active_drivers

    # Roll over in bed: PIR fires alone while camera stays clear -> reinforces and keeps occupied
    states["binary_sensor.bedroom_one_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 3, sleep_mode_enabled=True)
    assert snaps["Bedroom One"].is_occupied is True
    assert snaps["Bedroom One"].probability >= 0.80

    # Walk out into Hallway One camera -> quiet_role_hold releases and Bedroom One clears
    states["binary_sensor.bedroom_one_motion_occupancy"] = "off"
    states["binary_sensor.hallway_one_person_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 25, sleep_mode_enabled=True)
    assert "quiet_role_hold" not in snaps["Bedroom One"].active_drivers
    assert snaps["Bedroom One"].is_occupied is False


def test_no_personal_house_names_hardcoded_in_component_python() -> None:
    """Guardrail: component Python code must not hardcode personal names or house-specific room names."""
    comp_dir = Path("custom_components/presence_detection_designer")
    forbidden = ("margot", "kelsey", "lucas", "bedside_shade", "ratgdov25i")
    for py_file in comp_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8").lower()
        for token in forbidden:
            assert token not in text, f"Found forbidden hardcoded token {token!r} in {py_file}"
