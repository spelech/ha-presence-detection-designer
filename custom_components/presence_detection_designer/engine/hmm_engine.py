"""Coupled Continuous-Time Log-Odds HMM / Dynamic Bayesian Network Inference Engine."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .hmm_topology import (
    _L_MAX,
    _L_MIN,
    _L_PRIOR,
    CONFIDENCE_AMBIGUOUS_LOW,
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    DEFAULT_HMM_PARAMS,
    EKF_CONFIRMED_THRESHOLD,
    EKF_LOCKED_THRESHOLD,
    EKF_WEAK_THRESHOLD,
    EdgeVisionBinding,
    HouseTopologyModel,
    PIRBinding,
    RoomBeliefSnapshot,
    SubZoneBinding,
    _eval_condition,
    _logit,
    _sigmoid,
    build_room_belief_snapshot,
    extract_ekf_room_probs,
)
from .room_roles import (
    ROOM_ROLE_PROFILES,
    CameraCoverageScope,
    PIREntryPolicy,
    RoomRole,
    RoomRoleProfile,
)

__all__ = [
    "CameraCoverageScope",
    "DEFAULT_HMM_PARAMS",
    "EdgeVisionBinding",
    "HouseHMMEngine",
    "HouseTopologyModel",
    "PIRBinding",
    "PIREntryPolicy",
    "RoomBeliefSnapshot",
    "RoomRole",
    "RoomRoleProfile",
    "SubZoneBinding",
]


@dataclass
class HouseHMMEngine:
    """House-wide 1 Hz Coupled Continuous-Time Log-Odds HMM inference engine."""

    topology: HouseTopologyModel
    params: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_HMM_PARAMS))

    log_odds: dict[str, float] = field(init=False)
    occupied: dict[str, bool] = field(init=False)
    entered_at: dict[str, float] = field(init=False)
    last_human_phys_ts: dict[str, float] = field(init=False)
    cam_active_ever: dict[str, bool] = field(init=False)
    last_fresh_trigger_ts: dict[str, float] = field(init=False)
    ambiguity_dwell_sec: dict[str, float] = field(init=False)
    entry_confirmed: dict[str, bool] = field(init=False)
    fast_correction_clear: dict[str, bool] = field(init=False)

    _prev_states: dict[str, str] = field(default_factory=dict, init=False)
    _last_rise_ts: dict[str, float] = field(default_factory=dict, init=False)
    _last_dog_ts: dict[str, float] = field(default_factory=dict, init=False)
    _last_shade_move_ts: dict[str, float] = field(default_factory=dict, init=False)
    _last_door_open_ts: dict[str, float] = field(default_factory=dict, init=False)
    _last_decay_ts: float | None = field(default=None, init=False)
    _applied_sec_bucket: dict[tuple[str, str], int] = field(default_factory=dict, init=False)
    _snapshots: dict[str, RoomBeliefSnapshot] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        merged = dict(DEFAULT_HMM_PARAMS)
        merged.update(self.params or {})
        self.params = merged
        rooms = self.topology.tracked_rooms
        self.log_odds = {r: _L_PRIOR for r in rooms}
        self.occupied = {r: False for r in rooms}
        self.entered_at = {r: -1e9 for r in rooms}
        self.last_human_phys_ts = {r: -1e9 for r in rooms}
        self.cam_active_ever = {r: False for r in rooms}
        self.last_fresh_trigger_ts = {r: -1e9 for r in rooms}
        self.ambiguity_dwell_sec = {r: 0.0 for r in rooms}
        self.entry_confirmed = {r: False for r in rooms}
        self.fast_correction_clear = {r: False for r in rooms}

    def get_snapshot(self, room_name: str) -> RoomBeliefSnapshot | None:
        """Return latest belief snapshot for a room."""
        return self._snapshots.get(room_name)

    def export_state(self, now_ts: float | None = None) -> dict[str, Any]:
        """Serialize live per-room HMM belief state for persistence across reloads/reboots."""
        ts = float(now_ts if now_ts is not None else time.time())
        rooms_payload: dict[str, dict[str, Any]] = {}
        for r in self.topology.tracked_rooms:
            rooms_payload[r] = {
                "log_odds": round(float(self.log_odds.get(r, _L_PRIOR)), 5),
                "occupied": bool(self.occupied.get(r, False)),
                "entered_at": float(self.entered_at.get(r, -1e9)),
                "last_human_phys_ts": float(self.last_human_phys_ts.get(r, -1e9)),
                "cam_active_ever": bool(self.cam_active_ever.get(r, False)),
                "last_fresh_trigger_ts": float(self.last_fresh_trigger_ts.get(r, -1e9)),
                "ambiguity_dwell_sec": float(self.ambiguity_dwell_sec.get(r, 0.0)),
                "entry_confirmed": bool(self.entry_confirmed.get(r, False)),
                "fast_correction_clear": bool(self.fast_correction_clear.get(r, False)),
            }
        return {"saved_at": ts, "rooms": rooms_payload}

    def rebuild_snapshots(self, now_ts: float | None = None) -> dict[str, RoomBeliefSnapshot]:
        """Rebuild cached RoomBeliefSnapshots from current in-memory belief vectors."""
        now = float(now_ts if now_ts is not None else time.time())
        theta_enter = float(self.params["theta_enter"])
        theta_clear = max(
            0.25, min(theta_enter - 0.06, theta_enter - float(self.params["hysteresis_gap"]))
        )
        rebuilt: dict[str, RoomBeliefSnapshot] = {}
        for r in self.topology.tracked_rooms:
            lo = float(self.log_odds.get(r, _L_PRIOR))
            prob = _sigmoid(lo)
            phys_ts = float(self.last_human_phys_ts.get(r, -1e9))
            phys_age = max(0.0, now - phys_ts) if phys_ts > 0.0 else 1e9
            rebuilt[r] = build_room_belief_snapshot(
                self.topology,
                r,
                prob=prob,
                log_odds=lo,
                is_occupied=bool(self.occupied.get(r, False)),
                theta_enter=theta_enter,
                theta_clear=theta_clear,
                ambiguity_dwell_sec=float(self.ambiguity_dwell_sec.get(r, 0.0)),
                sustaining_active=False,
                bounded_sealed=False,
                ekf_room_prob=0.0,
                active_drivers=["restored_state"] if self.occupied.get(r, False) else [],
                phys_age=phys_age,
                entry_confirmed=bool(self.entry_confirmed.get(r, False)),
                fast_correction_clear=bool(self.fast_correction_clear.get(r, False)),
                edge_vision_active=False,
                vlm_escalation_reason=None,
            )
        self._snapshots = rebuilt
        return rebuilt

    def restore_state(
        self,
        payload: dict[str, Any] | None,
        *,
        now_ts: float | None = None,
        max_age_sec: float = 3600.0,
    ) -> int:
        """Restore persisted per-room HMM state if snapshot is fresh; returns restored room count."""
        if not isinstance(payload, dict):
            return 0
        raw_rooms = payload.get("rooms")
        if not isinstance(raw_rooms, dict):
            return 0
        now = float(now_ts if now_ts is not None else time.time())
        try:
            saved_at = float(payload.get("saved_at", 0.0))
        except (TypeError, ValueError):
            return 0
        if not math.isfinite(saved_at):
            return 0
        age = now - saved_at
        if saved_at <= 0.0 or age < -300.0 or age > float(max_age_sec):
            return 0

        def _safe_float(val: Any, default: float) -> float:
            try:
                f = float(val)
            except (TypeError, ValueError):
                return default
            return f if math.isfinite(f) else default

        restored = 0
        for r in self.topology.tracked_rooms:
            r_data = raw_rooms.get(r)
            if not isinstance(r_data, dict):
                continue
            lo = _safe_float(r_data.get("log_odds", _L_PRIOR), _L_PRIOR)
            self.log_odds[r] = max(_L_MIN, min(_L_MAX, lo))
            self.occupied[r] = bool(r_data.get("occupied", False))
            self.entered_at[r] = _safe_float(r_data.get("entered_at", -1e9), -1e9)
            self.last_human_phys_ts[r] = _safe_float(r_data.get("last_human_phys_ts", -1e9), -1e9)
            self.cam_active_ever[r] = bool(r_data.get("cam_active_ever", False))
            self.last_fresh_trigger_ts[r] = _safe_float(
                r_data.get("last_fresh_trigger_ts", -1e9), -1e9
            )
            self.ambiguity_dwell_sec[r] = max(
                0.0, _safe_float(r_data.get("ambiguity_dwell_sec", 0.0), 0.0)
            )
            self.entry_confirmed[r] = bool(r_data.get("entry_confirmed", False))
            self.fast_correction_clear[r] = bool(r_data.get("fast_correction_clear", False))
            restored += 1

        if restored > 0:
            self._last_decay_ts = now
            self.rebuild_snapshots(now_ts=now)
        return restored

    def _rise_age(self, eid: str, now_ts: float) -> float:
        rt = self._last_rise_ts.get(eid)
        return 999999.0 if rt is None else max(0.0, now_ts - rt)

    def _is_pet_active(
        self,
        room: str,
        now_ts: float,
        window_sec: float = 18.0,
        *,
        pir_entity_id: str | None = None,
    ) -> bool:
        dt = self._last_dog_ts.get(room)
        if dt is not None and (now_ts - dt) <= window_sec:
            return True
        if pir_entity_id:
            for sp_room in self.topology.pir_spillover.get(pir_entity_id, ()):
                sdt = self._last_dog_ts.get(sp_room)
                if sdt is not None and (now_ts - sdt) <= window_sec:
                    return True
        return False

    def _is_open_plan_group_pet_active(
        self,
        room: str | None,
        now_ts: float,
        window_sec: float = 18.0,
    ) -> bool:
        group = (
            self.topology.open_plan_groups.get(room, frozenset())
            if room is not None
            else self.topology.open_plan_rooms
        )
        for r in group:
            if self._is_pet_active(r, now_ts, window_sec=window_sec):
                return True
        return False

    def _is_shade_settling(self, room: str, now_ts: float, window_sec: float = 180.0) -> bool:
        st = self._last_shade_move_ts.get(room)
        return st is not None and (now_ts - st) <= window_sec

    def _is_door_opened_recently(self, room: str, now_ts: float, after_ts: float) -> bool:
        dt = self._last_door_open_ts.get(room)
        return dt is not None and after_ts <= dt <= now_ts

    def _is_camera_clear(self, room: str, states: dict[str, str]) -> bool:
        if not self.topology.room_has_dedicated_camera.get(room, False):
            return False
        for sz in self.topology.room_camera_subzones.get(room, ()):
            if states.get(sz.entity_id) == "on":
                return False
        return True

    def _effective_profile(self, room: str, sleep_mode_enabled: bool) -> RoomRoleProfile:
        """Return the active RoomRoleProfile for `room`, gating SLEEP behind `sleep_mode_enabled`."""
        profile = self.topology.room_role_profiles[room]
        if profile.role == RoomRole.SLEEP and not sleep_mode_enabled:
            return ROOM_ROLE_PROFILES[RoomRole.STANDARD]
        return profile

    def step(
        self,
        *,
        now_ts: float,
        state_getter: Callable[[str], str | None],
        ekf_tracks: dict[str, dict[str, Any]] | None = None,
        guest_mode_enabled: bool = False,
        sleep_mode_enabled: bool = False,
        cam_rejected_rooms: set[str] | None = None,
        auto_latched_entities: dict[str, set[str]] | None = None,
        light_change_ts_by_room: dict[str, float] | None = None,
        light_off_ts_by_room: dict[str, float] | None = None,
        light_change_settle_sec: float = 10.0,
    ) -> dict[str, RoomBeliefSnapshot]:
        """Advance house-wide HMM belief state and return updated per-room snapshots.

        Safe to call both on 1 Hz ticks and on mid-second state-change events:
        - Continuous-time decay, clear-camera drain, and EKF drift run once per >=0.95s step.
        - Newly risen camera/PIR/door edges are applied immediately (at most once per second
          bucket) so fast PIR/camera triggers incur zero latency.
        """
        topo = self.topology
        rooms = topo.tracked_rooms
        p = self.params
        sec_bucket = int(math.floor(now_ts))
        rejected = cam_rejected_rooms or set()

        # 0) Sample current watched entity states & update edge clocks
        states: dict[str, str] = {}
        for eid in topo.watched_entities:
            raw = state_getter(eid)
            val = str(raw).strip().lower() if raw is not None else "off"
            states[eid] = val
            prev = self._prev_states.get(eid)
            if val in ("on", "open", "opening") and prev not in ("on", "open", "opening"):
                self._last_rise_ts[eid] = now_ts
        self._prev_states = states

        for r in rooms:
            for deid in topo.room_dog_entities[r]:
                if states.get(deid) == "on":
                    self._last_dog_ts[r] = now_ts
            for seid in topo.room_shade_entities[r]:
                if states.get(seid) in ("moving", "opening", "closing"):
                    self._last_shade_move_ts[r] = now_ts
            for d_eid in topo.room_door_contacts[r]:
                if states.get(d_eid) in ("on", "open", "opening"):
                    self._last_door_open_ts[r] = now_ts

        # Determine whether to advance the atomic 1 Hz coupled predict+update+decay step.
        # Mid-second event arrivals (dt < 0.95s) capture edge clocks above without mutating
        # log_odds out-of-phase with continuous-time decay, preventing un-decayed phantom latches.
        if self._last_decay_ts is None:
            dt = 1.0
            self._last_decay_ts = now_ts
        else:
            raw_dt = now_ts - self._last_decay_ts
            if raw_dt < 0.95:
                return dict(self._snapshots)
            dt = min(5.0, max(1.0, round(raw_dt)))
            self._last_decay_ts = now_ts

        theta_enter = float(p["theta_enter"])
        theta_clear = max(0.25, min(theta_enter - 0.06, theta_enter - float(p["hysteresis_gap"])))
        l_support_cap = _logit(max(0.30, theta_enter - 0.12))

        base_hazard = float(p["base_exit_hazard"])
        transit_mult = float(p["transit_hazard_mult"])
        sustain_mult = float(p["sustain_hazard_mult"])
        cam_llr = float(p["cam_subzone_llr"])
        clear_decay = float(p["cam_clear_decay"])
        pir_llr = float(p["pir_rise_llr"])
        pir_tau = max(1.0, float(p["pir_latch_tau_sec"]))
        spill_disc = float(p["spillover_discount"])
        handoff_drain = float(p["handoff_drain_rate"])
        ekf_gain = float(p["ekf_support_gain"])

        ekf_init, ekf_probs = extract_ekf_room_probs(
            self.topology, None if guest_mode_enabled else ekf_tracks
        )

        fresh_human_room: dict[str, bool] = {r: False for r in rooms}
        cam_active_room: dict[str, bool] = {r: False for r in rooms}
        edge_vision_active_room: dict[str, bool] = {r: False for r in rooms}
        pir_active_room: dict[str, bool] = {r: False for r in rooms}
        sustained_room: dict[str, bool] = {r: False for r in rooms}
        bounded_sealed: dict[str, bool] = {r: False for r in rooms}
        active_drivers: dict[str, list[str]] = {r: [] for r in rooms}

        auto_latched = auto_latched_entities or {}
        for r in rooms:
            sust = False
            room_auto = auto_latched.get(r, ())
            for cond in topo.room_sustaining.get(r, ()):
                eid = str(cond.get("entity_id", ""))
                # HMM-04: Automation-latched actuators cannot sustain occupancy.
                if eid and eid in room_auto:
                    continue
                op = str(cond.get("operator", "equals"))
                target = str(cond.get("state", ""))
                if _eval_condition(state_getter(eid), op, target, entity_id=eid):
                    sust = True
                    active_drivers[r].append(f"sustain:{eid}")
                    break
            if (
                topo.is_bounded_room[r]
                and self.occupied[r]
                and self.cam_active_ever[r]
                and ekf_init
            ):
                nb_fresh_other = any(
                    (now_ts - self.last_fresh_trigger_ts[nb]) <= 4.0
                    and not self._is_camera_clear(nb, states)
                    for nb in topo.connected_rooms[r]
                )
                cam_exit = self._is_camera_clear(r, states) and nb_fresh_other
                if not cam_exit and not self._is_door_opened_recently(
                    r, now_ts, self.entered_at[r] + 8.0
                ):
                    sust = True
                    bounded_sealed[r] = True
                    active_drivers[r].append("bounded_seal")
            sustained_room[r] = sust

        # 1) Tier-1 Camera sub-zone & Tier-2 Edge Vision (Tapo/ONVIF) likelihoods
        light_chg_map = light_change_ts_by_room or {}
        light_off_map = light_off_ts_by_room or {}
        light_settle_w = max(0.0, float(light_change_settle_sec))
        for r in rooms:
            if r in rejected:
                continue
            shade_settling = self._is_shade_settling(r, now_ts, window_sec=180.0)
            l_chg_ts = light_chg_map.get(r)
            light_settling = (
                l_chg_ts is not None
                and light_settle_w > 0.0
                and 0.0 <= (now_ts - l_chg_ts) <= light_settle_w
            )
            has_pir_on = any(states.get(pir.entity_id) == "on" for pir in topo.room_fast_pirs[r])
            has_door_recent = any(
                self._rise_age(deid, now_ts) <= 15.0 for deid in topo.room_door_contacts[r]
            )
            p_ekf_r, _ = ekf_probs[r]
            has_corrob = has_pir_on or has_door_recent or p_ekf_r >= EKF_CONFIRMED_THRESHOLD

            active_szs = [
                sz for sz in topo.room_camera_subzones[r] if states.get(sz.entity_id) == "on"
            ]
            if active_szs:
                if (shade_settling or light_settling) and not self.occupied[r] and not has_corrob:
                    continue
                cam_active_room[r] = True
                self.cam_active_ever[r] = True
                self.last_human_phys_ts[r] = now_ts
                best_age = min(self._rise_age(sz.entity_id, now_ts) for sz in active_szs)
                active_drivers[r].append(f"cam:{active_szs[0].entity_id}")

                key = (f"__cam__{r}", r)
                if self._applied_sec_bucket.get(key) != sec_bucket:
                    self._applied_sec_bucket[key] = sec_bucket
                    gain = cam_llr if best_age <= 2.5 else 0.35 * cam_llr
                    adj_boost = (
                        0.45
                        if any(
                            self.occupied[nb] or (now_ts - self.last_fresh_trigger_ts[nb]) <= 12.0
                            for nb in topo.connected_rooms[r]
                        )
                        else 0.0
                    )
                    self.log_odds[r] += gain + adj_boost
                if best_age <= 1.0:
                    fresh_human_room[r] = True
                    self.last_fresh_trigger_ts[r] = now_ts

            # HMM-06: Tier-2 Edge Vision (Tapo/ONVIF person_detection treated with PIR-like semantics)
            active_evs = [ev for ev in topo.room_edge_vision[r] if states.get(ev.entity_id) == "on"]
            if active_evs:
                pet_here_ev = self._is_pet_active(r, now_ts, window_sec=18.0)
                usable_evs = [
                    ev
                    for ev in active_evs
                    if not (
                        (shade_settling or light_settling)
                        and not self.occupied[r]
                        and not has_corrob
                    )
                    and not (pet_here_ev and not cam_active_room[r])
                ]
                if usable_evs:
                    nb_active_ev = any(
                        self.occupied[nb] or (now_ts - self.last_fresh_trigger_ts[nb]) <= 20.0
                        for nb in topo.connected_rooms[r]
                    )
                    ev_corrob = (
                        self.occupied[r]
                        or cam_active_room[r]
                        or has_door_recent
                        or nb_active_ev
                        or (ekf_init and p_ekf_r >= EKF_WEAK_THRESHOLD)
                        or guest_mode_enabled
                    )
                    # Tier-2 Tapo person_detection behaves like a weak corroborated PIR:
                    # it never solo-triggers a vacant room, never overrides Frigate pet
                    # suppression, and never emits fresh_human_room handoffs.
                    if ev_corrob:
                        edge_vision_active_room[r] = True
                        ev_age = min(self._rise_age(ev.entity_id, now_ts) for ev in usable_evs)
                        active_drivers[r].append(f"edge_cam:{usable_evs[0].entity_id}")
                        if ev_age <= 25.0:
                            self.last_human_phys_ts[r] = now_ts
                            ev_key = (f"__edge_cam__{r}", r)
                            if (
                                not cam_active_room[r]
                                and self._applied_sec_bucket.get(ev_key) != sec_bucket
                            ):
                                self._applied_sec_bucket[ev_key] = sec_bucket
                                w_ev = math.exp(-ev_age / pir_tau)
                                ev_atten = (
                                    max(0.05, 1.0 - spill_disc)
                                    if usable_evs[0].has_spillover
                                    else 1.0
                                )
                                self.log_odds[r] += 0.55 * pir_llr * w_ev * ev_atten

        # 2) Fast PIR likelihoods (exponential latch decay, pet & spillover conditioning)
        pir_hold_ignores_clear_cam: dict[str, bool] = {r: False for r in rooms}
        multi_pir_corrob_room: dict[str, bool] = {r: False for r in rooms}
        for r in rooms:
            p_ekf_r, _ = ekf_probs[r]
            profile = self._effective_profile(r, sleep_mode_enabled)
            is_open_plan = topo.is_open_plan[r]
            open_group = topo.open_plan_groups[r]
            open_group_pet = is_open_plan and self._is_open_plan_group_pet_active(
                r, now_ts, window_sec=12.0
            )
            nb_active = any(
                self.occupied[nb] or (now_ts - self.last_fresh_trigger_ts[nb]) <= 20.0
                for nb in topo.connected_rooms[r]
            )
            ekf_room_ok = ekf_init and p_ekf_r >= EKF_WEAK_THRESHOLD
            door_recent = self._is_door_opened_recently(r, now_ts, now_ts - 15.0) and (
                ekf_init or not open_group_pet
            )

            clean_on_pirs: list[tuple[PIRBinding, bool, float]] = []
            for pir in topo.room_fast_pirs[r]:
                if states.get(pir.entity_id) != "on":
                    continue
                pet_here = self._is_pet_active(
                    r, now_ts, window_sec=18.0, pir_entity_id=pir.entity_id
                ) or (
                    open_group_pet
                    and not any(cam_active_room.get(oroom, False) for oroom in open_group)
                    and p_ekf_r < EKF_WEAK_THRESHOLD
                )
                if not pir.is_pet_immune and pet_here and not cam_active_room[r]:
                    continue

                age = self._rise_age(pir.entity_id, now_ts)
                if age <= 90.0:
                    pir_active_room[r] = True
                    if pir.can_hold_when_camera_clear:
                        pir_hold_ignores_clear_cam[r] = True
                if age <= 25.0:
                    clean_on_pirs.append((pir, pet_here, age))

            multi_pir_corrob = len(clean_on_pirs) >= 2
            multi_pir_corrob_room[r] = multi_pir_corrob
            recent_phys_retrigger = (
                profile.pir_retrigger_window_sec > 0.0
                and (now_ts - self.last_human_phys_ts[r]) <= profile.pir_retrigger_window_sec
            )
            for pir, pet_here, age in clean_on_pirs:
                spills = topo.pir_spillover.get(pir.entity_id, {})
                pir_rise_ts = self._last_rise_ts.get(pir.entity_id, now_ts)
                in_hallway_walkby_window = any(
                    sp_room in topo.connected_rooms.get(r, ())
                    and sp_room in topo.transit_rooms
                    and -1.0 <= (pir_rise_ts - self.last_fresh_trigger_ts.get(sp_room, -1e9)) <= 8.0
                    for sp_room in spills
                )
                dead_end_walkby = (
                    not self.occupied[r]
                    and not multi_pir_corrob
                    and r not in topo.transit_rooms
                    and topo.room_is_dead_end.get(r, False)
                    and not topo.room_has_high_value_sensor.get(r, True)
                    and bool(spills)
                    and in_hallway_walkby_window
                    and p_ekf_r < EKF_CONFIRMED_THRESHOLD
                )
                pir_self_corrob = not pet_here and (
                    (pir.entry_policy == PIREntryPolicy.SOLO_ALLOWED and not open_group_pet)
                    or recent_phys_retrigger
                    or multi_pir_corrob
                )
                pir_corroborated = (
                    self.occupied[r]
                    or cam_active_room[r]
                    or nb_active
                    or ekf_room_ok
                    or door_recent
                    or pir_self_corrob
                    or guest_mode_enabled
                )
                if not pir_corroborated:
                    continue

                w_latch = math.exp(-age / pir_tau)

                atten = 1.0
                if dead_end_walkby:
                    # HMM-03: Dead-end non-camera doorway bleed during a recent hallway
                    # walk-by suppresses neighbor/scarcity entry boosts so a single pass-by
                    # cannot cross theta_enter.
                    atten = 0.35
                elif spills and not cam_active_room[r]:
                    spill_pressure = 0.0
                    for sp_room, ov_frac in spills.items():
                        # HMM-03: Open-plan rooms do not chain transit neighbor
                        # activity into spillover attenuation.
                        sp_recent = (
                            (now_ts - self.last_fresh_trigger_ts.get(sp_room, -1e9)) <= 20.0
                            or self.occupied.get(sp_room, False)
                            or (
                                not is_open_plan
                                and sp_room in topo.transit_rooms
                                and any(
                                    (now_ts - self.last_fresh_trigger_ts.get(nb, -1e9)) <= 15.0
                                    for nb in topo.connected_rooms.get(sp_room, ())
                                    if nb != r
                                )
                            )
                        )
                        if sp_recent:
                            spill_pressure += ov_frac
                    if spill_pressure > 0.0:
                        atten = max(0.05, 1.0 - spill_disc * spill_pressure)

                if atten >= 0.45 and w_latch >= 0.35:
                    self.last_human_phys_ts[r] = now_ts
                    if age <= 1.0:
                        fresh_human_room[r] = True
                        self.last_fresh_trigger_ts[r] = now_ts
                elif self.occupied[r] and atten >= 0.25:
                    self.last_human_phys_ts[r] = now_ts

                active_drivers[r].append(f"pir:{pir.entity_id}")
                key = (pir.entity_id, r)
                if self._applied_sec_bucket.get(key) != sec_bucket:
                    self._applied_sec_bucket[key] = sec_bucket
                    step_llr = pir_llr * (0.45 if age > 1.0 else 1.15) * w_latch * atten
                    if nb_active and age <= 1.0 and atten >= 0.65:
                        step_llr += 1.55 if is_open_plan else 0.85
                    if age <= 1.0 and atten >= 0.45:
                        # HMM-04: Fresh primary PIR rises evaluate from at least _L_PRIOR;
                        # SOLO_ALLOWED PIRs and low-sensor rooms receive primary rise gain
                        # so clean rises cross theta_enter on tick 1.
                        self.log_odds[r] = max(self.log_odds[r], _L_PRIOR)
                        if (
                            pir.entry_policy == PIREntryPolicy.SOLO_ALLOWED
                            or not topo.room_has_high_value_sensor.get(r, True)
                        ):
                            step_llr *= 1.75
                    self.log_odds[r] += step_llr
                    if (
                        self.occupied[r]
                        and age <= 1.0
                        and atten >= 0.45
                        and (now_ts - self.entered_at[r]) >= 5.0
                    ):
                        self.entry_confirmed[r] = True

        # 3) Door contacts / covers (entry boost to connected rooms when not pure pet noise)
        door_human_ok = ekf_init or not self._is_open_plan_group_pet_active(
            None, now_ts, window_sec=12.0
        )
        if door_human_ok:
            for deid, drooms in topo.door_connected_rooms.items():
                if (
                    states.get(deid) in ("on", "open", "opening")
                    and self._rise_age(deid, now_ts) <= 1.0
                ):
                    for dr in drooms:
                        if dr in self.log_odds:
                            is_entry_door_room = (
                                topo.is_bounded_room.get(dr, False)
                                or dr in topo.exterior_entry_rooms
                            )
                            key = (deid, dr)
                            if self._applied_sec_bucket.get(key) != sec_bucket:
                                self._applied_sec_bucket[key] = sec_bucket
                                if is_entry_door_room:
                                    self.log_odds[dr] = max(self.log_odds[dr], _L_PRIOR) + 3.4
                                else:
                                    self.log_odds[dr] += 0.9
                            self.last_human_phys_ts[dr] = now_ts
                            if is_entry_door_room:
                                fresh_human_room[dr] = True
                                self.last_fresh_trigger_ts[dr] = now_ts
                            active_drivers[dr].append(f"door:{deid}")

        # 4) Continuous-time hazard decay, clear-camera negative space & graph coupling
        next_log_odds: dict[str, float] = {}
        for r in rooms:
            cur_l = self.log_odds[r]
            p_ekf_r, ekf_conf = ekf_probs[r]
            sust = sustained_room[r]
            profile = self._effective_profile(r, sleep_mode_enabled)

            h = base_hazard * (
                transit_mult if profile.role == RoomRole.TRANSIT else profile.hazard_mult
            )

            ecobee_on = any(states.get(eid) == "on" for eid in topo.room_ecobee_motion[r]) or any(
                states.get(eid) == "on" for eid in topo.room_ecobee_occupancy[r]
            )
            max_ekf_hold = float(
                p.get(
                    "max_ekf_sleep_hold_sec"
                    if profile.role == RoomRole.SLEEP
                    else "max_ekf_hold_sec",
                    profile.max_ekf_hold_sec,
                )
            )
            ekf_hold_within_ttl = (
                profile.max_ekf_hold_sec > 0.0
                and (now_ts - self.last_human_phys_ts[r]) <= max_ekf_hold
            )
            ekf_confirming = (
                p_ekf_r >= EKF_CONFIRMED_THRESHOLD and ekf_conf >= 0.25 and ekf_hold_within_ttl
            )
            other_room_active = any(
                cam_active_room.get(other, False)
                or (now_ts - self.last_fresh_trigger_ts[other]) <= 60.0
                for other in rooms
                if other != r
            )
            ekf_stationary_hold = (
                self.occupied[r]
                and profile.max_ekf_hold_sec > 0.0
                and p_ekf_r >= EKF_LOCKED_THRESHOLD
                and ekf_conf >= 0.30
                and not other_room_active
                and ekf_hold_within_ttl
            )
            dead_end_exit_active = any(
                self.last_fresh_trigger_ts[nb] > self.last_human_phys_ts[r] + 2.0
                or (cam_active_room.get(nb, False) and (now_ts - self.last_human_phys_ts[r]) >= 5.0)
                for nb in topo.connected_rooms[r]
            )
            dead_end_hold = (
                self.occupied[r]
                and profile.dead_end_hold_sec > 0.0
                and topo.room_is_dead_end.get(r, False)
                and not dead_end_exit_active
                and (now_ts - self.last_human_phys_ts[r]) <= profile.dead_end_hold_sec
            )
            quiet_role_hold = (
                self.occupied[r]
                and profile.quiet_hazard_mult < profile.hazard_mult
                and not dead_end_exit_active
            )
            if dead_end_hold:
                active_drivers[r].append("dead_end_hold")
            elif quiet_role_hold and not active_drivers[r]:
                active_drivers[r].append("quiet_role_hold")
            cov_pct = float(topo.room_coverage.get(r, {}).get("max_coverage_pct", 0.0))
            pir_latched_hold = (
                self.occupied[r]
                and profile.allow_pir_latched_hold
                and pir_active_room[r]
                and (
                    pir_hold_ignores_clear_cam[r]
                    or self.entry_confirmed[r]
                    or not (cov_pct > 0.0 and self._is_camera_clear(r, states))
                )
            )
            if dead_end_hold or ekf_stationary_hold:
                h = 0.0
            elif sust or pir_latched_hold or (self.occupied[r] and ekf_confirming and ecobee_on):
                h *= sustain_mult
            elif quiet_role_hold:
                h = base_hazard * profile.quiet_hazard_mult

            cur_l += h * (_L_PRIOR - cur_l) * 3.5 * dt

            if ecobee_on and _sigmoid(cur_l) >= 0.25 and not bounded_sealed[r]:
                eco_m_on = any(states.get(eid) == "on" for eid in topo.room_ecobee_motion[r])
                cur_l += (0.08 if eco_m_on else 0.025) * dt
                active_drivers[r].append("ecobee_sustain")

            l_off_ts = light_off_map.get(r)
            light_off_settling = (
                l_off_ts is not None
                and light_settle_w > 0.0
                and 0.0 <= (now_ts - l_off_ts) <= light_settle_w
            )
            if (
                cov_pct > 0.0
                and self._is_camera_clear(r, states)
                and cur_l > _L_PRIOR
                and not dead_end_hold
                and not light_off_settling
            ):
                if not self.entry_confirmed[r] and profile.role != RoomRole.SLEEP:
                    neg_mult = 1.0
                elif profile.quiet_hazard_mult < profile.hazard_mult and not quiet_role_hold:
                    neg_mult = 0.50
                else:
                    neg_mult = profile.clear_camera_decay_mult
                if sust or ekf_stationary_hold or (ekf_confirming and ecobee_on):
                    neg_mult = min(neg_mult, 0.08)
                elif pir_latched_hold:
                    neg_mult = min(neg_mult, 0.20)
                elif ekf_confirming and profile.role != RoomRole.TRANSIT and not other_room_active:
                    neg_mult = min(neg_mult, 0.35)
                cur_l -= clear_decay * (cov_pct / 100.0) * neg_mult * dt

            if (
                not cam_active_room[r]
                and not sust
                and not dead_end_hold
                and (now_ts - self.last_fresh_trigger_ts[r]) >= 5.0
            ):
                nb_fresh = any(
                    fresh_human_room[nb]
                    or (
                        (now_ts - self.last_fresh_trigger_ts[nb]) <= 3.0
                        and (p_ekf_r < EKF_WEAK_THRESHOLD or ekf_probs[nb][0] > p_ekf_r)
                    )
                    for nb in topo.connected_rooms[r]
                )
                if nb_fresh:
                    hkey = (f"__handoff__{r}", r)
                    if self._applied_sec_bucket.get(hkey) != sec_bucket:
                        self._applied_sec_bucket[hkey] = sec_bucket
                        cur_l -= handoff_drain * dt

            # HMM-05: Accelerated drain for unconfirmed tentative entries when contradicted
            # by a clear interior camera or fresh connected-room primary evidence.
            if (
                self.occupied[r]
                and not self.entry_confirmed[r]
                and not cam_active_room[r]
                and not edge_vision_active_room[r]
                and not sust
                and not dead_end_hold
                and not pir_latched_hold
                and (now_ts - self.entered_at[r]) >= 4.0
            ):
                nb_primary = any(
                    fresh_human_room[nb]
                    or (
                        cam_active_room.get(nb, False)
                        and self.last_fresh_trigger_ts.get(nb, -1e9) > self.entered_at[r]
                    )
                    for nb in topo.connected_rooms[r]
                )
                if (
                    self._is_camera_clear(r, states)
                    and not light_off_settling
                    and profile.role != RoomRole.SLEEP
                ) or nb_primary:
                    cur_l -= 0.45 * dt

            if ekf_init:
                signed = (2.0 * p_ekf_r - 1.0) * ekf_conf
                if (
                    signed > 0.0
                    and self.occupied[r]
                    and (
                        not ekf_hold_within_ttl
                        or (other_room_active and (now_ts - self.last_human_phys_ts[r]) > 60.0)
                    )
                ):
                    signed = 0.0
                elif signed < 0.0 and dead_end_hold:
                    signed = 0.0
                elif signed < 0.0 and (cam_active_room[r] or sust):
                    signed *= 0.12
                next_l = cur_l + ekf_gain * signed * dt
                # HMM-02: Continuous EKF negative drift on a vacant room floors at _L_PRIOR
                # instead of burying vacant rooms at _L_MIN = -4.8.
                if not self.occupied[r] and signed < 0.0:
                    cur_l = max(min(cur_l, _L_PRIOR), next_l)
                else:
                    cur_l = next_l
                if p_ekf_r >= EKF_CONFIRMED_THRESHOLD and (
                    not self.occupied[r] or ekf_hold_within_ttl
                ):
                    active_drivers[r].append(f"ekf:{round(p_ekf_r * 100)}%")

            cur_l = max(_L_MIN, min(_L_MAX, cur_l))
            if (now_ts - self.last_human_phys_ts[r]) > 300.0 and not self.occupied[r]:
                cur_l = min(cur_l, l_support_cap)

            next_log_odds[r] = cur_l

        self.log_odds = next_log_odds

        # 5) Schmitt Hysteresis, Tentative Confirmation & Snapshot Emission
        snapshots: dict[str, RoomBeliefSnapshot] = {}
        for r in rooms:
            prob = _sigmoid(self.log_odds[r])
            phys_age = max(0.0, now_ts - self.last_human_phys_ts[r])
            p_ekf_r, ekf_conf = ekf_probs[r]
            corroborated_now = bool(
                cam_active_room[r]
                or edge_vision_active_room[r]
                or multi_pir_corrob_room[r]
                or (ekf_init and p_ekf_r >= EKF_CONFIRMED_THRESHOLD and ekf_conf >= 0.25)
                or any(d.startswith("door:") for d in active_drivers[r])
                or sustained_room[r]
            )
            if not self.occupied[r]:
                if prob >= theta_enter and phys_age <= 15.0:
                    self.occupied[r] = True
                    self.entered_at[r] = now_ts
                    self.fast_correction_clear[r] = False
                    self.entry_confirmed[r] = corroborated_now
            else:
                if corroborated_now:
                    self.entry_confirmed[r] = True
                if prob <= theta_clear and (now_ts - self.entered_at[r]) >= 3.0:
                    self.occupied[r] = False
                    self.fast_correction_clear[r] = not self.entry_confirmed[r]
                    self.entry_confirmed[r] = False

            # HMM-06: Escalate VLM ambiguity faster when Tier-2 edge vision disagrees with
            # a clear Tier-1 Frigate camera in the [20%, 80%) band.
            tier2_disagrees = bool(
                edge_vision_active_room[r]
                and self._is_camera_clear(r, states)
                and CONFIDENCE_LOW <= prob < CONFIDENCE_HIGH
            )
            in_prob_ambiguity = CONFIDENCE_AMBIGUOUS_LOW <= prob <= EKF_LOCKED_THRESHOLD
            if tier2_disagrees:
                self.ambiguity_dwell_sec[r] += 2.0 * dt
            elif in_prob_ambiguity:
                self.ambiguity_dwell_sec[r] += dt
            else:
                self.ambiguity_dwell_sec[r] = 0.0

            vlm_reason: str | None = None
            if self.ambiguity_dwell_sec[r] >= 5.0:
                vlm_reason = (
                    "tier2_disagrees_with_frigate" if tier2_disagrees else "probability_ambiguity"
                )

            snapshots[r] = build_room_belief_snapshot(
                topo,
                r,
                prob=prob,
                log_odds=self.log_odds[r],
                is_occupied=self.occupied[r],
                theta_enter=theta_enter,
                theta_clear=theta_clear,
                ambiguity_dwell_sec=self.ambiguity_dwell_sec[r],
                sustaining_active=sustained_room[r],
                bounded_sealed=bounded_sealed[r],
                ekf_room_prob=p_ekf_r,
                active_drivers=active_drivers[r],
                phys_age=phys_age,
                entry_confirmed=self.entry_confirmed[r],
                fast_correction_clear=self.fast_correction_clear[r],
                edge_vision_active=edge_vision_active_room[r],
                vlm_escalation_reason=vlm_reason,
            )

        self._snapshots = snapshots
        return snapshots
