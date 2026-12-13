"""Shared read-only diagnostic & replay service for PDD REST API and MCP (`MCP-01`, `MCP-03`).

All functions here are strictly read-only: they never mutate auto-Guest Mode timers
(`update_auto_guest=False`), room state machines, or persisted configuration.
"""

from __future__ import annotations

import time
from typing import Any

from ..const import DOMAIN
from ..engine.coordinator import RoomPresenceCoordinator
from ..spatial.resident_presence import HousePresenceContext
from .automation_audit import build_automation_audit
from .mcp_telemetry import get_mcp_telemetry


def _resolve_state_machine_explanation(sm: Any) -> str:
    """Resolve a natural-language explanation from a state machine with safe fallbacks."""
    build_fn = getattr(sm, "build_natural_language_explanation", None)
    if callable(build_fn):
        return str(build_fn())
    legacy_fn = getattr(sm, "get_natural_language_explanation", None)
    if callable(legacy_fn):
        return str(legacy_fn())
    return str(getattr(sm, "bayesian_summary", "") or "")


def find_room_coordinator(
    hass: Any,
    room_name_or_id: str,
) -> tuple[str | None, RoomPresenceCoordinator | None]:
    """Resolve a room coordinator by entry_id or case-insensitive room name."""
    target = str(room_name_or_id or "").strip()
    if not target:
        return None, None
    domain_data = (getattr(hass, "data", None) or {}).get(DOMAIN, {})
    if not isinstance(domain_data, dict):
        return None, None
    direct = domain_data.get(target)
    if isinstance(direct, RoomPresenceCoordinator):
        return target, direct
    low = target.lower()
    for eid, obj in domain_data.items():
        if isinstance(obj, RoomPresenceCoordinator) and str(obj.room_name).strip().lower() == low:
            return str(eid), obj
    return None, None


def _evaluate_readonly_house_context(
    hass: Any,
    store: Any,
    now_ts: float,
) -> HousePresenceContext | None:
    """Evaluate ResidentPresenceResolver strictly read-only (`update_auto_guest=False`)."""
    resolver = getattr(store, "resident_resolver", None)
    if resolver is None or not callable(getattr(resolver, "evaluate", None)):
        return None
    ble_hub = getattr(store, "ble_hub", None)
    if ble_hub is not None and callable(getattr(ble_hub, "sync_trackers", None)):
        ble_hub.sync_trackers(hass, list(store.global_settings.get("ble_trackers") or []))
    ctx = resolver.evaluate(
        hass,
        store.global_settings,
        now_ts=now_ts,
        ble_hub=ble_hub,
        update_auto_guest=False,
    )
    return ctx if isinstance(ctx, HousePresenceContext) else None


def get_live_diagnostics(
    hass: Any,
    store: Any,
    *,
    room_name: str | None = None,
    include_transitions: bool = True,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Return live whole-house or single-room diagnostics (residents, HMM, EKF, perimeter)."""
    ts = float(now_ts) if now_ts is not None else time.time()
    house_ctx = _evaluate_readonly_house_context(hass, store, ts)

    domain_data = (getattr(hass, "data", None) or {}).get(DOMAIN, {})
    rooms_out: dict[str, dict[str, Any]] = {}
    matched_coordinators: list[tuple[str, RoomPresenceCoordinator]] = []
    filter_low = str(room_name).strip().lower() if room_name else None

    for eid, obj in domain_data.items() if isinstance(domain_data, dict) else ():
        if not isinstance(obj, RoomPresenceCoordinator):
            continue
        rname = str(obj.room_name)
        if filter_low and rname.lower() != filter_low and str(eid).lower() != filter_low:
            continue
        matched_coordinators.append((str(eid), obj))
        sm = obj.state_machine
        snap = getattr(obj, "last_hmm_snapshot", None)
        room_info: dict[str, Any] = {
            "entry_id": str(eid),
            "room_name": rname,
            "is_present": bool(sm.is_present),
            "occupancy_state": str(sm.state),
            "override": bool(sm.override),
            "lighting_mode": getattr(obj, "lighting_mode", "Auto"),
            "lighting_mode_source": getattr(obj, "lighting_mode_source", "room"),
            "auto_on_allowed": bool(getattr(obj, "auto_on_allowed", True)),
            "auto_off_allowed": bool(getattr(obj, "auto_off_allowed", True)),
            "probability_pct": round(
                float(getattr(snap, "probability_pct", sm.bayesian_probability_pct)), 1
            ),
            "hmm_log_odds": getattr(snap, "log_odds", None),
            "active_drivers": list(getattr(snap, "active_drivers", ()) or ()),
            "ekf_room_prob_pct": round(float(getattr(snap, "ekf_room_prob", 0.0)) * 100.0, 1)
            if snap is not None
            else None,
            "last_human_phys_age_sec": getattr(snap, "last_human_phys_age_sec", None),
            "room_role": getattr(snap, "room_role", None),
            "camera_scope": getattr(snap, "camera_scope", None),
            "is_open_plan": getattr(snap, "is_open_plan", None),
            "state_reason": getattr(sm, "state_reason", None),
        }
        if include_transitions:
            room_info["transition_history"] = list(getattr(sm, "transition_history", [])[-10:])
        rooms_out[rname] = room_info

    perimeter_out: dict[str, Any] | None = None
    tracker = domain_data.get("_house_perimeter") if isinstance(domain_data, dict) else None
    if tracker is not None and hasattr(tracker, "state"):
        pst = tracker.state
        perimeter_out = {
            "count": pst.count,
            "mode": pst.mode,
            "last_perimeter_door": pst.last_event_door,
            "last_vector_type": pst.last_event_type,
            "last_event_ts": pst.last_event_ts,
        }

    telemetry = get_mcp_telemetry(hass, store)
    return {
        "ts": ts,
        "house_context": house_ctx.summary_dict() if house_ctx is not None else None,
        "rooms": rooms_out,
        "perimeter": perimeter_out,
        "automation_audit": build_automation_audit(hass, matched_coordinators),
        "mcp_telemetry_summary": {
            "total_calls": telemetry.snapshot(recent_limit=0)["total_calls"],
            "unique_tools_used": telemetry.snapshot(recent_limit=0)["unique_tools_used"],
        },
    }


def get_ble_and_ekf_state(
    hass: Any,
    store: Any,
    *,
    tracker_id: str | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Return live BLE scanner ranges, IRK aliases, BLE eligibility, EKF tracks, and proxy config."""
    ts = float(now_ts) if now_ts is not None else time.time()
    fp = store.get_floorplan()
    house_ctx = _evaluate_readonly_house_context(hass, store, ts)

    ekf_mgr = getattr(store, "ekf_manager", None)
    ble_hub = getattr(store, "ble_hub", None)
    tracker_specs = list(store.global_settings.get("ble_trackers") or [])

    active_trackers: list[str] = []
    live_ranges: dict[str, list[dict[str, Any]]] = {}
    if ble_hub is not None and callable(getattr(ble_hub, "collect_proxy_ranges", None)):
        max_age = getattr(getattr(ekf_mgr, "cfg", None), "max_ble_age_sec", 75.0)
        active_trackers, raw_ranges = ble_hub.collect_proxy_ranges(
            hass, fp, ts, tracker_specs, max_ble_age_sec=max_age
        )
        for tid, meas_list in raw_ranges.items():
            if tracker_id and tid != tracker_id:
                continue
            live_ranges[tid] = [
                {
                    "proxy_id": m.proxy_id,
                    "floor": m.floor,
                    "rssi": m.rssi,
                    "distance_ft": round(m.distance_ft, 2),
                    "age_sec": round(m.age_sec, 1),
                    "host_room": m.host_room,
                }
                for m in meas_list
            ]

    tracks_out: dict[str, dict[str, Any]] = {}
    if ekf_mgr is not None and callable(getattr(ekf_mgr, "serialize_tracks", None)):
        serialized = ekf_mgr.serialize_tracks(fp)
        for tid, tr_dict in serialized.items():
            if tracker_id and tid != tracker_id:
                continue
            ekf_obj = ekf_mgr.trackers.get(tid)
            last_ble = getattr(ekf_obj, "last_ble_ts", None) if ekf_obj else None
            entry = dict(tr_dict)
            entry["last_ble_age_sec"] = round(max(0.0, ts - last_ble), 1) if last_ble else None
            if house_ctx is not None:
                ok, reason = house_ctx.is_ble_tracker_eligible(tid)
                entry["ble_eligible"] = ok
                entry["ble_eligibility_reason"] = reason
            tracks_out[tid] = entry

    proxies_out = [
        {
            "id": p.get("id"),
            "name": p.get("name"),
            "floor": p.get("floor"),
            "host_room": p.get("host_room"),
            "enabled": p.get("enabled", True),
            "ref_power": p.get("ref_power"),
            "attenuation": p.get("attenuation"),
            "rssi_offset": p.get("rssi_offset"),
        }
        for p in (fp.get("ble_proxies") or [])
        if isinstance(p, dict)
    ]

    return {
        "ts": ts,
        "active_trackers": active_trackers,
        "live_ranges": live_ranges,
        "ekf_tracks": tracks_out,
        "proxies": proxies_out,
    }


def explain_room(hass: Any, store: Any, *, room_name: str) -> dict[str, Any]:
    """Return detailed deterministic occupancy explanation and active drivers for a room."""
    eid, coord = find_room_coordinator(hass, room_name)
    if coord is None or eid is None:
        raise ValueError(f"Room '{room_name}' not found")
    sm = coord.state_machine
    snap = getattr(coord, "last_hmm_snapshot", None)
    return {
        "entry_id": eid,
        "room_name": coord.room_name,
        "is_present": bool(sm.is_present),
        "occupancy_state": str(sm.state),
        "probability_pct": round(
            float(getattr(snap, "probability_pct", sm.bayesian_probability_pct)), 1
        ),
        "summary": getattr(sm, "bayesian_summary", ""),
        "explanation": _resolve_state_machine_explanation(sm),
        "active_drivers": list(getattr(snap, "active_drivers", ()) or ()),
        "sustaining_active": bool(getattr(snap, "sustaining_active", False)),
        "trigger_entities": list(coord.config.get("trigger_entities") or []),
        "sustaining_conditions": list(coord.config.get("sustaining_conditions") or []),
    }


def get_config_snapshot(
    hass: Any,
    store: Any,
    *,
    scope: str = "all",
    room_name: str | None = None,
) -> dict[str, Any]:
    """Return read-only PDD configuration for global settings, rooms, and/or floorplan summary."""
    norm_scope = str(scope or "all").strip().lower()
    out: dict[str, Any] = {"scope": norm_scope}
    if norm_scope in ("all", "global"):
        out["global_settings"] = dict(store.global_settings)
    if norm_scope in ("all", "rooms"):
        rooms_cfg: dict[str, Any] = {}
        filter_low = str(room_name).strip().lower() if room_name else None
        for eid, cfg in (store.rooms or {}).items():
            rname = str(cfg.get("room_name") or eid)
            if filter_low and rname.lower() != filter_low and str(eid).lower() != filter_low:
                continue
            rooms_cfg[rname] = {"entry_id": eid, **dict(cfg)}
        out["rooms"] = rooms_cfg
    if norm_scope in ("all", "floorplan"):
        fp = store.get_floorplan()
        out["floorplan_summary"] = {
            "floors": list(fp.get("floors") or []),
            "room_count": len(fp.get("rooms") or []),
            "camera_count": len(fp.get("cameras") or []),
            "sensor_count": len(fp.get("sensors") or []),
            "ble_proxy_count": len(fp.get("ble_proxies") or []),
        }
    return out


async def async_replay_timeline(
    hass: Any,
    store: Any,
    *,
    hours_back: float = 4.0,
    room_name: str | None = None,
) -> dict[str, Any]:
    """Return recorded PDD timeline events and transition summaries over the requested window."""
    hours = max(0.1, min(72.0, float(hours_back)))
    cutoff_ts = time.time() - (hours * 3600.0)
    filter_low = str(room_name).strip().lower() if room_name else None
    domain_data = (getattr(hass, "data", None) or {}).get(DOMAIN, {})

    rooms_summary: dict[str, Any] = {}
    for eid, obj in domain_data.items() if isinstance(domain_data, dict) else ():
        if not isinstance(obj, RoomPresenceCoordinator):
            continue
        rname = str(obj.room_name)
        if filter_low and rname.lower() != filter_low and str(eid).lower() != filter_low:
            continue
        evs = [
            ev
            for ev in (store.get_timeline_events(str(eid)) or [])
            if float(ev.get("ts", ev.get("timestamp", 0.0)) or 0.0) >= cutoff_ts
        ]
        rooms_summary[rname] = {
            "entry_id": str(eid),
            "event_count": len(evs),
            "events": evs[-50:],
        }

    return {
        "hours_back": hours,
        "cutoff_ts": cutoff_ts,
        "rooms": rooms_summary,
    }
