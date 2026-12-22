"""Tests for 2D Spatial Floorplan & Camera View Cone Compiler, Cross-Room Hand-Off, and 0% Idle Probability."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.presence_detection_designer.api.views import PDDFloorplanView
from custom_components.presence_detection_designer.const import (
    CONF_BAYESIAN_OBSERVATIONS,
    CONF_BOUNDARY_ENTITIES,
    CONF_CONNECTED_ROOMS,
    CONF_INACTIVITY_TIMEOUT,
    CONF_MODE,
    CONF_ROOM_NAME,
    CONF_TRIGGER_ENTITIES,
    DOMAIN,
    Mode,
    OccupancyState,
)
from custom_components.presence_detection_designer.engine.bayesian_engine import evaluate_bayesian
from custom_components.presence_detection_designer.engine.coordinator import RoomPresenceCoordinator
from custom_components.presence_detection_designer.engine.evidence_snapshot import (
    RoomEvidenceSnapshot,
)
from custom_components.presence_detection_designer.engine.state_machine import (
    RoomPresenceStateMachine,
)
from custom_components.presence_detection_designer.spatial.spatial_topology import (
    DEVICE_MODEL_PRESETS,
    apply_compiled_topology_to_config,
    compile_floorplan_topology,
    compute_camera_visibility_polygon,
    compute_cone_room_overlap_pct,
    extract_floor_wall_segments,
    line_segment_intersects_solid_wall,
    point_in_cone,
    ray_segment_intersection,
)
from tests.golden.floorplan_snapshot import load_golden_floorplan


def _unpack(resp: Any) -> tuple[int, dict[str, Any]]:
    """Extract (status_code, json_dict) from either aiohttp.web.Response or fallback dict."""
    if isinstance(resp, dict) and "status_code" in resp:
        return int(resp["status_code"]), resp["body"]
    status = getattr(resp, "status", 200)
    raw_body = getattr(resp, "body", b"{}")
    if isinstance(raw_body, bytes):
        return status, json.loads(raw_body.decode("utf-8"))
    return status, json.loads(str(raw_body))


def test_zero_percent_probability_when_idle_and_timer_decay():
    """Verify 0.0% probability when no observations are active, and smooth decay during TIMER_ACTIVE."""
    obs = [
        {
            "entity_id": "binary_sensor.living_room_couch_person_occupancy",
            "label": "Couch Zone",
            "preset": "decisive",
            "state": "on",
        }
    ]
    eval_idle = evaluate_bayesian(
        observations=obs,
        state_getter=lambda _eid: MagicMock(state="off", attributes={}),
        prior=0.20,
        threshold=0.75,
    )
    assert eval_idle.probability == 0.0
    assert eval_idle.probability_pct == 0.0
    assert eval_idle.is_occupied is False

    sm = RoomPresenceStateMachine(
        name="Living Room",
        inactivity_timeout=100,
        llm_enabled=False,
        bayesian_prior=0.20,
        bayesian_threshold=0.75,
    )
    assert sm.bayesian_probability_pct == 0.0

    # BAYES-01: Activate presence via direct trigger, then verify Bayesian score & hold
    eval_active = evaluate_bayesian(
        observations=obs,
        state_getter=lambda _eid: MagicMock(state="on", attributes={}),
        prior=0.20,
        threshold=0.75,
    )
    assert eval_active.probability_pct > 80.0
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.living_room_motion"}),
            bayesian_occupied=True,
            bayesian_probability=eval_active.probability,
            bayesian_probability_pct=eval_active.probability_pct,
            bayesian_summary=eval_active.natural_language_summary,
            active_observations=tuple(eval_active.active_observations),
        ),
        now_ts=1000.0,
    )
    assert sm.is_present is True
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED

    # Sensor clears -> starts 100s cooling countdown
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            bayesian_occupied=False,
            bayesian_probability=0.0,
            bayesian_probability_pct=0.0,
            bayesian_summary="Idle",
            inactive_observations=tuple(eval_idle.inactive_observations),
        ),
        now_ts=1010.0,
    )
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.cooling_remaining_sec == 100

    # Advance 50s -> remaining countdown halves cleanly
    assert sm.advance_time(50.0, now_ts=1060.0) is None
    assert sm.cooling_remaining_sec == 50

    # Advance remaining 50s -> vacates to 0.0%
    action = sm.advance_time(50.0, now_ts=1110.0)
    assert action == "VACATED"
    assert sm.is_present is False
    assert sm.state == OccupancyState.VACANT
    assert sm.bayesian_probability_pct == 0.0


@pytest.mark.requirement("GUARD-01", category="GUARD", req_type="FailClosedGuardrail")
def test_transitions_never_seals_on_closed_doors():
    """@requirement GUARD-01: RoomPresenceStateMachine never seals on closed doors (bounded cooling vacates)."""
    sm = RoomPresenceStateMachine(
        name="Master Bedroom",
        inactivity_timeout=60,
        llm_enabled=False,
    )
    sm.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.bed_person"}),
            human_present=True,
        ),
        now_ts=0.0,
    )
    assert sm.state == OccupancyState.OCCUPIED_CONFIRMED
    sm.apply_evidence(RoomEvidenceSnapshot(), now_ts=5.0)
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.advance_time(59.0, now_ts=64.0) is None
    assert sm.state == OccupancyState.OCCUPIED_COOLING
    assert sm.advance_time(1.0, now_ts=65.0) == "VACATED"
    assert sm.state == OccupancyState.VACANT


@pytest.mark.requirement("STATE-06", category="STATE", req_type="PositiveFeature")
def test_cross_room_timer_handoff(mock_hass):
    """Verify that when an adjacent connected room detects a person, a vacating timer zeros out immediately."""
    lr_cfg = {
        CONF_ROOM_NAME: "Living Room",
        CONF_MODE: Mode.OPEN,
        CONF_CONNECTED_ROOMS: ["Dining Room", "Front Entry"],
        CONF_TRIGGER_ENTITIES: ["binary_sensor.lr_zone"],
        "inactivity_timeout": 240,
    }
    dr_cfg = {
        CONF_ROOM_NAME: "Dining Room",
        CONF_MODE: Mode.OPEN,
        CONF_CONNECTED_ROOMS: ["Living Room", "Kitchen"],
        CONF_TRIGGER_ENTITIES: ["binary_sensor.dr_zone"],
        "inactivity_timeout": 180,
    }

    states = {
        "binary_sensor.lr_zone": MagicMock(state="off", attributes={}),
        "binary_sensor.dr_zone": MagicMock(state="off", attributes={}),
    }
    mock_hass.states.get = lambda eid: states.get(eid)

    lr_coord = RoomPresenceCoordinator(mock_hass, "entry_lr", lr_cfg)
    dr_coord = RoomPresenceCoordinator(mock_hass, "entry_dr", dr_cfg)
    mock_hass.data[DOMAIN] = {
        "entry_lr": lr_coord,
        "entry_dr": dr_coord,
    }

    # 1. Person detected in Living Room, then leaves Living Room zone (cooling starts at 240s)
    lr_coord.state_machine.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.lr_zone"}), human_present=True
        )
    )
    lr_coord.state_machine.apply_evidence(RoomEvidenceSnapshot())
    assert lr_coord.state_machine.is_present is True
    assert lr_coord.state_machine.state == OccupancyState.OCCUPIED_COOLING
    assert lr_coord.state_machine.cooling_remaining_sec == 240

    # 2. Person enters adjacent Dining Room -> Living Room cooling immediately clears!
    states["binary_sensor.dr_zone"].state = "on"
    dr_coord.state_machine.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.dr_zone"}), human_present=True
        )
    )
    dr_coord._notify_connected_rooms_if_active()

    assert lr_coord.state_machine.cooling_remaining_sec == 0
    assert lr_coord.state_machine.is_present is False
    assert lr_coord.state_machine.state == OccupancyState.VACANT
    assert lr_coord.state_machine.bayesian_probability_pct == 0.0
    assert lr_coord.state_machine.last_handoff_room == "Dining Room"

    # 3. Multi-person safety: if Living Room still has an active sensor, adjacent room does NOT vacate it
    lr_coord.state_machine.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.lr_zone"}), human_present=True
        )
    )
    assert lr_coord.state_machine.is_present is True
    assert lr_coord.notify_adjacent_occupancy("Dining Room") is False
    assert lr_coord.state_machine.is_present is True


@pytest.mark.requirement("SPATIAL-01", category="SPATIAL", req_type="PositiveFeature")
def test_spatial_topology_compiler_and_apply():
    """Test 2D floorplan geometry, camera cone overlap, topology compilation, and config application."""
    assert point_in_cone(100, 50, 50, 50, 0, 90, 100) is True
    assert point_in_cone(0, 50, 50, 50, 0, 90, 100) is False

    overlap = compute_cone_room_overlap_pct(
        {"floor": "main", "x": 10, "y": 50, "heading_deg": 0, "fov_deg": 100, "range_px": 200},
        {"floor": "main", "x": 20, "y": 20, "width": 80, "height": 60},
    )
    assert overlap > 50.0

    fp = load_golden_floorplan()
    compiled = compile_floorplan_topology(fp)

    conn_map = compiled["connected_rooms_map"]
    # Verify key house connections described by user
    assert "Living Room" in conn_map["Front Entry"]
    assert "Kitchen" in conn_map["Front Entry"]
    assert "Office" in conn_map["Front Entry"]
    assert "Dining Room" in conn_map["Living Room"]
    assert "Kitchen" in conn_map["Dining Room"]
    assert "Kitchen" in conn_map["Family Room"]
    assert "Front Entry" in conn_map["Family Room"]
    assert "Garage" in conn_map["Family Room"]
    assert "Basement Play Area" in conn_map["Family Room"]
    assert "Storage Room" in conn_map["Basement Play Area"]
    assert "Basement Theater" in conn_map["Basement Play Area"]

    # Verify seal analysis
    seal = compiled["seal_analysis"]
    assert seal["Front Entry"]["can_be_bounded"] is False
    assert seal["Storage Room"]["can_be_bounded"] is False
    assert seal["Garage"]["can_be_bounded"] is False

    # Verify camera cone spillovers detected (Living Room -> Front Entry, Family Room -> Kitchen, etc.)
    spill_cams = {
        ca["camera_id"] for ca in compiled["camera_analysis"] if ca["has_multi_room_bleed"]
    }
    assert "camera.living_room" in spill_cams
    assert "camera.family_room" in spill_cams
    assert "camera.master_bedroom" in spill_cams

    # Verify apply_compiled_topology_to_config fixes fake bounded rooms and downgrades spillover whole-frame sensor
    fe_cfg = {
        CONF_ROOM_NAME: "Front Entry",
        CONF_MODE: "bounded",
        CONF_BOUNDARY_ENTITIES: ["binary_sensor.front_door"],
        CONF_TRIGGER_ENTITIES: ["binary_sensor.front_entry_entryway_person_occupancy"],
        CONF_BAYESIAN_OBSERVATIONS: [
            {
                "entity_id": "binary_sensor.front_entry_entryway_person_occupancy",
                "label": "Front Entry Zone",
                "preset": "decisive",
                "prob_given_true": 0.94,
                "prob_given_false": 0.03,
            }
        ],
    }
    updated_fe = apply_compiled_topology_to_config(fe_cfg, compiled)
    # Explicit user-configured mode & boundary entities are never silently overwritten on compile
    assert updated_fe[CONF_MODE] == "bounded"
    assert updated_fe[CONF_BOUNDARY_ENTITIES] == ["binary_sensor.front_door"]
    assert "Living Room" in updated_fe[CONF_CONNECTED_ROOMS]
    # Unset mode still defaults to open when not sealable
    fe_unset = dict(fe_cfg)
    fe_unset.pop(CONF_MODE, None)
    assert apply_compiled_topology_to_config(fe_unset, compiled)[CONF_MODE] == "open"

    lr_cfg = {
        CONF_ROOM_NAME: "Living Room",
        CONF_MODE: "open",
        CONF_TRIGGER_ENTITIES: [
            "binary_sensor.living_room_couch_person_occupancy",
            "binary_sensor.living_room_person_occupancy",
        ],
        CONF_BAYESIAN_OBSERVATIONS: [
            {
                "entity_id": "binary_sensor.living_room_couch_person_occupancy",
                "label": "Living Room Couch Zone",
                "preset": "decisive",
                "prob_given_true": 0.94,
                "prob_given_false": 0.03,
            },
            {
                "entity_id": "binary_sensor.living_room_person_occupancy",
                "label": "Living Room Camera Person (Full Frame)",
                "preset": "strong",
                "prob_given_true": 0.85,
                "prob_given_false": 0.06,
            },
        ],
    }
    updated_lr = apply_compiled_topology_to_config(lr_cfg, compiled)
    assert "binary_sensor.living_room_person_occupancy" not in updated_lr[CONF_TRIGGER_ENTITIES]
    full_frame_obs = next(
        o
        for o in updated_lr[CONF_BAYESIAN_OBSERVATIONS]
        if o["entity_id"] == "binary_sensor.living_room_person_occupancy"
    )
    assert full_frame_obs["preset"] == "supporting"
    assert full_frame_obs["prob_given_true"] == 0.55
    assert full_frame_obs["prob_given_false"] == 0.20


@pytest.mark.anyio
async def test_floorplan_view_endpoints(mock_hass):
    """Test GET and POST /api/presence_detection_designer/floorplan endpoints."""
    mock_hass.states.get = lambda _eid: None
    coord = RoomPresenceCoordinator(
        mock_hass,
        "entry_fe",
        {
            CONF_ROOM_NAME: "Kitchen",
            CONF_MODE: "bounded",
            CONF_BOUNDARY_ENTITIES: ["binary_sensor.front_door"],
        },
    )
    mock_hass.data[DOMAIN] = {"entry_fe": coord}

    view = PDDFloorplanView()
    req_get = MagicMock()
    req_get.app = {"hass": mock_hass}
    status_get, body_get = _unpack(await view.get(req_get))
    assert status_get == 200
    assert len(body_get["floorplan"]["floors"]) == 2
    assert body_get["floorplan"]["cameras"] == []
    assert body_get["floorplan"]["sensors"] == []
    assert body_get["floorplan"]["ble_proxies"] == []
    assert "connected_rooms_map" in body_get["compiled_topology"]

    req_compile = MagicMock()
    req_compile.app = {"hass": mock_hass}
    req_compile.json = AsyncMock(return_value={"action": "compile_and_apply"})
    status_compile, body_compile = _unpack(await view.post(req_compile))
    assert status_compile == 200
    assert len(body_compile["updated_rooms"]) == 1
    # Explicit user mode is preserved on compile_and_apply (never silently overwritten)
    assert coord.mode == Mode.BOUNDED
    assert "Living Room" in coord.connected_rooms

    req_reset = MagicMock()
    req_reset.app = {"hass": mock_hass}
    req_reset.json = AsyncMock(return_value={"action": "reset"})
    status_reset, _ = _unpack(await view.post(req_reset))
    assert status_reset == 200


def test_extract_floor_wall_segments_and_doorway_subtraction():
    """Verify doorway openings are correctly subtracted from perimeter walls to form solid segments."""
    room = {
        "id": "test_room",
        "name": "Test Room",
        "floor": "main",
        "x": 100,
        "y": 100,
        "width": 200,
        "height": 100,
        "entryways": [
            {
                "id": "door_top",
                "wall": "top",
                "offset": 50,
                "width": 40,
                "type": "door",
            }
        ],
    }
    segments = extract_floor_wall_segments([room])
    # Top wall (length 200): solid from 0..50 -> (100,100)-(150,100), and 90..200 -> (190,100)-(300,100)
    top_segs = [s for s in segments if s[0][1] == 100 and s[1][1] == 100]
    assert len(top_segs) == 2
    assert ((100.0, 100), (150.0, 100)) in top_segs
    assert ((190.0, 100), (300.0, 100)) in top_segs

    # Bottom wall has no door: solid from 100..300 at y=200
    bottom_segs = [s for s in segments if s[0][1] == 200 and s[1][1] == 200]
    assert len(bottom_segs) == 1
    assert bottom_segs[0] == ((100.0, 200), (300.0, 200))


def test_ray_segment_intersection_and_solid_wall_occlusion():
    """Test 2D ray-segment intersection and solid blocker detection."""
    # Ray along +X axis
    t_hit = ray_segment_intersection(0, 50, 1, 0, 100, 0, 100, 100)
    assert t_hit == 100.0

    # Ray misses segment
    t_miss = ray_segment_intersection(0, 50, 1, 0, 100, 60, 100, 100)
    assert t_miss is None

    # Line of sight occlusion test
    solid_segs = [((100, 0), (100, 40)), ((100, 60), (100, 100))]
    # Sightline through the doorway gap [40..60] is NOT occluded
    assert not line_segment_intersects_solid_wall(10, 50, 200, 50, solid_segs)
    # Sightline through solid wall [0..40] IS occluded
    assert line_segment_intersects_solid_wall(10, 20, 200, 20, solid_segs)


def test_camera_visibility_polygon_doorway_pass_through():
    """Verify camera visibility polygon stops at solid walls and passes through doorway apertures."""
    solid_segs = [
        ((100.0, 0.0), (100.0, 40.0)),
        ((100.0, 60.0), (100.0, 100.0)),
        ((250.0, 0.0), (250.0, 100.0)),  # far wall behind door
    ]
    cam = {
        "x": 10,
        "y": 50,
        "heading_deg": 0,
        "fov_deg": 90,
        "range_px": 300,
        "floor": "main",
    }
    poly = compute_camera_visibility_polygon(cam, solid_segs)
    assert len(poly) > 10
    # Origin is first vertex
    assert poly[0] == (10.0, 50.0)

    # The ray aimed through the door at y=50 hits the far wall at x=250
    center_rays = [p for p in poly if abs(p[1] - 50.0) < 1.0 and p[0] > 10.0]
    assert any(abs(p[0] - 250.0) < 2.0 for p in center_rays)

    # Rays aimed at solid walls stop around x=100
    blocked_rays = [p for p in poly if abs(p[1] - 20.0) < 2.0]
    assert any(abs(p[0] - 100.0) < 2.0 for p in blocked_rays)


def test_occluded_cone_room_overlap_pct_doorway_penetration():
    """Verify compute_cone_room_overlap_pct detects zero coverage when blocked by a solid wall and positive coverage when open."""
    cam = {
        "x": 50,
        "y": 50,
        "heading_deg": 0,
        "fov_deg": 90,
        "range_px": 200,
        "floor": "main",
    }
    adj_room = {"floor": "main", "x": 110, "y": 20, "width": 80, "height": 60}

    # 1. Solid wall completely blocking adjacent room
    solid_wall = [((100.0, 0.0), (100.0, 100.0))]
    pct_blocked = compute_cone_room_overlap_pct(
        cam, adj_room, grid_steps=10, solid_segments=solid_wall
    )
    assert pct_blocked == 0.0

    # 2. Doorway opening in the wall allows cone to penetrate adjacent room
    door_wall = [((100.0, 0.0), (100.0, 35.0)), ((100.0, 65.0), (100.0, 100.0))]
    pct_door = compute_cone_room_overlap_pct(cam, adj_room, grid_steps=10, solid_segments=door_wall)
    assert pct_door > 20.0


def test_floorplan_multi_sensor_layers_and_compilation():
    """Verify PIR motion cones, Frigate 2D sub-zones, door contacts, and BLE proxy anchors compile on the floorplan."""
    fp = load_golden_floorplan()
    assert len(fp.get("sensors", [])) >= 12
    assert len(fp.get("ble_proxies", [])) >= 10

    pir_sensors = [s for s in fp["sensors"] if s.get("sensor_type") == "pir_motion"]
    door_sensors = [s for s in fp["sensors"] if s.get("sensor_type") == "door_contact"]
    assert len(pir_sensors) >= 10
    assert len(door_sensors) >= 4

    # Every camera has 2D sub_zones mapped onto the floorplan
    for cam in fp["cameras"]:
        assert len(cam.get("sub_zones", [])) >= 1
        for sz in cam["sub_zones"]:
            assert "entity_id" in sz
            assert "x" in sz and "y" in sz and "width" in sz and "height" in sz

    compiled = compile_floorplan_topology(fp)
    assert len(compiled.get("pir_analysis", [])) == len(pir_sensors)
    assert len(compiled.get("sub_zone_analysis", [])) >= 20
    assert len(compiled.get("ble_proxy_analysis", [])) >= 10

    # PIR analysis includes wall-occluded visibility polygons
    first_pir = compiled["pir_analysis"][0]
    assert len(first_pir["visibility_polygon"]) > 5

    # Room coverage tracks uncovered negative-space percentage
    assert "uncovered_pct" in compiled["room_coverage"]["Master Bathroom"]
    assert compiled["room_coverage"]["Master Bathroom"]["uncovered_pct"] >= 50.0


def test_calibrated_v4_floorplan_and_device_model_presets():
    """Verify v4 blueprint calibration, uniform Tapo C110 model presets, and stepped room polygons."""
    assert "tapo_c110_corner" in DEVICE_MODEL_PRESETS
    assert DEVICE_MODEL_PRESETS["tapo_c110_corner"]["fov_deg"] == 110
    assert "tapo_c110_overhead" in DEVICE_MODEL_PRESETS
    assert DEVICE_MODEL_PRESETS["tapo_c110_overhead"]["fov_deg"] == 164

    fp = load_golden_floorplan()
    assert fp["version"] == 5
    assert "floor_wall_segments" in fp
    assert set(fp["floor_wall_segments"].keys()) == {"upstairs", "main", "basement"}

    rooms_by_name = {r["name"]: r for r in fp["rooms"]}
    for required_room in (
        "Master W.I.C",
        "Upstairs Bathroom",
        "Master Bathroom",
        "Powder Bath",
        "Laundry Room",
    ):
        assert required_room in rooms_by_name

    # Verify stepped polygons on interlocking rooms
    assert rooms_by_name["Upstairs Bathroom"].get("svg_path", "").startswith("M ")
    assert rooms_by_name["Master Bathroom"].get("svg_path", "").startswith("M ")
    assert rooms_by_name["Kids Room"].get("svg_path", "").startswith("M ")
    assert rooms_by_name["Guest Room"].get("svg_path", "").startswith("M ")

    # Verify uniform Tapo C110 camera presets (9 corner @ 110 deg + 1 high overhead garage @ 164 deg)
    cams_by_id = {c["id"]: c for c in fp["cameras"]}
    assert len(cams_by_id) == 10
    for cid, cam in cams_by_id.items():
        if cid == "camera.garage":
            assert cam["model_preset"] == "tapo_c110_overhead"
            assert cam["fov_deg"] == 164
        else:
            assert cam["model_preset"] == "tapo_c110_corner"
            assert cam["fov_deg"] == 110

    # Verify Family Room camera does not leak through solid wall into Laundry Room
    compiled = compile_floorplan_topology(fp)
    fr_cam = next(
        ca for ca in compiled["camera_analysis"] if ca["camera_id"] == "camera.family_room"
    )
    spill_rooms = {t["room_name"] for t in fr_cam["spillover_targets"]}
    assert "Kitchen" in spill_rooms
    assert "Laundry Room" not in spill_rooms


def test_ikea_vallhorn_and_wyze_sense_presets_and_dual_lobe_raycast():
    """Verify IKEA VALLHORN dual-lobe PIR and Wyze Sense PIR/Contact hardware presets."""
    import math

    from custom_components.presence_detection_designer.spatial.spatial_topology import (
        DEVICE_MODEL_PRESETS,
        compute_camera_visibility_polygon,
    )

    assert "ikea_vallhorn_pir" in DEVICE_MODEL_PRESETS
    vallhorn = DEVICE_MODEL_PRESETS["ikea_vallhorn_pir"]
    assert vallhorn["fov_deg"] == 120
    assert vallhorn["default_range_px"] == 260
    assert vallhorn["inner_fov_deg"] == 60
    assert vallhorn["inner_range_px"] == 520
    assert vallhorn["range_m"] == 5.0
    assert vallhorn["inner_range_m"] == 10.0

    assert "wyze_sense_pir" in DEVICE_MODEL_PRESETS
    wyze_pir = DEVICE_MODEL_PRESETS["wyze_sense_pir"]
    assert wyze_pir["fov_deg"] == 120
    assert wyze_pir["default_range_px"] == 405
    assert wyze_pir["range_ft"] == 25.5

    assert "wyze_sense_contact" in DEVICE_MODEL_PRESETS
    wyze_contact = DEVICE_MODEL_PRESETS["wyze_sense_contact"]
    assert wyze_contact["category"] == "door_contact"
    assert wyze_contact["actuation_gap_mm"] == 20

    assert "ring_alarm_pir_gen2" in DEVICE_MODEL_PRESETS
    ring_pir = DEVICE_MODEL_PRESETS["ring_alarm_pir_gen2"]
    assert ring_pir["fov_deg"] == 90
    assert ring_pir["default_range_px"] == 475
    assert ring_pir["range_ft"] == 30.0

    # Verify dual-lobe raycast for IKEA VALLHORN in an unoccluded space
    sensor = {
        "x": 100,
        "y": 100,
        "heading_deg": 0,
        "fov_deg": 120,
        "range_px": 260,
        "model_preset": "ikea_vallhorn_pir",
    }
    poly = compute_camera_visibility_polygon(sensor, [])
    dists = [math.hypot(px - 100.0, py - 100.0) for px, py in poly[1:]]
    assert max(dists) > 515.0  # 60° center beam reaches 520px (10m)
    assert min(dists) < 265.0  # 120° peripheral wings reach 260px (5m)

    # Verify decommissioned basement Wyze sensors are not on the default floorplan and PARASOLL is excluded
    assert "ikea_parasoll_contact" not in DEVICE_MODEL_PRESETS
    fp = load_golden_floorplan()
    sensors_by_id = {s["id"]: s for s in fp["sensors"]}
    assert "binary_sensor.motion_detector_basement1" not in sensors_by_id
    assert "binary_sensor.laundry_room_pir_motion" in sensors_by_id
    assert sensors_by_id["binary_sensor.laundry_room_pir_motion"]["host_room"] == "Laundry Room"
    assert (
        sensors_by_id["binary_sensor.laundry_room_pir_motion"]["model_preset"]
        == "ring_alarm_pir_gen2"
    )
    assert "sonoff_snzb_03pr2" in DEVICE_MODEL_PRESETS


def test_compile_preserves_curated_room_settings_and_strips_keypad_pirs():
    """Verify Compile & Apply strips flaky keypad PIRs and preserves curated room settings."""
    fp = load_golden_floorplan()
    for room in fp.get("rooms", []):
        if room.get("name") == "Kids Room":
            room["name"] = "Kids Room"
    compiled = compile_floorplan_topology(fp)
    rules = compiled["compiled_room_rules"]

    # Kids Room uses 300s bedroom timeout when timeout is unset
    assert rules["Kids Room"]["recommended_inactivity_timeout"] == 300
    updated_kids = apply_compiled_topology_to_config(
        {
            CONF_ROOM_NAME: "Kids Room",
            CONF_TRIGGER_ENTITIES: [],
            CONF_BAYESIAN_OBSERVATIONS: {},
        },
        compiled,
    )
    assert updated_kids[CONF_INACTIVITY_TIMEOUT] == 300

    # Front Entry with legacy keypad PIR in config: keypad PIR is stripped and never re-injected
    fe_cfg = {
        CONF_ROOM_NAME: "Front Entry",
        CONF_MODE: str(Mode.BOUNDED),
        CONF_BOUNDARY_ENTITIES: ["binary_sensor.front_door"],
        CONF_TRIGGER_ENTITIES: [
            "binary_sensor.basement_stairs_top_motion",
            "binary_sensor.keypad_motion",
        ],
        CONF_BAYESIAN_OBSERVATIONS: {
            "binary_sensor.keypad_motion": {"weight_preset": "strong"},
            "binary_sensor.upper_level_keypad_motion": {"weight_preset": "strong"},
        },
    }
    updated_fe = apply_compiled_topology_to_config(fe_cfg, compiled)
    assert "binary_sensor.keypad_motion" not in updated_fe[CONF_TRIGGER_ENTITIES]
    assert "binary_sensor.keypad_motion" not in updated_fe[CONF_BAYESIAN_OBSERVATIONS]
    assert "binary_sensor.upper_level_keypad_motion" not in updated_fe[CONF_BAYESIAN_OBSERVATIONS]
    assert "binary_sensor.basement_stairs_top_motion" in updated_fe[CONF_TRIGGER_ENTITIES]
    # Explicit user mode is preserved on compile (never silently overwritten)
    assert updated_fe[CONF_MODE] == str(Mode.BOUNDED)
    assert updated_fe[CONF_BOUNDARY_ENTITIES] == ["binary_sensor.front_door"]

    # Garage never re-injects garage_keypad_motion
    garage_cfg = {
        CONF_ROOM_NAME: "Garage",
        CONF_TRIGGER_ENTITIES: ["binary_sensor.garage_keypad_motion"],
        CONF_BAYESIAN_OBSERVATIONS: {},
    }
    updated_garage = apply_compiled_topology_to_config(garage_cfg, compiled)
    assert "binary_sensor.garage_keypad_motion" not in updated_garage[CONF_TRIGGER_ENTITIES]
    assert "binary_sensor.garage_keypad_motion" not in updated_garage[CONF_BAYESIAN_OBSERVATIONS]

    # Curated Laundry Room settings (bounded + doorway boundary, connected_rooms, timeout=90) survive compile
    laundry_cfg = {
        CONF_ROOM_NAME: "Laundry Room",
        CONF_MODE: str(Mode.BOUNDED),
        CONF_BOUNDARY_ENTITIES: ["binary_sensor.laundry_room_door"],
        CONF_CONNECTED_ROOMS: ["Garage", "Living Room"],
        CONF_INACTIVITY_TIMEOUT: 90,
        CONF_TRIGGER_ENTITIES: ["binary_sensor.laundry_room_ring_motion"],
        CONF_BAYESIAN_OBSERVATIONS: {},
    }
    updated_laundry = apply_compiled_topology_to_config(laundry_cfg, compiled)
    assert updated_laundry[CONF_MODE] == str(Mode.BOUNDED)
    assert updated_laundry[CONF_BOUNDARY_ENTITIES] == ["binary_sensor.laundry_room_door"]
    assert updated_laundry[CONF_CONNECTED_ROOMS] == ["Garage", "Living Room"]
    assert updated_laundry[CONF_INACTIVITY_TIMEOUT] == 90
