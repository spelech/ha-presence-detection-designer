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
    sleep_mode_enabled: bool = False,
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
            sleep_mode_enabled=sleep_mode_enabled,
        )
    return ts, snaps


@pytest.mark.requirement("HMM-01", category="HMM", req_type="FailClosedGuardrail")
@pytest.mark.requirement("HMM-02", category="HMM", req_type="PositiveFeature")
def test_hmm01_battery_camera_pir_excluded_from_fast_pirs_and_spillover() -> None:
    """HMM-01: Battery camera PIRs (family_room_battery_cam_motion) are supporting-only and never inflate spillover."""
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: r for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    fast_ids = {p.entity_id for p in topo.room_fast_pirs["Family Room"]}
    supp_ids = {p.entity_id for p in topo.room_supporting_pirs["Family Room"]}

    assert "binary_sensor.family_room_battery_cam_motion" not in fast_ids
    assert "binary_sensor.family_room_battery_cam_motion" in supp_ids
    assert "binary_sensor.family_room_motion_occupancy" in fast_ids
    # Without the 94%-spillover Ring camera PIR, Family Room exposure is just 5%
    assert topo.room_spillover_exposure["Family Room"] < 0.10

    engine = HouseHMMEngine(topology=topo)
    engine.occupied["Kitchen"] = True
    engine.log_odds["Kitchen"] = 3.0
    states = {"binary_sensor.family_room_battery_cam_motion": "on"}
    _, snaps = _step_seconds(engine, states, 1000.0, 5)
    assert snaps["Family Room"].is_occupied is False


@pytest.mark.requirement("HMM-03", category="HMM", req_type="PositiveFeature")
@pytest.mark.requirement("HMM-04", category="HMM", req_type="PositiveFeature")
def test_hmm02_vacant_ekf_floor_and_fast_open_plan_pir_entry() -> None:
    """HMM-02: Vacant EKF negative drift floors at _L_PRIOR and open-plan primary PIR enters fast."""
    fp = load_golden_floorplan()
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
    fp = load_golden_floorplan()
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
    fp = load_golden_floorplan()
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
def test_hmm06_tier2_edge_vision_pir_semantics_pet_suppression_and_vlm_escalation() -> None:
    """HMM-06: Tapo cell_motion is ignored; person_detection uses PIR-like semantics & VLM escalation."""
    fp = load_golden_floorplan()
    # Attach Tapo person_detection + cell_motion_detection to Family Room (spills_into Kitchen)
    # and Master Bedroom / Storage Room (non-spilling)
    for cam in fp.get("cameras") or []:
        if cam.get("host_room") == "Family Room":
            cam["edge_vision_entities"] = [
                "binary_sensor.family_room_camera_person_detection",
                "binary_sensor.family_room_camera_cell_motion_detection",
            ]
        elif cam.get("host_room") == "Master Bedroom":
            cam["edge_vision_entities"] = [
                "binary_sensor.master_bedroom_person_detection",
                "binary_sensor.master_bedroom_cell_motion_detection",
            ]
        elif cam.get("host_room") == "Storage Room":
            cam["edge_vision_entities"] = ["binary_sensor.storage_area_camera_person_detection"]

    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    # 0) Raw pixel-change sensors (cell_motion_detection) are never bound to edge_vision
    for room in ("Family Room", "Master Bedroom"):
        bound_ids = {ev.entity_id for ev in topo.room_edge_vision[room]}
        assert not any("cell_motion" in eid for eid in bound_ids)
        assert any("person_detection" in eid for eid in bound_ids)

    engine = HouseHMMEngine(topology=topo)

    # 1) Tapo person_detection CANNOT solo-trigger a vacant room (spilling OR non-spilling)
    states = {
        "binary_sensor.family_room_camera_person_detection": "on",
        "binary_sensor.storage_area_camera_person_detection": "on",
    }
    ts, snaps = _step_seconds(engine, states, 5000.0, 5)
    assert snaps["Family Room"].is_occupied is False
    assert snaps["Family Room"].edge_vision_active is False
    assert snaps["Storage Room"].is_occupied is False
    assert snaps["Storage Room"].edge_vision_active is False

    # 2) No circular unlock: Tapo person_detection + uncorroborated cold PIR stays vacant & silent
    states = {
        "binary_sensor.family_room_camera_person_detection": "on",
        "binary_sensor.family_room_motion_occupancy": "on",
    }
    ts, snaps = _step_seconds(engine, states, ts, 3)
    assert snaps["Family Room"].is_occupied is False
    assert snaps["Family Room"].edge_vision_active is False

    # 3) With legitimate corroboration (active neighbor Kitchen), fresh PIR + Tapo enters & confirms
    ts, _ = _step_seconds(engine, {}, ts, 2)
    engine.occupied["Kitchen"] = True
    engine.log_odds["Kitchen"] = 2.5
    engine.last_fresh_trigger_ts["Kitchen"] = ts
    states = {
        "binary_sensor.family_room_camera_person_detection": "on",
        "binary_sensor.family_room_motion_occupancy": "on",
    }
    ts, snaps = _step_seconds(engine, states, ts, 2)
    assert snaps["Family Room"].is_occupied is True
    assert snaps["Family Room"].edge_vision_active is True
    assert snaps["Family Room"].entry_confirmed is True

    # 4) Tier-2 active while Tier-1 Frigate subzones stay clear in [20%, 80%) escalates VLM rapidly
    states["binary_sensor.family_room_motion_occupancy"] = "off"
    engine.log_odds["Family Room"] = 0.0  # 50% ambiguous
    ts, snaps = _step_seconds(engine, states, ts, 3)
    assert snaps["Family Room"].edge_vision_active is True
    assert snaps["Family Room"].llm_ambiguity_active is True
    assert snaps["Family Room"].vlm_escalation_reason == "tier2_disagrees_with_frigate"

    # 5) Frigate dog_occupancy suppresses Tapo person_detection AND protects Master Bathroom dead_end_hold
    engine2 = HouseHMMEngine(topology=topo)
    # Master Bathroom occupied in shower (dead-end hold)
    engine2.occupied["Master Bathroom"] = True
    engine2.log_odds["Master Bathroom"] = 2.5
    engine2.entered_at["Master Bathroom"] = 6000.0
    engine2.last_human_phys_ts["Master Bathroom"] = 6000.0
    dog_states = {
        "binary_sensor.master_bedroom_dog_occupancy": "on",
        "binary_sensor.master_bedroom_person_detection": "on",
        "binary_sensor.master_bedroom_motion_occupancy": "on",
    }
    ts2, snaps2 = _step_seconds(engine2, dog_states, 6000.0, 15)
    assert snaps2["Master Bedroom"].is_occupied is False
    assert snaps2["Master Bedroom"].edge_vision_active is False
    assert snaps2["Master Bathroom"].is_occupied is True
    assert "dead_end_hold" in snaps2["Master Bathroom"].active_drivers


@pytest.mark.requirement("HMM-11", category="HMM", req_type="PositiveFeature")
def test_hmm07_laundry_room_not_transit_holds_while_pir_latched_and_retriggers() -> None:
    """HMM-07: Laundry Room is not a 4s transit room; holds while PIR latched & accepts re-triggers."""
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    cfgs["Laundry Room"]["mode"] = "bounded"
    topo = HouseTopologyModel(fp, cfgs)

    assert "Laundry Room" not in topo.transit_rooms
    assert topo.room_role["Laundry Room"] == "standard"
    assert "Front Entry" in topo.transit_rooms
    assert "Upstairs Hallway & Stairs" in topo.transit_rooms

    # Explicit room_role override works
    cfgs_override = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    cfgs_override["Laundry Room"]["room_role"] = "transit"
    assert "Laundry Room" in HouseTopologyModel(fp, cfgs_override).transit_rooms

    engine = HouseHMMEngine(topology=topo)

    # 1) Walk into bounded Laundry Room (Ring PIR fires, no garage door open, no neighbor active)
    #    Must enter AND remain occupied for the full 15s while PIR is latched on (not clear in 4s).
    states = {"binary_sensor.laundry_room_ring_motion": "on"}
    ts, snaps = _step_seconds(engine, states, 7000.0, 15)
    assert snaps["Laundry Room"].is_occupied is True

    # 2) PIR turns off and room eventually clears after inactivity
    states["binary_sensor.laundry_room_ring_motion"] = "off"
    ts, snaps = _step_seconds(engine, states, ts, 90)
    assert snaps["Laundry Room"].is_occupied is False

    # 3) Person moves again in Laundry Room (no door open, no neighbor active) -> must re-trigger!
    states["binary_sensor.laundry_room_ring_motion"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 2)
    assert snaps["Laundry Room"].is_occupied is True

    # 4) Stuck-on PIR (>90s latch cap) does NOT hold Laundry Room indefinitely
    ts, snaps = _step_seconds(engine, states, ts, 160)
    assert snaps["Laundry Room"].is_occupied is False

    # 5) Transit rooms (Upstairs Hallway & Stairs) do NOT get pir_latched_hold
    engine_tr = HouseHMMEngine(topology=topo)
    engine_tr.occupied["Master Bedroom"] = True
    engine_tr.log_odds["Master Bedroom"] = 2.5
    engine_tr.last_fresh_trigger_ts["Master Bedroom"] = 8000.0
    tr_states = {"binary_sensor.upstairs_hallway_motion_occupancy": "on"}
    ts_tr, snaps_tr = _step_seconds(engine_tr, tr_states, 8000.0, 2)
    assert snaps_tr["Upstairs Hallway & Stairs"].is_occupied is True
    ts_tr, snaps_tr = _step_seconds(engine_tr, tr_states, ts_tr, 40)
    assert snaps_tr["Upstairs Hallway & Stairs"].is_occupied is False

    # 6) Front Entry retains both transit_rooms and exterior_entry_rooms; Tapo in trigger_entities never leaks to fast PIRs
    assert "Front Entry" in topo.transit_rooms
    assert "Front Entry" in topo.exterior_entry_rooms
    cfgs_leak = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    cfgs_leak["Master Bedroom"]["trigger_entities"] = list(
        cfgs_leak["Master Bedroom"].get("trigger_entities", [])
    ) + [
        "binary_sensor.master_bedroom_cell_motion_detection",
        "binary_sensor.master_bedroom_motion_alarm",
        "binary_sensor.master_bedroom_person_detection",
    ]
    topo_leak = HouseTopologyModel(fp, cfgs_leak)
    fast_ids = {p.entity_id for p in topo_leak.room_fast_pirs["Master Bedroom"]}
    assert "binary_sensor.master_bedroom_cell_motion_detection" not in fast_ids
    assert "binary_sensor.master_bedroom_motion_alarm" not in fast_ids
    assert "binary_sensor.master_bedroom_person_detection" not in fast_ids


@pytest.mark.requirement("HMM-06", category="HMM", req_type="PositiveFeature")
def test_hmm06_dead_end_walkby_latched_bleed_blocked_and_second_pulse_enters() -> None:
    """HMM-06 contract: a single latched walk-by bleed stays suppressed across its hardware
    cooldown (e.g. 15s), while a genuine second pulse after the 8s walk-by window enters cleanly
    without requiring EKF.
    """
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    # 1) Realistic 15s hardware-latched walk-by bleed while occupant walks into Master Bedroom
    engine_bleed = HouseHMMEngine(topology=topo)
    engine_bleed.occupied["Master Bedroom"] = True
    engine_bleed.log_odds["Master Bedroom"] = 3.0
    b_states = {"binary_sensor.upstairs_hallway_motion_occupancy": "on"}
    ts_b, snaps_b = _step_seconds(engine_bleed, b_states, 9000.0, 2)
    assert snaps_b["Upstairs Hallway & Stairs"].is_occupied is True

    # Guest Room PIR bleeds during walk-by and stays hardware-latched ON for 15s
    b_states["binary_sensor.guest_room_motion_occupancy"] = "on"
    b_states["binary_sensor.master_bedroom_walkway_person_occupancy"] = "on"
    for _ in range(15):
        ts_b, snaps_b = _step_seconds(engine_bleed, b_states, ts_b, 1)
        assert snaps_b["Guest Room"].is_occupied is False

    # 2) Second pulse escape hatch after >8s without new hallway motion (no EKF)
    engine_pulse = HouseHMMEngine(topology=topo)
    engine_pulse.occupied["Master Bedroom"] = True
    engine_pulse.log_odds["Master Bedroom"] = 3.0
    p_states = {"binary_sensor.upstairs_hallway_motion_occupancy": "on"}
    ts_p, _ = _step_seconds(engine_pulse, p_states, 9500.0, 2)
    p_states["binary_sensor.upstairs_hallway_motion_occupancy"] = "off"
    p_states["binary_sensor.guest_room_motion_occupancy"] = "on"
    ts_p, snaps_p = _step_seconds(engine_pulse, p_states, ts_p, 2)
    assert snaps_p["Guest Room"].is_occupied is False

    # First pulse clears; >8s elapses since hallway fresh trigger; second pulse enters on tick 1
    p_states["binary_sensor.guest_room_motion_occupancy"] = "off"
    ts_p, _ = _step_seconds(engine_pulse, p_states, ts_p, 7)
    p_states["binary_sensor.guest_room_motion_occupancy"] = "on"
    ts_p, snaps_p = _step_seconds(engine_pulse, p_states, ts_p, 1)
    assert snaps_p["Guest Room"].is_occupied is True
    assert snaps_p["Guest Room"].probability >= snaps_p["Guest Room"].recommended_lighting_threshold


@pytest.mark.requirement("HMM-04", category="HMM", req_type="PositiveFeature")
def test_hmm04_pir_entry_policy_governs_tick1_solo_rise() -> None:
    """HMM-04 + PR #60 PIREntryPolicy contract: SOLO_ALLOWED PIRs (including full-camera
    sleep rooms) cross theta_enter on tick 1, while CORROBORATION_REQUIRED PIRs do not solo-enter.
    """
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    # Full-camera sleep room (SOLO_ALLOWED) enters on tick 1 when PIR leads Frigate
    engine_sleep = HouseHMMEngine(topology=topo)
    _, snaps_sleep = _step_seconds(
        engine_sleep, {"binary_sensor.master_bedroom_motion_occupancy": "on"}, 10000.0, 1
    )
    assert snaps_sleep["Master Bedroom"].is_occupied is True

    # Full-camera standard room (CORROBORATION_REQUIRED) still cannot solo-enter on cold PIR
    engine_std = HouseHMMEngine(topology=topo)
    _, snaps_std = _step_seconds(
        engine_std, {"binary_sensor.living_room_motion_occupancy": "on"}, 10500.0, 1
    )
    assert snaps_std["Living Room"].is_occupied is False

    # Non-open-plan ADJACENT_SPILLOVER rooms (PR #60 spec) default to SOLO_ALLOWED
    engine_spill = HouseHMMEngine(topology=topo)
    _, snaps_bath = _step_seconds(
        engine_spill, {"binary_sensor.master_bathroom_motion_occupancy": "on"}, 11000.0, 1
    )
    assert snaps_bath["Master Bathroom"].camera_scope == "adjacent_spillover"
    assert snaps_bath["Master Bathroom"].is_open_plan is False
    assert snaps_bath["Master Bathroom"].is_occupied is True


@pytest.mark.requirement("HMM-08", category="HMM", req_type="PositiveFeature")
def test_hmm08_preexisting_neighbor_camera_does_not_fast_drain_tentative_entry() -> None:
    """HMM-08 multi-occupant contract: someone already sitting on an adjacent room's camera
    before a tentative entry must NOT trigger the -0.45/s contradiction drain on the new room.
    """
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)
    engine = HouseHMMEngine(topology=topo)

    # Person A is already seated on the Family Room couch before Person B enters Kitchen
    states = {"binary_sensor.family_room_couch_person_occupancy": "on"}
    ts, snaps = _step_seconds(engine, states, 12000.0, 10)
    assert snaps["Family Room"].is_occupied is True

    # Person B enters Kitchen (single PIR pulse -> tentative, entry_confirmed=False)
    states["binary_sensor.kitchen_motion_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 2)
    assert snaps["Kitchen"].is_occupied is True
    assert snaps["Kitchen"].entry_confirmed is False

    # Kitchen PIR resets while Person A remains stationary on Family Room couch;
    # Kitchen must NOT get slammed by -0.45/s contradiction drain within 8s.
    states["binary_sensor.kitchen_motion_occupancy"] = "off"
    ts, snaps = _step_seconds(engine, states, ts, 8)
    assert snaps["Kitchen"].is_occupied is True
    assert snaps["Kitchen"].fast_correction_clear is False

    # Positive path: a NEW camera rise in Family Room AFTER Kitchen's tentative entry
    # DOES trigger fast contradiction drain with fast_correction_clear=True.
    engine_new = HouseHMMEngine(topology=topo)
    n_states = {"binary_sensor.kitchen_motion_occupancy": "on"}
    ts_n, snaps_n = _step_seconds(engine_new, n_states, 13000.0, 2)
    assert snaps_n["Kitchen"].is_occupied is True
    assert snaps_n["Kitchen"].entry_confirmed is False

    n_states["binary_sensor.kitchen_motion_occupancy"] = "off"
    n_states["binary_sensor.family_room_couch_person_occupancy"] = "on"
    ts_n, snaps_n = _step_seconds(engine_new, n_states, ts_n, 8)
    assert snaps_n["Kitchen"].is_occupied is False
    assert snaps_n["Kitchen"].fast_correction_clear is True


@pytest.mark.requirement("HMM-12", category="HMM", req_type="PositiveFeature")
def test_hmm12_confirmed_camera_room_bridges_frigate_dropout_and_clears_fast_on_handoff() -> None:
    """HMM-12: Confirmed standard room bridges brief Frigate dropouts (~45-70s) without flapping,
    still clears within 90s when truly empty, and clears in <=10s on connected-room handoff.
    """
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    # 1) Confirmed camera entry in Office -> Frigate drops out -> holds past 35s, clears by 90s
    engine = HouseHMMEngine(topology=topo)
    states = {"binary_sensor.office_desk_person_occupancy": "on"}
    ts, snaps = _step_seconds(engine, states, 14000.0, 4)
    assert snaps["Office"].is_occupied is True
    assert snaps["Office"].entry_confirmed is True

    states["binary_sensor.office_desk_person_occupancy"] = "off"
    ts, snaps = _step_seconds(engine, states, ts, 35)
    assert snaps["Office"].is_occupied is True

    ts, snaps = _step_seconds(engine, states, ts, 55)
    assert snaps["Office"].is_occupied is False

    # 2) Real exit into connected Upstairs Hallway -> clears fast via handoff_drain (<= 15s)
    engine_exit = HouseHMMEngine(topology=topo)
    e_states = {"binary_sensor.office_desk_person_occupancy": "on"}
    ts_e, snaps_e = _step_seconds(engine_exit, e_states, 15000.0, 4)
    assert snaps_e["Office"].is_occupied is True

    # Walk from desk to doorway (5s), then enter Upstairs Hallway
    e_states["binary_sensor.office_desk_person_occupancy"] = "off"
    ts_e, snaps_e = _step_seconds(engine_exit, e_states, ts_e, 5)
    e_states["binary_sensor.upstairs_hallway_motion_occupancy"] = "on"
    ts_e, snaps_e = _step_seconds(engine_exit, e_states, ts_e, 10)
    assert snaps_e["Office"].is_occupied is False


@pytest.mark.requirement("HMM-12", category="HMM", req_type="PositiveFeature")
def test_hmm12_multi_pir_corroboration_confirms_kitchen_without_camera() -> None:
    """HMM-12: Two co-firing fast PIRs in Kitchen confirm occupancy without Family Room camera
    and hold while a PIR stays latched instead of fast-clearing.
    """
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    cfgs["Kitchen"]["trigger_entities"] = list(cfgs["Kitchen"].get("trigger_entities", [])) + [
        "binary_sensor.kitchen_prep_motion_occupancy"
    ]
    topo = HouseTopologyModel(fp, cfgs)
    engine = HouseHMMEngine(topology=topo)

    states = {
        "binary_sensor.kitchen_motion_occupancy": "on",
        "binary_sensor.kitchen_prep_motion_occupancy": "on",
    }
    ts, snaps = _step_seconds(engine, states, 16000.0, 3)
    assert snaps["Kitchen"].is_occupied is True
    assert snaps["Kitchen"].entry_confirmed is True

    # Even with camera clear, holding prep PIR keeps Kitchen occupied past fast-correction window
    states["binary_sensor.kitchen_motion_occupancy"] = "off"
    ts, snaps = _step_seconds(engine, states, ts, 20)
    assert snaps["Kitchen"].is_occupied is True
    assert snaps["Kitchen"].fast_correction_clear is False


@pytest.mark.requirement("HMM-12", category="HMM", req_type="PositiveFeature")
def test_hmm12_sleep_quiet_hold_persists_when_unrelated_camera_active() -> None:
    """HMM-12: Multi-person safety — an unrelated camera downstairs does not cancel
    Master Bedroom's sleep quiet_role_hold.
    """
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)
    engine = HouseHMMEngine(topology=topo)

    states = {"binary_sensor.master_bed_person_occupancy": "on"}
    ts, snaps = _step_seconds(engine, states, 17000.0, 5, sleep_mode_enabled=True)
    assert snaps["Master Bedroom"].is_occupied is True

    # Person A under covers; Person B walks into Family Room downstairs
    states["binary_sensor.master_bed_person_occupancy"] = "off"
    states["binary_sensor.family_room_couch_person_occupancy"] = "on"
    ts, snaps = _step_seconds(engine, states, ts, 45, sleep_mode_enabled=True)
    assert snaps["Master Bedroom"].is_occupied is True
    assert "quiet_role_hold" in snaps["Master Bedroom"].active_drivers


@pytest.mark.requirement("HMM-13", category="HMM", req_type="PositiveFeature")
def test_hmm13_sleep_room_acts_standard_when_sleep_mode_off_and_holds_when_on() -> None:
    """HMM-13: Sleep-role rooms behave as standard rooms during the day (sleep_mode_enabled=False)
    and tolerate unconfirmed single-PIR entries under blankets/darkness when sleep_mode_enabled=True.
    """
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    # 1) Daytime (sleep_mode_enabled=False): single unconfirmed PIR clears in ~25-35s like STANDARD
    day_engine = HouseHMMEngine(topology=topo)
    states_day = {"binary_sensor.master_bedroom_motion_occupancy": "on"}
    ts, snaps = _step_seconds(day_engine, states_day, 18000.0, 3, sleep_mode_enabled=False)
    assert snaps["Master Bedroom"].is_occupied is True
    states_day["binary_sensor.master_bedroom_motion_occupancy"] = "off"
    ts, snaps = _step_seconds(day_engine, states_day, ts, 35, sleep_mode_enabled=False)
    assert snaps["Master Bedroom"].is_occupied is False

    # 2) Night / Sleep Mode (sleep_mode_enabled=True): single PIR holds via SLEEP quiet decay
    night_engine = HouseHMMEngine(topology=topo)
    states_night = {"binary_sensor.master_bedroom_motion_occupancy": "on"}
    ts2, snaps2 = _step_seconds(night_engine, states_night, 19000.0, 3, sleep_mode_enabled=True)
    assert snaps2["Master Bedroom"].is_occupied is True
    states_night["binary_sensor.master_bedroom_motion_occupancy"] = "off"
    ts2, snaps2 = _step_seconds(night_engine, states_night, ts2, 45, sleep_mode_enabled=True)
    assert snaps2["Master Bedroom"].is_occupied is True
    assert "quiet_role_hold" in snaps2["Master Bedroom"].active_drivers


@pytest.mark.requirement("HMM-13", category="HMM", req_type="PositiveFeature")
def test_hmm13_sleep_schedule_and_switch_gating() -> None:
    """HMM-13: Sleep schedule window (including overnight wrap) and HouseSleepModeSwitch gating."""
    from datetime import datetime
    from unittest.mock import AsyncMock, MagicMock
    from zoneinfo import ZoneInfo

    from custom_components.presence_detection_designer.api.pdd_service_control import (
        async_set_sleep_mode,
    )
    from custom_components.presence_detection_designer.const import DATA_STORE, DOMAIN
    from custom_components.presence_detection_designer.engine.room_roles import (
        is_in_sleep_schedule,
        is_sleep_mode_active,
        normalize_hhmm,
    )
    from custom_components.presence_detection_designer.switch import HouseSleepModeSwitch

    tz = ZoneInfo("America/Chicago")
    assert normalize_hhmm("7:5", "07:00") == "07:05"
    assert normalize_hhmm("invalid", "22:00") == "22:00"

    t_2300 = datetime(2026, 12, 22, 23, 0, tzinfo=tz).timestamp()
    t_0630 = datetime(2026, 12, 23, 6, 30, tzinfo=tz).timestamp()
    t_1400 = datetime(2026, 12, 23, 14, 0, tzinfo=tz).timestamp()

    assert is_in_sleep_schedule(t_2300, "22:00", "07:00", tz=tz) is True
    assert is_in_sleep_schedule(t_0630, "22:00", "07:00", tz=tz) is True
    assert is_in_sleep_schedule(t_1400, "22:00", "07:00", tz=tz) is False
    assert is_in_sleep_schedule(t_2300, "22:00", "22:00", tz=tz) is False

    # Disabled by default during daytime
    gs = {
        "sleep_mode_enabled": False,
        "sleep_schedule_enabled": True,
        "sleep_schedule_start": "22:00",
        "sleep_schedule_end": "07:00",
    }
    assert is_sleep_mode_active(gs, now_ts=t_1400, tz=tz) is False
    assert is_sleep_mode_active(gs, now_ts=t_2300, tz=tz) is True

    # Manual override activates during the day
    gs["sleep_mode_enabled"] = True
    assert is_sleep_mode_active(gs, now_ts=t_1400, tz=tz) is True

    # Switch + service control wiring
    import asyncio

    store = MagicMock()
    store.async_update_global_settings = AsyncMock(
        side_effect=lambda upd: {**gs, **upd}
    )
    tracker = MagicMock()
    tracker.hass = MagicMock()
    tracker.hass.config = MagicMock(time_zone="America/Chicago")
    tracker.hass.data = {DOMAIN: {DATA_STORE: store}}
    tracker._global_settings = MagicMock(return_value=gs)

    sw = HouseSleepModeSwitch(tracker)
    assert sw.is_on is True
    assert sw.unique_id.endswith("house_sleep_mode")

    res = asyncio.run(async_set_sleep_mode(tracker.hass, store, enabled=False))
    assert res["status"] == "ok"
    assert res["sleep_mode_enabled"] is False
    store.async_update_global_settings.assert_awaited_once_with({"sleep_mode_enabled": False})
