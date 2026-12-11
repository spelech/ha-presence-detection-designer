"""Unit tests for v0.7.2 dead-end bathroom hold, sensor-scarcity PIR boost, and exterior/bounded door entry."""

from __future__ import annotations

from custom_components.presence_detection_designer.engine.hmm_engine import (
    HouseHMMEngine,
    HouseTopologyModel,
)
from custom_components.presence_detection_designer.engine.room_roles import (
    ROOM_ROLE_PROFILES,
    RoomRole,
)


def _step_seconds(
    engine: HouseHMMEngine,
    states: dict[str, str],
    start_ts: float,
    count: int,
    *,
    ekf_tracks: dict | None = None,
) -> tuple[float, dict]:
    ts = start_ts
    snaps = {}
    for _ in range(count):
        ts += 1.0
        snaps = engine.step(
            now_ts=ts,
            state_getter=lambda eid: states.get(eid, "off"),
            ekf_tracks=ekf_tracks,
        )
    return ts, snaps


def test_room_role_profiles_separated_and_declarative() -> None:
    assert ROOM_ROLE_PROFILES[RoomRole.SLEEP].quiet_hazard_mult < 1.0
    assert ROOM_ROLE_PROFILES[RoomRole.SLEEP].pir_self_entry_when_quiet is True
    assert ROOM_ROLE_PROFILES[RoomRole.SLEEP].dead_end_hold_sec == 0.0
    assert ROOM_ROLE_PROFILES[RoomRole.BATH].dead_end_hold_sec == 2700.0
    assert ROOM_ROLE_PROFILES[RoomRole.BATH].pir_self_entry_when_quiet is False
    assert ROOM_ROLE_PROFILES[RoomRole.EXTERIOR_ENTRY].exterior_entry_door_boost is True
    assert ROOM_ROLE_PROFILES[RoomRole.TRANSIT].hazard_mult > 1.0


def test_num_doorways_derived_and_overridable() -> None:
    floorplan = {
        "rooms": [
            {"name": "Master Bedroom", "floor": "upstairs"},
            {"name": "Master Bathroom", "floor": "upstairs"},
            {"name": "Upstairs Hallway & Stairs", "floor": "upstairs"},
        ],
        "connections": [
            {"from_room": "Master Bedroom", "to_room": "Master Bathroom"},
            {"from_room": "Master Bedroom", "to_room": "Upstairs Hallway & Stairs"},
        ],
    }
    topo = HouseTopologyModel(floorplan, {})
    assert topo.room_num_doorways["Master Bathroom"] == 1
    assert topo.room_is_dead_end["Master Bathroom"] is True
    assert topo.room_num_doorways["Master Bedroom"] == 2
    assert topo.room_is_dead_end["Master Bedroom"] is False

    # Explicit override for a Jack-and-Jill bathroom with 2 doorways
    topo_override = HouseTopologyModel(
        floorplan,
        {"Master Bathroom": {"num_doorways": 2}},
    )
    assert topo_override.room_num_doorways["Master Bathroom"] == 2
    assert topo_override.room_is_dead_end["Master Bathroom"] is False


def test_dead_end_bathroom_hold_survives_shower_and_clears_on_exit() -> None:
    floorplan = {
        "rooms": [
            {"name": "Master Bedroom", "floor": "upstairs"},
            {"name": "Master Bathroom", "floor": "upstairs"},
            {"name": "Living Room", "floor": "main"},
        ],
        "connections": [
            {"from_room": "Master Bedroom", "to_room": "Master Bathroom"},
        ],
        "cameras": [
            {
                "id": "master_bedroom",
                "host_room": "Master Bedroom",
                "floor": "upstairs",
                "sub_zones": [
                    {
                        "entity_id": "binary_sensor.master_bedroom_walkway_person_occupancy",
                        "room": "Master Bedroom",
                    },
                    {
                        "entity_id": "binary_sensor.master_bathroom_person_occupancy",
                        "room": "Master Bathroom",
                    },
                ],
            },
            {
                "id": "living_room",
                "host_room": "Living Room",
                "floor": "main",
                "sub_zones": [
                    {
                        "entity_id": "binary_sensor.living_room_floor_person_occupancy",
                        "room": "Living Room",
                    },
                ],
            },
        ],
        "sensors": [
            {
                "entity_id": "binary_sensor.master_bathroom_motion_occupancy",
                "host_room": "Master Bathroom",
                "floor": "upstairs",
                "sensor_type": "pir_motion",
            }
        ],
    }
    topo = HouseTopologyModel(floorplan, {"Master Bathroom": {"room_role": "bath"}})
    engine = HouseHMMEngine(topology=topo)

    # Phone sits on Master Bedroom nightstand (95% EKF in Master Bedroom, 0% in Bathroom)
    ekf_tracks = {
        "steve": {
            "floor": "upstairs",
            "sigma_x_ft": 2.0,
            "sigma_y_ft": 2.0,
            "room_probabilities": {"Master Bedroom": 0.95, "Master Bathroom": 0.0},
        }
    }
    states = {
        "binary_sensor.master_bathroom_person_occupancy": "off",
        "binary_sensor.master_bathroom_motion_occupancy": "off",
        "binary_sensor.master_bedroom_walkway_person_occupancy": "off",
        "binary_sensor.living_room_floor_person_occupancy": "off",
    }
    ts = 1000.0
    ts, _ = _step_seconds(engine, states, ts, 3, ekf_tracks=ekf_tracks)

    # Enter Master Bathroom via doorway camera + PIR
    states["binary_sensor.master_bathroom_person_occupancy"] = "on"
    states["binary_sensor.master_bathroom_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 3, ekf_tracks=ekf_tracks)
    assert snaps["Master Bathroom"].is_occupied is True
    assert snaps["Master Bathroom"].is_dead_end is True
    assert snaps["Master Bathroom"].num_doorways == 1

    # Step behind shower glass: doorway camera & PIR clear, another person walks in Living Room
    states["binary_sensor.master_bathroom_person_occupancy"] = "off"
    states["binary_sensor.master_bathroom_motion_occupancy"] = "off"
    states["binary_sensor.living_room_floor_person_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 180, ekf_tracks=ekf_tracks)
    assert snaps["Master Bathroom"].is_occupied is True
    assert "dead_end_hold" in snaps["Master Bathroom"].active_drivers

    # Exit into Master Bedroom -> dead_end_hold drops and Master Bathroom clears cleanly
    states["binary_sensor.living_room_floor_person_occupancy"] = "off"
    states["binary_sensor.master_bedroom_walkway_person_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 15, ekf_tracks=ekf_tracks)
    assert "dead_end_hold" not in snaps["Master Bathroom"].active_drivers
    assert snaps["Master Bathroom"].is_occupied is False


def test_dead_end_bathroom_hold_respects_safety_cap() -> None:
    floorplan = {
        "rooms": [
            {"name": "Master Bedroom", "floor": "upstairs"},
            {"name": "Master Bathroom", "floor": "upstairs"},
        ],
        "connections": [
            {"from_room": "Master Bedroom", "to_room": "Master Bathroom"},
        ],
        "cameras": [
            {
                "id": "master_bedroom",
                "host_room": "Master Bedroom",
                "floor": "upstairs",
                "sub_zones": [
                    {
                        "entity_id": "binary_sensor.master_bathroom_person_occupancy",
                        "room": "Master Bathroom",
                    },
                ],
            },
        ],
    }
    topo = HouseTopologyModel(floorplan, {"Master Bathroom": {"room_role": "bath"}})
    engine = HouseHMMEngine(topology=topo)
    states = {"binary_sensor.master_bathroom_person_occupancy": "on"}
    ts = 1000.0
    ts, snaps = _step_seconds(engine, states, ts, 3)
    assert snaps["Master Bathroom"].is_occupied is True

    # Simulate 46 minutes later (> 2700s cap) with no physical activity
    states["binary_sensor.master_bathroom_person_occupancy"] = "off"
    ts = 1003.0 + 2710.0
    engine._last_decay_ts = ts - 1.0
    snaps = engine.step(now_ts=ts, state_getter=lambda eid: states.get(eid, "off"))
    assert "dead_end_hold" not in snaps["Master Bathroom"].active_drivers


def test_limited_sensor_transit_room_single_pir_crosses_lighting_threshold() -> None:
    floorplan = {
        "rooms": [
            {"name": "Master Bedroom", "floor": "upstairs"},
            {"name": "Upstairs Hallway & Stairs", "floor": "upstairs"},
        ],
        "connections": [
            {"from_room": "Master Bedroom", "to_room": "Upstairs Hallway & Stairs"},
        ],
        "sensors": [
            {
                "entity_id": "binary_sensor.upstairs_hallway_motion_occupancy",
                "host_room": "Upstairs Hallway & Stairs",
                "floor": "upstairs",
                "sensor_type": "pir_motion",
            }
        ],
    }
    topo = HouseTopologyModel(
        floorplan,
        {"Upstairs Hallway & Stairs": {"room_role": "transit"}},
    )
    # Match live Upstairs Hallway spillover (~9%, recommended_lighting_threshold = 72%)
    topo.pir_spillover["binary_sensor.upstairs_hallway_motion_occupancy"] = {"Master Bedroom": 0.09}
    topo.room_spillover_exposure["Upstairs Hallway & Stairs"] = 0.09
    assert topo.room_has_high_value_sensor["Upstairs Hallway & Stairs"] is False

    engine = HouseHMMEngine(topology=topo)
    # Master Bedroom is actively occupied (corroborates hallway PIR), hallway starts deep vacant (-4.0)
    engine.occupied["Master Bedroom"] = True
    engine.log_odds["Master Bedroom"] = 3.5
    engine.entered_at["Master Bedroom"] = 1990.0
    engine.log_odds["Upstairs Hallway & Stairs"] = -4.0

    states = {"binary_sensor.upstairs_hallway_motion_occupancy": "off"}
    ts = 2000.0
    ts, _ = _step_seconds(engine, states, ts, 2)

    # Single hallway PIR fires -> should immediately cross theta_enter and >= 72%
    states["binary_sensor.upstairs_hallway_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 1)
    hall = snaps["Upstairs Hallway & Stairs"]
    assert hall.has_high_value_sensor is False
    assert hall.is_occupied is True
    assert hall.probability >= 0.72

    # Motion clears -> transit hazard still clears hallway quickly
    states["binary_sensor.upstairs_hallway_motion_occupancy"] = "off"
    ts, snaps = _step_seconds(engine, states, ts, 15)
    assert snaps["Upstairs Hallway & Stairs"].is_occupied is False


def test_garage_cover_boundary_opening_and_obstruction_trigger_entry() -> None:
    floorplan = {
        "rooms": [
            {"name": "Garage", "floor": "main"},
            {"name": "Laundry Room", "floor": "main"},
        ],
        "connections": [
            {"from_room": "Garage", "to_room": "Laundry Room"},
        ],
    }
    room_configs = {
        "Garage": {
            "mode": "bounded",
            "room_role": "exterior_entry",
            "trigger_entities": [
                "binary_sensor.garage_motion",
                "binary_sensor.ratgdov25i_47a250_obstruction",
            ],
            "boundary_entities": [
                "cover.garage_door",
                "binary_sensor.garage_side_door",
                "binary_sensor.laundry_room_door",
            ],
        }
    }
    topo = HouseTopologyModel(floorplan, room_configs)
    assert "cover.garage_door" in topo.room_door_contacts["Garage"]
    pir_ids = {p.entity_id for p in topo.room_fast_pirs["Garage"]}
    assert "binary_sensor.garage_motion" in pir_ids
    assert "binary_sensor.ratgdov25i_47a250_obstruction" in pir_ids

    engine = HouseHMMEngine(topology=topo)
    states = {
        "cover.garage_door": "closed",
        "binary_sensor.garage_side_door": "off",
        "binary_sensor.laundry_room_door": "off",
        "binary_sensor.garage_motion": "off",
        "binary_sensor.ratgdov25i_47a250_obstruction": "off",
    }
    ts = 3000.0
    ts, _ = _step_seconds(engine, states, ts, 2)

    # Overhead garage door begins opening -> instant occupied entry
    states["cover.garage_door"] = "opening"
    ts, snaps = _step_seconds(engine, states, ts, 1)
    assert snaps["Garage"].is_occupied is True
    assert "door:cover.garage_door" in snaps["Garage"].active_drivers

    # Clear cover back to closed/unavailable and allow Garage to decay cleanly
    states["cover.garage_door"] = "closed"
    ts, _ = _step_seconds(engine, states, ts, 120)
    states["cover.garage_door"] = "unavailable"
    ts, snaps = _step_seconds(engine, states, ts, 2)
    assert snaps["Garage"].is_occupied is False

    # Obstruction sensor triggers entry when garage door is open
    engine2 = HouseHMMEngine(topology=topo)
    states2 = dict(states, **{"cover.garage_door": "open"})
    ts2 = 3500.0
    ts2, _ = _step_seconds(engine2, states2, ts2, 2)
    states2["binary_sensor.ratgdov25i_47a250_obstruction"] = "on"
    ts2, snaps2 = _step_seconds(engine2, states2, ts2, 1)
    assert snaps2["Garage"].is_occupied is True
    assert "pir:binary_sensor.ratgdov25i_47a250_obstruction" in snaps2["Garage"].active_drivers


def test_doorway_only_camera_bathroom_enters_on_corroborated_pir() -> None:
    floorplan = {
        "rooms": [
            {
                "name": "Master Bedroom",
                "floor": "upstairs",
                "x": 0,
                "y": 0,
                "width": 400,
                "height": 400,
            },
            {
                "name": "Master Bathroom",
                "floor": "upstairs",
                "x": 400,
                "y": 0,
                "width": 300,
                "height": 300,
            },
        ],
        "connections": [
            {
                "from_room": "Master Bedroom",
                "to_room": "Master Bathroom",
                "wall": "east",
                "offset": 100,
                "width": 60,
            },
        ],
        "cameras": [
            {
                "id": "master_bedroom",
                "host_room": "Master Bedroom",
                "floor": "upstairs",
                "x": 150,
                "y": 150,
                "heading_deg": 0,
                "fov_deg": 70,
                "range_px": 320,
                "sub_zones": [
                    {
                        "entity_id": "binary_sensor.master_bathroom_person_occupancy",
                        "room": "Master Bathroom",
                    }
                ],
            }
        ],
        "sensors": [
            {
                "entity_id": "binary_sensor.master_bathroom_motion_occupancy",
                "host_room": "Master Bathroom",
                "floor": "upstairs",
                "sensor_type": "pir_motion",
            }
        ],
    }
    topo = HouseTopologyModel(floorplan, {})
    assert topo.room_has_dedicated_camera["Master Bathroom"] is False
    assert topo.room_coverage["Master Bathroom"]["max_coverage_pct"] < 60.0
    assert topo.room_has_high_value_sensor["Master Bathroom"] is False

    engine = HouseHMMEngine(topology=topo)
    states = {
        "binary_sensor.master_bathroom_person_occupancy": "off",
        "binary_sensor.master_bathroom_motion_occupancy": "off",
    }
    ts = 4000.0
    # Establish Master Bedroom occupancy via its own PIR/camera-free or doorway setup, or step from vacant
    # Here Master Bedroom is connected; drive Master Bedroom occupied via its own sensor if needed,
    # or test Master Bathroom's doorway-only camera + PIR entry directly from corroborated state:
    engine.occupied["Master Bedroom"] = True
    engine.log_odds["Master Bedroom"] = 3.5
    ts, _ = _step_seconds(engine, states, ts, 2)

    # Doorway camera stays off in dark; corroborated bathroom PIR enters immediately
    states["binary_sensor.master_bathroom_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 1)
    assert snaps["Master Bathroom"].is_occupied is True
    assert snaps["Master Bathroom"].has_high_value_sensor is False
    assert snaps["Master Bathroom"].probability >= 0.614
