"""Coupled Continuous-Time Log-Odds HMM / Dynamic Bayesian Network Inference Engine.

Production implementation of the winning Candidate B (`B_Coupled_HMM_ref_04`) architecture
validated in the 5-candidate / 325-config / 15,840-timeline Golden Optimization Sprawl.

Key properties:
- 1 Hz continuous-time log-odds state evolution L_r(t) in [-4.8, 4.6] per room.
- Physical sensor conditioning: shade settling gate, pet exclusion, raycast PIR spillover
  attenuation, exponential PIR latch decay, clear-camera negative space, and bounded seals.
- Supporting-only 2D+Floor EKF continuous drift with GUARD-02 cap (BLE never solo-triggers).
- Schmitt hysteresis output control (theta_enter=0.60, theta_clear=0.50, min-dwell >= 3s).
- Calibrated probability P_r(t) = sigmoid(L_r(t)) + normalized semantic threshold bands
  (20% / 40% / 50% / 60% / 70% / 80%) and Tier-2 Edge Vision (Tapo) corroboration & VLM escalation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

from ..spatial.spatial_topology import compile_floorplan_topology, compute_pir_spillover_matrix
from .room_roles import (
    CameraCoverageScope,
    PIREntryPolicy,
    RoomRole,
    RoomRoleProfile,
    resolve_room_role_profile,
)
from .sensor_reliability import (
    BATTERY_CAMERA_PIR_ENTITIES,
    ECOBEE_MOTION_ENTITIES,
    ECOBEE_OCCUPANCY_ENTITIES,
    classify_sensor_reliability,
    is_camera_entity,
)

_PIXEL_MOTION_TOKENS: tuple[str, ...] = ("cell_motion", "motion_alarm")


def _is_pixel_motion_entity(entity_id: str) -> bool:
    """Return True for raw camera pixel-diff sensors (e.g., Tapo cell_motion_detection)."""
    low = entity_id.lower()
    return any(tok in low for tok in _PIXEL_MOTION_TOKENS)


_L_MIN = -4.8
_L_MAX = 4.6
_L_PRIOR = -2.44235  # logit(0.08)

# Normalized semantic probability & EKF threshold bands
THETA_ENTER_DEFAULT = 0.60  # 60%: standard occupancy entry
THETA_CLEAR_DEFAULT = 0.50  # 50%: standard occupancy clear
HYSTERESIS_GAP_DEFAULT = 0.10  # 10%: enter - clear hysteresis gap

CONFIDENCE_LOW = 0.20  # 20%: low confidence floor
CONFIDENCE_AMBIGUOUS_LOW = 0.40  # 40%: lower bound of ambiguity band
CONFIDENCE_OCCUPIED = 0.60  # 60%: occupied confidence tier (matches theta_enter)
CONFIDENCE_HIGH = 0.80  # 80%: high confidence tier

LIGHTING_THRESHOLD_MODERATE_SPILL = 0.70  # 70%: non-open-plan >= 8% spillover
LIGHTING_THRESHOLD_HIGH_SPILL = 0.80  # 80%: non-open-plan >= 20% spillover

EKF_WEAK_THRESHOLD = 0.20  # 20%: weak EKF corroboration / pet guard / handoff
EKF_CONFIRMED_THRESHOLD = 0.50  # 50%: room confirmed (entry_confirmed, walk-by bypass, shade)
EKF_LOCKED_THRESHOLD = 0.70  # 70%: stationary sleep/desk hold lock

# Production Coupled Log-Odds HMM hyperparameters with normalized 60% / 50% hysteresis
DEFAULT_HMM_PARAMS: dict[str, float] = {
    "base_exit_hazard": 0.01886,
    "transit_hazard_mult": 3.53188,
    "sustain_hazard_mult": 0.03021,
    "cam_subzone_llr": 2.71150,
    "cam_clear_decay": 0.12399,
    "pir_rise_llr": 1.71109,
    "pir_latch_tau_sec": 12.26053,
    "spillover_discount": 0.52703,
    "handoff_drain_rate": 0.84380,
    "ekf_support_gain": 0.27203,
    "max_ekf_hold_sec": 1800.0,
    "max_ekf_sleep_hold_sec": 28800.0,
    "theta_enter": THETA_ENTER_DEFAULT,
    "hysteresis_gap": HYSTERESIS_GAP_DEFAULT,
}


def _sigmoid(x: float) -> float:
    if x >= 25.0:
        return 1.0
    if x <= -25.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def _logit(p: float) -> float:
    pc = max(1e-4, min(1.0 - 1e-4, p))
    return math.log(pc / (1.0 - pc))


def _eval_condition(
    raw_state: str | None,
    op: str,
    target: str,
    entity_id: str = "",
) -> bool:
    if raw_state is None:
        return False
    raw_s = str(raw_state).strip()
    raw_low = raw_s.lower()
    if raw_low in ("unavailable", "unknown"):
        return False
    tgt_s = str(target).strip()
    tgt_low = tgt_s.lower()
    if op == "equals":
        # LG webOS / HDMI displays report "on" (never "playing") when displaying an HDMI source.
        if entity_id.startswith("media_player.") and tgt_low == "playing":
            return raw_low in ("playing", "on")
        return raw_low == tgt_low
    if op == "not_equals":
        return raw_low != tgt_low
    if op == "in":
        candidates = [p.strip().lower() for p in tgt_s.split(",") if p.strip()]
        return raw_low in candidates
    if op == "greater_than":
        try:
            return float(raw_s) > float(tgt_s)
        except (TypeError, ValueError):
            return False
    if op == "less_than":
        try:
            return float(raw_s) < float(tgt_s)
        except (TypeError, ValueError):
            return False
    return False


def _classify_confidence_tier(prob: float) -> str:
    if prob >= CONFIDENCE_HIGH:
        return "high_confidence"
    if prob >= CONFIDENCE_OCCUPIED:
        return "occupied"
    if prob >= CONFIDENCE_AMBIGUOUS_LOW:
        return "ambiguous"
    if prob >= CONFIDENCE_LOW:
        return "low"
    return "vacant"


@dataclass(frozen=True)
class SubZoneBinding:
    """Tier-1 interior vision: Frigate camera person sub-zone bound to a room."""

    entity_id: str
    room: str
    camera_id: str
    floor: str
    is_sunlit: bool = False
    is_whole_frame: bool = False


@dataclass(frozen=True)
class EdgeVisionBinding:
    """Tier-2 edge vision: whole-frame on-camera detection (e.g. Tapo person/motion)."""

    entity_id: str
    room: str
    camera_id: str
    floor: str
    has_spillover: bool = False
    is_person_detector: bool = True


@dataclass(frozen=True)
class PIRBinding:
    """Fast PIR motion sensor bound to a host room."""

    entity_id: str
    host_room: str
    floor: str
    is_pet_immune: bool = False
    model_preset: str = ""
    entry_policy: PIREntryPolicy = PIREntryPolicy.CORROBORATION_REQUIRED
    can_hold_when_camera_clear: bool = False
    explicit_entry_policy: bool = False


@dataclass(frozen=True)
class RoomBeliefSnapshot:
    """Immutable per-room output of the Coupled Log-Odds HMM at one timestamp."""

    room_name: str
    probability: float
    probability_pct: float
    log_odds: float
    is_occupied: bool
    theta_enter: float
    theta_clear: float
    confidence_tier: str
    spillover_exposure: float
    recommended_lighting_threshold: float
    llm_ambiguity_active: bool
    ambiguity_dwell_sec: float
    sustaining_active: bool
    bounded_sealed: bool
    ekf_room_prob: float
    active_drivers: tuple[str, ...] = ()
    last_human_phys_age_sec: float = 999999.0
    num_doorways: int = 0
    is_dead_end: bool = False
    has_high_value_sensor: bool = True
    entry_confirmed: bool = False
    fast_correction_clear: bool = False
    recommended_off_delay_sec: int | None = None
    edge_vision_active: bool = False
    vlm_escalation_reason: str | None = None
    room_role: str = "standard"
    camera_scope: str = "none"
    is_open_plan: bool = False


class HouseTopologyModel:
    """Precomputed floorplan sensor bindings, room graph, coverage, and PIR spillover matrix."""

    def __init__(
        self,
        floorplan: dict[str, Any],
        room_configs: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.floorplan = floorplan
        self.room_configs: dict[str, dict[str, Any]] = {
            str(k): dict(v) for k, v in (room_configs or {}).items()
        }

        fp_rooms = [
            str(r["name"])
            for r in (floorplan.get("rooms") or [])
            if isinstance(r, dict) and r.get("name")
        ]
        # Track union of floorplan rooms and configured rooms (preserving order)
        ordered: list[str] = list(dict.fromkeys([*fp_rooms, *self.room_configs.keys()]))
        self.tracked_rooms: tuple[str, ...] = tuple(ordered)
        self.tracked_set: frozenset[str] = frozenset(self.tracked_rooms)

        self.room_floor: dict[str, str] = {}
        fp_room_boxes: dict[str, dict[str, Any]] = {}
        for r_box in floorplan.get("rooms") or []:
            if isinstance(r_box, dict) and r_box.get("name"):
                rname = str(r_box["name"])
                self.room_floor[rname] = str(r_box.get("floor", "main"))
                fp_room_boxes[rname] = r_box
        for r in self.tracked_rooms:
            self.room_floor.setdefault(r, "main")

        # Graph adjacency and open-passage components from room configs & floorplan
        adj: dict[str, set[str]] = {r: set() for r in self.tracked_rooms}
        open_adj: dict[str, set[str]] = {r: set() for r in self.tracked_rooms}
        for r, cfg in self.room_configs.items():
            for dst in cfg.get("connected_rooms") or []:
                dst_s = str(dst)
                if dst_s in self.tracked_set and dst_s != r:
                    adj[r].add(dst_s)
                    adj[dst_s].add(r)
        for conn in floorplan.get("connections") or []:
            if not isinstance(conn, dict):
                continue
            a = str(conn.get("from_room") or conn.get("from") or "")
            b = str(conn.get("to_room") or conn.get("to") or "")
            if a in self.tracked_set and b in self.tracked_set and a != b:
                adj[a].add(b)
                adj[b].add(a)
                if str(conn.get("type") or "").strip().lower() == "open_passage":
                    open_adj[a].add(b)
                    open_adj[b].add(a)
        for rname, r_box in fp_room_boxes.items():
            for ew in r_box.get("entryways") or []:
                if not isinstance(ew, dict):
                    continue
                target = str(ew.get("target_room") or "")
                if target in self.tracked_set and target != rname:
                    adj[rname].add(target)
                    adj[target].add(rname)
                    if str(ew.get("type") or "").strip().lower() == "open_passage":
                        open_adj[rname].add(target)
                        open_adj[target].add(rname)

        self.connected_rooms: dict[str, tuple[str, ...]] = {
            r: tuple(sorted(adj[r])) for r in self.tracked_rooms
        }

        # Derive connected open-plan groups strictly from open_passage floorplan edges
        self.open_plan_groups: dict[str, frozenset[str]] = {}
        visited_open: set[str] = set()
        for r in self.tracked_rooms:
            if r in visited_open:
                continue
            if not open_adj[r]:
                self.open_plan_groups[r] = frozenset()
                visited_open.add(r)
                continue
            comp: set[str] = set()
            stack = [r]
            while stack:
                cur = stack.pop()
                if cur in comp:
                    continue
                comp.add(cur)
                for nb in open_adj[cur]:
                    if nb not in comp:
                        stack.append(nb)
            frozen_comp = frozenset(comp)
            for member in comp:
                self.open_plan_groups[member] = frozen_comp
                visited_open.add(member)
        self.open_plan_rooms: frozenset[str] = frozenset(
            r for r, grp in self.open_plan_groups.items() if len(grp) >= 2
        )
        self.is_open_plan: dict[str, bool] = {
            r: r in self.open_plan_rooms for r in self.tracked_rooms
        }

        self.room_num_doorways: dict[str, int] = {}
        for r in self.tracked_rooms:
            cfg = self.room_configs.get(r, {})
            raw_nd = cfg.get("num_doorways")
            if raw_nd is not None:
                try:
                    self.room_num_doorways[r] = max(0, int(raw_nd))
                except (TypeError, ValueError):
                    self.room_num_doorways[r] = len(self.connected_rooms[r])
            else:
                self.room_num_doorways[r] = len(self.connected_rooms[r])
        self.room_is_dead_end: dict[str, bool] = {
            r: self.room_num_doorways[r] == 1 for r in self.tracked_rooms
        }

        self.is_bounded_room: dict[str, bool] = {}
        self.room_role: dict[str, str] = {}
        self.room_role_profiles: dict[str, RoomRoleProfile] = {}
        for r in self.tracked_rooms:
            cfg = self.room_configs.get(r, {})
            r_box = fp_room_boxes.get(r, {})
            mode_val = str(cfg.get("mode", "auto")).lower()
            if mode_val == "bounded":
                self.is_bounded_room[r] = True
            elif mode_val == "open":
                self.is_bounded_room[r] = False
            else:
                self.is_bounded_room[r] = bool(cfg.get("boundary_entities"))

            explicit_role = (
                str(cfg.get("room_role") or r_box.get("room_role") or "").strip().lower()
            )
            if not explicit_role and (
                str(r_box.get("room_type") or "").strip().lower() == "transit"
                or bool(r_box.get("is_transit"))
            ):
                explicit_role = RoomRole.TRANSIT.value
            profile = resolve_room_role_profile(
                explicit_role or RoomRole.STANDARD.value,
                cfg.get("role_overrides"),
            )
            self.room_role[r] = profile.role.value
            self.room_role_profiles[r] = profile

        self.transit_rooms: frozenset[str] = frozenset(
            r for r, role in self.room_role.items() if role == RoomRole.TRANSIT.value
        )
        self.sleep_rooms: frozenset[str] = frozenset(
            r for r, role in self.room_role.items() if role == RoomRole.SLEEP.value
        )
        self.bath_rooms: frozenset[str] = frozenset(
            r for r, role in self.room_role.items() if role == RoomRole.BATH.value
        )
        self.exterior_entry_rooms: frozenset[str] = frozenset(
            r
            for r in self.tracked_rooms
            if self.room_role_profiles[r].exterior_entry_door_boost
            or bool(self.room_configs.get(r, {}).get("is_exterior_entry"))
        )

        compiled = compile_floorplan_topology(floorplan)
        self.room_coverage: dict[str, dict[str, Any]] = compiled.get("room_coverage", {})
        self.pir_spillover: dict[str, dict[str, float]] = compute_pir_spillover_matrix(
            floorplan, min_overlap_pct=5.0
        )

        # Index cameras, Tier-1 Frigate sub-zones, and Tier-2 edge vision (Tapo/ONVIF)
        self.room_has_dedicated_camera: dict[str, bool] = {r: False for r in self.tracked_rooms}
        self.room_camera_subzones: dict[str, list[SubZoneBinding]] = {
            r: [] for r in self.tracked_rooms
        }
        self.room_edge_vision: dict[str, list[EdgeVisionBinding]] = {
            r: [] for r in self.tracked_rooms
        }
        seen_cam_eids: dict[str, set[str]] = {r: set() for r in self.tracked_rooms}
        seen_edge_eids: dict[str, set[str]] = {r: set() for r in self.tracked_rooms}

        # Collect per-room sunlit subzones, pet entities, and shade entities from config/floorplan
        room_sunlit_eids: dict[str, set[str]] = {
            r: {str(e) for e in (self.room_configs.get(r, {}).get("sunlit_subzones") or []) if e}
            for r in self.tracked_rooms
        }
        room_shade_sets: dict[str, list[str]] = {r: [] for r in self.tracked_rooms}
        room_dog_sets: dict[str, list[str]] = {r: [] for r in self.tracked_rooms}
        for r in self.tracked_rooms:
            cfg = self.room_configs.get(r, {})
            r_box = fp_room_boxes.get(r, {})
            for eid in list(cfg.get("shade_entities") or []) + list(
                r_box.get("shade_entities") or []
            ):
                eid_s = str(eid).strip()
                if eid_s and eid_s not in room_shade_sets[r]:
                    room_shade_sets[r].append(eid_s)
            for eid in list(cfg.get("pet_entities") or []) + list(r_box.get("pet_entities") or []):
                eid_s = str(eid).strip()
                if eid_s and eid_s not in room_dog_sets[r]:
                    room_dog_sets[r].append(eid_s)

        for cam in floorplan.get("cameras") or []:
            if not isinstance(cam, dict):
                continue
            cam_id = str(cam.get("id", ""))
            host = str(cam.get("host_room", ""))
            fl = str(cam.get("floor", "main"))
            cam_has_spill = bool(cam.get("spills_into") or [])
            if host in self.room_has_dedicated_camera:
                self.room_has_dedicated_camera[host] = True

            for ev_raw in list(cam.get("edge_vision_entities") or []) + list(
                cam.get("detection_entities") or []
            ):
                ev_eid = str(ev_raw).strip()
                if (
                    not ev_eid
                    or host not in self.tracked_set
                    or ev_eid in seen_edge_eids[host]
                    or _is_pixel_motion_entity(ev_eid)
                ):
                    continue
                low_ev = ev_eid.lower()
                if not ("person" in low_ev or "people" in low_ev):
                    continue
                self.room_edge_vision[host].append(
                    EdgeVisionBinding(
                        entity_id=ev_eid,
                        room=host,
                        camera_id=cam_id,
                        floor=fl,
                        has_spillover=cam_has_spill,
                        is_person_detector=True,
                    )
                )
                seen_edge_eids[host].add(ev_eid)

            for sz in cam.get("sub_zones") or []:
                if not isinstance(sz, dict):
                    continue
                eid = str(sz.get("entity_id", ""))
                sz_room = str(sz.get("room") or host)
                if not eid or sz_room not in self.tracked_set:
                    continue
                spec = SubZoneBinding(
                    entity_id=eid,
                    room=sz_room,
                    camera_id=cam_id,
                    floor=fl,
                    is_sunlit=(
                        bool(sz.get("is_sunlit"))
                        or eid in room_sunlit_eids.get(sz_room, ())
                        or bool(room_shade_sets.get(sz_room))
                    ),
                    is_whole_frame=False,
                )
                self.room_camera_subzones[sz_room].append(spec)
                seen_cam_eids[sz_room].add(eid)

        # Include camera triggers & Tier-2 edge vision declared in room configs
        for r, cfg in self.room_configs.items():
            if r not in self.tracked_set:
                continue
            for ev_raw in cfg.get("edge_vision_entities") or []:
                ev_eid = str(ev_raw).strip()
                if not ev_eid or ev_eid in seen_edge_eids[r] or _is_pixel_motion_entity(ev_eid):
                    continue
                low_ev = ev_eid.lower()
                if not ("person" in low_ev or "people" in low_ev):
                    continue
                self.room_edge_vision[r].append(
                    EdgeVisionBinding(
                        entity_id=ev_eid,
                        room=r,
                        camera_id=ev_eid,
                        floor=self.room_floor.get(r, "main"),
                        has_spillover=bool(self.room_coverage.get(r, {}).get("spillover_cameras")),
                        is_person_detector=True,
                    )
                )
                seen_edge_eids[r].add(ev_eid)
            for eid in cfg.get("trigger_entities") or []:
                eid_s = str(eid)
                if not eid_s or eid_s in seen_cam_eids[r] or eid_s in seen_edge_eids[r]:
                    continue
                low_eid = eid_s.lower()
                if _is_pixel_motion_entity(eid_s):
                    continue
                if any(tok in low_eid for tok in ("person_detection", "people_detection")):
                    self.room_edge_vision[r].append(
                        EdgeVisionBinding(
                            entity_id=eid_s,
                            room=r,
                            camera_id=eid_s,
                            floor=self.room_floor.get(r, "main"),
                            has_spillover=bool(
                                self.room_coverage.get(r, {}).get("spillover_cameras")
                            ),
                            is_person_detector=True,
                        )
                    )
                    seen_edge_eids[r].add(eid_s)
                    continue
                if is_camera_entity(eid_s):
                    spec = SubZoneBinding(
                        entity_id=eid_s,
                        room=r,
                        camera_id=eid_s,
                        floor=self.room_floor.get(r, "main"),
                        is_sunlit=(
                            eid_s in room_sunlit_eids.get(r, ()) or bool(room_shade_sets.get(r))
                        ),
                        is_whole_frame=False,
                    )
                    self.room_camera_subzones[r].append(spec)
                    seen_cam_eids[r].add(eid_s)

        # Index fast PIRs, supporting PIRs (battery camera / slow PIRs per HMM-01),
        # Ecobee sensors, door contacts, sustaining conditions, dogs, shades
        self.room_fast_pirs: dict[str, list[PIRBinding]] = {r: [] for r in self.tracked_rooms}
        self.room_supporting_pirs: dict[str, list[PIRBinding]] = {r: [] for r in self.tracked_rooms}
        self.room_door_contacts: dict[str, list[str]] = {r: [] for r in self.tracked_rooms}
        self.door_connected_rooms: dict[str, tuple[str, ...]] = {}
        self.room_ecobee_motion: dict[str, list[str]] = {r: [] for r in self.tracked_rooms}
        self.room_ecobee_occupancy: dict[str, list[str]] = {r: [] for r in self.tracked_rooms}

        for sen in floorplan.get("sensors") or []:
            if not isinstance(sen, dict):
                continue
            eid = str(sen.get("entity_id", ""))
            if not eid:
                continue
            stype = str(sen.get("sensor_type", "pir_motion"))
            host = str(sen.get("host_room", ""))
            fl = str(sen.get("floor", "main"))
            if stype == "door_contact":
                if eid.startswith("binary_sensor.") and host in self.room_door_contacts:
                    if eid not in self.room_door_contacts[host]:
                        self.room_door_contacts[host].append(eid)
                continue
            if stype == "pet_detector":
                if host in room_dog_sets and eid not in room_dog_sets[host]:
                    room_dog_sets[host].append(eid)
                continue
            if stype == "shade_cover":
                if host in room_shade_sets and eid not in room_shade_sets[host]:
                    room_shade_sets[host].append(eid)
                continue
            preset = str(sen.get("model_preset") or "")
            prof = classify_sensor_reliability(
                eid,
                model_preset=preset or None,
                floorplan=floorplan,
            )
            if eid in ECOBEE_MOTION_ENTITIES or prof.category == "ecobee_motion":
                if host in self.room_ecobee_motion and eid not in self.room_ecobee_motion[host]:
                    self.room_ecobee_motion[host].append(eid)
                    occ_eid = eid.replace("_motion", "_occupancy")
                    if occ_eid != eid and (
                        occ_eid in ECOBEE_OCCUPANCY_ENTITIES or "ecobee" in occ_eid.lower()
                    ):
                        self.room_ecobee_occupancy[host].append(occ_eid)
                continue
            if eid in ECOBEE_OCCUPANCY_ENTITIES or prof.category == "ecobee_occupancy":
                if (
                    host in self.room_ecobee_occupancy
                    and eid not in self.room_ecobee_occupancy[host]
                ):
                    self.room_ecobee_occupancy[host].append(eid)
                continue
            raw_policy = str(sen.get("entry_policy") or "").strip().lower()
            explicit_pol = raw_policy in (
                PIREntryPolicy.SOLO_ALLOWED.value,
                PIREntryPolicy.CORROBORATION_REQUIRED.value,
            )
            pspec = PIRBinding(
                entity_id=eid,
                host_room=host,
                floor=fl,
                is_pet_immune=(preset == "ring_alarm_pir_gen2" or bool(sen.get("pet_immune"))),
                model_preset=preset,
                entry_policy=(
                    PIREntryPolicy(raw_policy)
                    if explicit_pol
                    else PIREntryPolicy.CORROBORATION_REQUIRED
                ),
                explicit_entry_policy=explicit_pol,
            )
            # HMM-01: Battery camera PIRs and slow PIRs (cooldown > 60s) are supporting-only
            # and must never enter room_fast_pirs or inflate room_spillover_exposure.
            is_supporting_only_pir = (
                eid in BATTERY_CAMERA_PIR_ENTITIES
                or preset == "ring_stick_up_cam_gen3"
                or prof.is_slow
            )
            if is_supporting_only_pir:
                if host in self.room_supporting_pirs:
                    self.room_supporting_pirs[host].append(pspec)
            elif host in self.room_fast_pirs:
                self.room_fast_pirs[host].append(pspec)

        # Boundary entities, custom PIR triggers, and Ecobee observations declared in room configs
        seen_pir_eids: dict[str, set[str]] = {
            r: {p.entity_id for p in pirs} | {p.entity_id for p in self.room_supporting_pirs[r]}
            for r, pirs in self.room_fast_pirs.items()
        }
        for r, cfg in self.room_configs.items():
            if r not in self.tracked_set:
                continue
            for eid in cfg.get("trigger_entities") or []:
                eid_s = str(eid)
                if (
                    not eid_s
                    or eid_s in seen_cam_eids[r]
                    or eid_s in seen_edge_eids[r]
                    or eid_s in seen_pir_eids[r]
                    or _is_pixel_motion_entity(eid_s)
                    or eid_s in ECOBEE_MOTION_ENTITIES
                    or eid_s in BATTERY_CAMERA_PIR_ENTITIES
                ):
                    continue
                prof = classify_sensor_reliability(eid_s, floorplan=floorplan)
                if prof.is_human_exclusive and not prof.is_slow:
                    self.room_fast_pirs[r].append(
                        PIRBinding(
                            entity_id=eid_s,
                            host_room=r,
                            floor=self.room_floor.get(r, "main"),
                            is_pet_immune=False,
                            model_preset="",
                        )
                    )
                    seen_pir_eids[r].add(eid_s)
            for beid in cfg.get("boundary_entities") or []:
                beid_s = str(beid)
                if beid_s.startswith(("binary_sensor.", "cover.")):
                    self.door_connected_rooms[beid_s] = tuple(
                        sorted(set(self.door_connected_rooms.get(beid_s, ())) | {r})
                    )
                    if beid_s not in self.room_door_contacts[r]:
                        self.room_door_contacts[r].append(beid_s)
            for obs in cfg.get("bayesian_observations") or []:
                if not isinstance(obs, dict):
                    continue
                oeid = str(obs.get("entity_id", ""))
                oprof = classify_sensor_reliability(oeid, floorplan=floorplan)
                if (
                    oeid in ECOBEE_MOTION_ENTITIES or oprof.category == "ecobee_motion"
                ) and oeid not in self.room_ecobee_motion[r]:
                    self.room_ecobee_motion[r].append(oeid)
                if (
                    oeid in ECOBEE_OCCUPANCY_ENTITIES or oprof.category == "ecobee_occupancy"
                ) and oeid not in self.room_ecobee_occupancy[r]:
                    self.room_ecobee_occupancy[r].append(oeid)

        self.room_sustaining: dict[str, tuple[dict[str, Any], ...]] = {
            r: tuple(self.room_configs.get(r, {}).get("sustaining_conditions") or ())
            for r in self.tracked_rooms
        }
        self.room_dog_entities: dict[str, tuple[str, ...]] = {
            r: tuple(room_dog_sets[r]) for r in self.tracked_rooms
        }
        self.room_shade_entities: dict[str, tuple[str, ...]] = {
            r: tuple(room_shade_sets[r]) for r in self.tracked_rooms
        }

        # Derive camera coverage scope strictly from floorplan geometry & camera placement
        self.room_camera_scope: dict[str, CameraCoverageScope] = {}
        self.room_has_high_value_sensor: dict[str, bool] = {}
        for r in self.tracked_rooms:
            has_sz = bool(self.room_camera_subzones[r])
            has_ded = self.room_has_dedicated_camera.get(r, False)
            cov = float(self.room_coverage.get(r, {}).get("max_coverage_pct", 0.0))
            if not has_sz:
                self.room_camera_scope[r] = CameraCoverageScope.NONE
                self.room_has_high_value_sensor[r] = False
            elif has_ded:
                if r in self.room_coverage and cov < 60.0:
                    self.room_camera_scope[r] = CameraCoverageScope.PARTIAL
                else:
                    self.room_camera_scope[r] = CameraCoverageScope.FULL_ROOM
                self.room_has_high_value_sensor[r] = True
            else:
                self.room_camera_scope[r] = CameraCoverageScope.ADJACENT_SPILLOVER
                self.room_has_high_value_sensor[r] = (
                    (cov >= 60.0) if r in self.room_coverage else True
                )

        # Resolve per-PIR capability flags from camera coverage scope and room role profile
        for r in self.tracked_rooms:
            prof = self.room_role_profiles[r]
            scope = self.room_camera_scope[r]
            can_hold = prof.pir_latched_hold_ignores_clear_cam or (
                scope != CameraCoverageScope.FULL_ROOM
            )
            default_solo = (
                prof.pir_self_entry_when_quiet
                or (
                    scope == CameraCoverageScope.NONE
                    and (
                        self.is_bounded_room.get(r, False)
                        or not self.room_is_dead_end.get(r, False)
                    )
                )
                or (
                    scope == CameraCoverageScope.ADJACENT_SPILLOVER
                    and self.is_open_plan.get(r, False)
                )
                or scope == CameraCoverageScope.PARTIAL
            )
            resolved_pirs: list[PIRBinding] = []
            for pir in self.room_fast_pirs[r]:
                pol = (
                    pir.entry_policy
                    if pir.explicit_entry_policy
                    else (
                        PIREntryPolicy.SOLO_ALLOWED
                        if default_solo
                        else PIREntryPolicy.CORROBORATION_REQUIRED
                    )
                )
                resolved_pirs.append(
                    replace(
                        pir,
                        entry_policy=pol,
                        can_hold_when_camera_clear=can_hold,
                    )
                )
            self.room_fast_pirs[r] = resolved_pirs

        # Per-room spillover exposure for automation confidence recommendations
        self.room_spillover_exposure: dict[str, float] = {r: 0.0 for r in self.tracked_rooms}
        for r in self.tracked_rooms:
            max_exp = 0.0
            for pir in self.room_fast_pirs[r]:
                for frac in self.pir_spillover.get(pir.entity_id, {}).values():
                    max_exp = max(max_exp, float(frac))
            self.room_spillover_exposure[r] = round(max_exp, 3)

        # Collect all watched entity IDs so edge tracking stays fast and bounded
        watched: set[str] = set()
        for r in self.tracked_rooms:
            for sz in self.room_camera_subzones[r]:
                watched.add(sz.entity_id)
            for ev in self.room_edge_vision[r]:
                watched.add(ev.entity_id)
            for pir in self.room_fast_pirs[r]:
                watched.add(pir.entity_id)
            watched.update(self.room_door_contacts[r])
            watched.update(self.room_ecobee_motion[r])
            watched.update(self.room_ecobee_occupancy[r])
            watched.update(self.room_dog_entities[r])
            watched.update(self.room_shade_entities[r])
            for cond in self.room_sustaining[r]:
                if cond.get("entity_id"):
                    watched.add(str(cond["entity_id"]))
        self.watched_entities: tuple[str, ...] = tuple(sorted(watched))


def _is_live_ekf_track(tr: Any) -> bool:
    """Return True if an EKF track dict has a valid floor and live BLE proxy backing."""
    if not isinstance(tr, dict) or not tr.get("floor"):
        return False
    # Serialized EKF tracks always report active_proxy_count; 0 means no live BLE proxy sees it.
    if "active_proxy_count" in tr and int(tr.get("active_proxy_count") or 0) <= 0:
        return False
    return True


def extract_ekf_room_probs(
    topology: HouseTopologyModel,
    ekf_tracks: dict[str, dict[str, Any]] | None,
) -> tuple[bool, dict[str, tuple[float, float]]]:
    """Extract (initialized, {room: (p_ekf, conf_factor)}) from HouseEKFManager tracks."""
    rooms = topology.tracked_rooms
    if not isinstance(ekf_tracks, dict) or not ekf_tracks:
        return False, {r: (0.0, 0.0) for r in rooms}
    best_tr = next(
        (tr for tr in ekf_tracks.values() if _is_live_ekf_track(tr)),
        None,
    )
    if best_tr is None:
        return False, {r: (0.0, 0.0) for r in rooms}
    sigma = max(
        float(best_tr.get("sigma_x_ft", 10.0) or 10.0),
        float(best_tr.get("sigma_y_ft", 10.0) or 10.0),
    )
    conf = max(0.15, min(1.0, 1.0 / (1.0 + max(0.0, sigma - 3.0) / 6.0)))
    tr_floor = str(best_tr.get("floor", ""))
    rprobs = best_tr.get("room_probabilities") or {}
    out = {
        r: (float(rprobs.get(r, 0.0)), conf)
        if topology.room_floor.get(r) == tr_floor
        else (0.0, conf)
        for r in rooms
    }
    return True, out


def build_room_belief_snapshot(
    topo: HouseTopologyModel,
    room: str,
    *,
    prob: float,
    log_odds: float,
    is_occupied: bool,
    theta_enter: float,
    theta_clear: float,
    ambiguity_dwell_sec: float,
    sustaining_active: bool,
    bounded_sealed: bool,
    ekf_room_prob: float,
    active_drivers: list[str],
    phys_age: float,
    entry_confirmed: bool = False,
    fast_correction_clear: bool = False,
    edge_vision_active: bool = False,
    vlm_escalation_reason: str | None = None,
) -> RoomBeliefSnapshot:
    """Build an immutable RoomBeliefSnapshot with lighting threshold recommendations."""
    spill_exp = topo.room_spillover_exposure.get(room, 0.0)
    cfg_thresh = topo.room_configs.get(room, {}).get("lighting_confidence_threshold")
    if cfg_thresh is not None:
        rec_thresh = float(cfg_thresh)
    elif topo.is_open_plan.get(room, False):
        # HMM-03: Open-plan rooms use fast entry + HMM-05 fast self-correction instead of
        # blocking fast PIR entries behind inflated spillover lighting thresholds.
        rec_thresh = theta_enter
    elif spill_exp >= 0.20:
        rec_thresh = max(theta_enter, LIGHTING_THRESHOLD_HIGH_SPILL)
    elif spill_exp >= 0.08:
        rec_thresh = max(theta_enter, LIGHTING_THRESHOLD_MODERATE_SPILL)
    else:
        rec_thresh = theta_enter
    rec_off_delay = 25 if (not is_occupied and fast_correction_clear) else None
    return RoomBeliefSnapshot(
        room_name=room,
        probability=round(prob, 5),
        probability_pct=round(prob * 100.0, 1),
        log_odds=round(log_odds, 4),
        is_occupied=bool(is_occupied),
        theta_enter=round(theta_enter, 4),
        theta_clear=round(theta_clear, 4),
        confidence_tier=_classify_confidence_tier(prob),
        spillover_exposure=spill_exp,
        recommended_lighting_threshold=round(rec_thresh, 4),
        llm_ambiguity_active=bool(ambiguity_dwell_sec >= 5.0),
        ambiguity_dwell_sec=round(ambiguity_dwell_sec, 1),
        sustaining_active=bool(sustaining_active),
        bounded_sealed=bool(bounded_sealed),
        ekf_room_prob=round(ekf_room_prob, 4),
        active_drivers=tuple(dict.fromkeys(active_drivers)),
        last_human_phys_age_sec=round(phys_age, 1),
        num_doorways=topo.room_num_doorways.get(room, 0),
        is_dead_end=topo.room_is_dead_end.get(room, False),
        has_high_value_sensor=topo.room_has_high_value_sensor.get(room, True),
        entry_confirmed=bool(entry_confirmed),
        fast_correction_clear=bool(fast_correction_clear),
        recommended_off_delay_sec=rec_off_delay,
        edge_vision_active=bool(edge_vision_active),
        vlm_escalation_reason=vlm_escalation_reason,
        room_role=topo.room_role.get(room, RoomRole.STANDARD.value),
        camera_scope=str(topo.room_camera_scope.get(room, CameraCoverageScope.NONE)),
        is_open_plan=bool(topo.is_open_plan.get(room, False)),
    )
