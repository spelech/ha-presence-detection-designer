"""Requirement-traceable tests for HMM-01 through HMM-05 (Coupled Continuous-Time Log-Odds HMM)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from custom_components.presence_detection_designer.engine.hmm_engine import HouseHMMEngine
from custom_components.presence_detection_designer.engine.hmm_topology import (
    _L_PRIOR,
    HouseTopologyModel,
)
from custom_components.presence_detection_designer.spatial.floorplan_presets import (
    get_default_floorplan,
)
from tests.golden.floorplan_snapshot import HOUSE_ROOM_CONFIGS, load_golden_floorplan
from tests.harness.virtual_ha import VirtualHAHarness


def _step_seconds(
    engine: HouseHMMEngine,
    states: dict[str, str],
    start_ts: float,
    seconds: int,
    *,
    ekf_tracks: dict[str, dict[str, Any]] | None = None,
    auto_latched_entities: dict[str, set[str]] | None = None,
) -> tuple[float, dict[str, Any]]:
    ts = start_ts
    snaps: dict[str, Any] = {}
    for _ in range(seconds):
        ts += 1.0
        snaps = engine.step(
            now_ts=ts,
            state_getter=lambda eid: states.get(eid, "off"),
            ekf_tracks=ekf_tracks,
            auto_latched_entities=auto_latched_entities,
        )
    return ts, snaps


@pytest.mark.requirement("HMM-01", category="HMM", req_type="FailClosedGuardrail")
@pytest.mark.requirement("HMM-02", category="HMM", req_type="PositiveFeature")
def test_hmm01_battery_camera_pir_excluded_from_fast_pirs_and_spillover() -> None:
    """HMM-01: Battery camera PIRs (family_room_ring_motion) are supporting-only and never inflate spillover."""
    fp = get_default_floorplan()
    cfgs = {r["room_name"]: r for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    fast_ids = {p.entity_id for p in topo.room_fast_pirs["Family Room"]}
    supp_ids = {p.entity_id for p in topo.room_supporting_pirs["Family Room"]}

    assert "binary_sensor.family_room_ring_motion" not in fast_ids
    assert "binary_sensor.family_room_ring_motion" in supp_ids
    assert "binary_sensor.family_room_motion_occupancy" in fast_ids
    # Without the 94%-spillover Ring camera PIR, Family Room exposure is just 5%
    assert topo.room_spillover_exposure["Family Room"] < 0.10

    engine = HouseHMMEngine(topology=topo)
    engine.occupied["Kitchen"] = True
    engine.log_odds["Kitchen"] = 3.0
    states = {"binary_sensor.family_room_ring_motion": "on"}
    _, snaps = _step_seconds(engine, states, 1000.0, 5)
    assert snaps["Family Room"].is_occupied is False


@pytest.mark.requirement("HMM-03", category="HMM", req_type="PositiveFeature")
@pytest.mark.requirement("HMM-04", category="HMM", req_type="PositiveFeature")
def test_hmm02_vacant_ekf_floor_and_fast_open_plan_pir_entry() -> None:
    """HMM-02: Vacant EKF negative drift floors at _L_PRIOR and open-plan primary PIR enters fast."""
    fp = get_default_floorplan()
    cfgs = {r["room_name"]: r for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)
    engine = HouseHMMEngine(topology=topo)

    # Phone upstairs in Master Bedroom for 2 minutes must not bury vacant Kitchen/Family Room at -4.8
    ekf_upstairs = {
        "resident_a": {
            "floor": "upstairs",
            "room_probabilities": {"Master Bedroom": 0.95},
            "sigma_x_ft": 3.0,
            "sigma_y_ft": 3.0,
            "active_proxy_count": 2,
        }
    }
    ts, snaps = _step_seconds(engine, {}, 2000.0, 120, ekf_tracks=ekf_upstairs)
    assert engine.log_odds["Kitchen"] >= _L_PRIOR - 1e-4
    assert engine.log_odds["Family Room"] >= _L_PRIOR - 1e-4

    # Occupy Family Room (camera), then walk into Kitchen -> fast Kitchen PIR enters on tick 1
    states = {"binary_sensor.family_room_couch_person_occupancy": "on"}
    ts, snaps = _step_seconds(engine, states, ts, 2, ekf_tracks=ekf_upstairs)
    assert snaps["Family Room"].is_occupied is True

    states["binary_sensor.kitchen_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 1, ekf_tracks=ekf_upstairs)
    assert snaps["Kitchen"].is_occupied is True
    assert snaps["Kitchen"].probability >= snaps["Kitchen"].recommended_lighting_threshold


@pytest.mark.requirement("HMM-05", category="HMM", req_type="PositiveFeature")
@pytest.mark.requirement("HMM-06", category="HMM", req_type="FailClosedGuardrail")
def test_hmm03_dead_end_blocks_hallway_walkby_and_allows_genuine_entry() -> None:
    """HMM-03: Dead-end Guest Room suppresses hallway walk-by bleed but allows genuine entry."""
    fp = get_default_floorplan()
    cfgs = {r["room_name"]: r for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)
    engine = HouseHMMEngine(topology=topo)

    assert topo.room_is_dead_end["Guest Room"] is True
    assert topo.room_has_high_value_sensor["Guest Room"] is False
    assert "Upstairs Hallway & Stairs" in topo.pir_spillover.get(
        "binary_sensor.guest_room_motion_occupancy", {}
    )

    # 1) Walk down Upstairs Hallway past Guest Room -> hallway triggers, then Guest Room PIR bleeds
    states = {"binary_sensor.upstairs_hallway_motion_occupancy": "on"}
    engine.occupied["Master Bedroom"] = True
    engine.log_odds["Master Bedroom"] = 3.0
    ts, snaps = _step_seconds(engine, states, 3000.0, 2)
    assert snaps["Upstairs Hallway & Stairs"].is_occupied is True

    states["binary_sensor.guest_room_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 2)
    assert snaps["Guest Room"].is_occupied is False

    # 2) Genuine entry: phone EKF moves into Guest Room -> Guest Room occupies cleanly
    states["binary_sensor.guest_room_motion_occupancy"] = "off"
    states["binary_sensor.upstairs_hallway_motion_occupancy"] = "off"
    ts, _ = _step_seconds(engine, states, ts, 15)
    assert engine.occupied["Upstairs Hallway & Stairs"] is False

    ekf_guest = {
        "resident_a": {
            "floor": "upstairs",
            "room_probabilities": {"Guest Room": 0.70},
            "sigma_x_ft": 3.5,
            "sigma_y_ft": 3.5,
            "active_proxy_count": 2,
        }
    }
    states["binary_sensor.guest_room_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 1, ekf_tracks=ekf_guest)
    assert snaps["Guest Room"].is_occupied is True


@pytest.mark.requirement("HMM-07", category="HMM", req_type="FailClosedGuardrail")
def test_hmm04_automation_latched_light_cannot_sustain_occupancy() -> None:
    """HMM-04: Automation-turned-on lights in sustaining_conditions never hold HMM occupancy."""
    fp = get_default_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    cfgs["Guest Room"]["sustaining_conditions"] = [
        {"entity_id": "light.guest_room_nightstands", "operator": "equals", "state": "on"}
    ]
    topo = HouseTopologyModel(fp, cfgs)
    engine = HouseHMMEngine(topology=topo)

    # Occupy Guest Room with manual light off first
    engine.occupied["Guest Room"] = True
    engine.log_odds["Guest Room"] = 1.5
    engine.entered_at["Guest Room"] = 4000.0
    engine.last_human_phys_ts["Guest Room"] = 4000.0

    # Automation turns on the nightstand light -> must NOT sustain occupancy
    states = {"light.guest_room_nightstands": "on"}
    ts, snaps = _step_seconds(
        engine,
        states,
        4000.0,
        2,
        auto_latched_entities={"Guest Room": {"light.guest_room_nightstands"}},
    )
    assert snaps["Guest Room"].sustaining_active is False
    assert "sustain:light.guest_room_nightstands" not in snaps["Guest Room"].active_drivers

    # Manual turn-on (not in auto_latched_entities) -> DOES sustain occupancy
    ts, snaps = _step_seconds(engine, states, ts, 2, auto_latched_entities={})
    assert snaps["Guest Room"].sustaining_active is True
    assert "sustain:light.guest_room_nightstands" in snaps["Guest Room"].active_drivers


@pytest.mark.requirement("HMM-08", category="HMM", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_hmm05_tentative_entry_fast_self_correction_and_entity_attributes(
    tmp_path: Path,
) -> None:
    """HMM-05: Unconfirmed single-PIR entry clears rapidly and flags fast_correction_clear (25s)."""
    fp = load_golden_floorplan()
    with VirtualHAHarness(storage_dir=tmp_path, start_ts=1795650000.0) as harness:
        await harness.async_add_rooms(HOUSE_ROOM_CONFIGS, floorplan=fp)
        harness.advance(1.0)

        # Occupy Kitchen via camera, then fire a single unconfirmed Family Room PIR blip
        harness.set_state("binary_sensor.kitchen_island_person_occupancy", "on")
        harness.advance(1.0)
        harness.advance(1.0)
        assert harness.binary_sensors["Kitchen"].is_on is True

        harness.set_state("binary_sensor.family_room_motion_occupancy", "on")
        harness.advance(1.0)
        fr_bin = harness.binary_sensors["Family Room"]
        assert fr_bin.is_on is True
        assert fr_bin.extra_state_attributes["entry_confirmed"] is False
        assert fr_bin.extra_state_attributes["fast_correction_clear"] is False

        # PIR clears, Family Room camera stays clear, Kitchen camera stays active -> rapid self-correction
        harness.set_state("binary_sensor.family_room_motion_occupancy", "off")
        for _ in range(12):
            harness.advance(1.0)
            if not fr_bin.is_on:
                break

        assert fr_bin.is_on is False
        attrs = fr_bin.extra_state_attributes
        assert attrs["entry_confirmed"] is False
        assert attrs["fast_correction_clear"] is True
        assert attrs["recommended_off_delay_sec"] == 25

        # Confirmed entry (camera person in Family Room) clears normally without fast_correction_clear
        harness.set_state("binary_sensor.kitchen_island_person_occupancy", "off")
        harness.set_state("binary_sensor.family_room_couch_person_occupancy", "on")
        harness.advance(1.0)
        harness.advance(1.0)
        assert fr_bin.is_on is True
        assert fr_bin.extra_state_attributes["entry_confirmed"] is True
        assert fr_bin.extra_state_attributes["fast_correction_clear"] is False
        assert fr_bin.extra_state_attributes["recommended_off_delay_sec"] is None


@pytest.mark.requirement("HMM-09", category="HMM", req_type="PositiveFeature")
@pytest.mark.requirement("HMM-10", category="HMM", req_type="PositiveFeature")
def test_hmm06_tier2_edge_vision_corroboration_spillover_guard_and_vlm_escalation() -> None:
    """HMM-06: Tier-2 Tapo edge vision guards spillover, confirms tentative entries, and escalates VLM."""
    fp = get_default_floorplan()
    # Attach Tapo person detection to Family Room (spills_into Kitchen/Front Entry)
    # and Storage Room (spills_into == [])
    for cam in fp.get("cameras") or []:
        if cam.get("host_room") == "Family Room":
            cam["edge_vision_entities"] = ["binary_sensor.family_room_camera_person_detection"]
        elif cam.get("host_room") == "Storage Room":
            cam["edge_vision_entities"] = ["binary_sensor.storage_area_camera_person_detection"]

    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)
    engine = HouseHMMEngine(topology=topo)

    # 1) Spilling whole-frame Tapo camera in Family Room CANNOT solo-trigger a vacant room
    states = {"binary_sensor.family_room_camera_person_detection": "on"}
    ts, snaps = _step_seconds(engine, states, 5000.0, 5)
    assert snaps["Family Room"].is_occupied is False
    assert snaps["Family Room"].edge_vision_active is False

    # 2) With local PIR active, Tier-2 Tapo corroborates & confirms Family Room entry
    states["binary_sensor.family_room_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 2)
    assert snaps["Family Room"].is_occupied is True
    assert snaps["Family Room"].edge_vision_active is True
    assert snaps["Family Room"].entry_confirmed is True

    # 3) Tier-2 active while Tier-1 Frigate subzones stay clear in [20%, 80%) escalates VLM rapidly
    states["binary_sensor.family_room_motion_occupancy"] = "off"
    engine.log_odds["Family Room"] = 0.0  # 50% ambiguous
    ts, snaps = _step_seconds(engine, states, ts, 3)
    assert snaps["Family Room"].edge_vision_active is True
    assert snaps["Family Room"].llm_ambiguity_active is True
    assert snaps["Family Room"].vlm_escalation_reason == "tier2_disagrees_with_frigate"

    # 4) Dedicated non-spilling Tapo camera (Storage Room) CAN boost & occupy without PIR
    states = {"binary_sensor.storage_area_camera_person_detection": "on"}
    ts, snaps = _step_seconds(engine, states, ts, 4)
    assert snaps["Storage Room"].edge_vision_active is True
    assert snaps["Storage Room"].is_occupied is True
