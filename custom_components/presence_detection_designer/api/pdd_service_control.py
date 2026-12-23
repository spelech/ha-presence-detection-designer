"""Shared control & configuration mutation service for PDD REST API and MCP (`MCP-01`)."""

from __future__ import annotations

from typing import Any

from ..const import DOMAIN
from ..spatial.house_perimeter import get_house_perimeter_tracker
from .pdd_service_read import find_room_coordinator
from .view_serializers import async_apply_and_persist_room_config


async def async_update_global_settings(
    hass: Any,
    store: Any,
    *,
    updates: dict[str, Any],
) -> dict[str, Any]:
    """Update global_settings in PDDStore and return normalized settings."""
    if not isinstance(updates, dict) or not updates:
        raise ValueError("updates must be a non-empty object")
    updated = await store.async_update_global_settings(updates)
    return {"status": "ok", "global_settings": updated}


async def async_set_guest_mode(
    hass: Any,
    store: Any,
    *,
    enabled: bool,
) -> dict[str, Any]:
    """Toggle manual Guest Mode across PDDStore and HousePerimeterTracker."""
    flag = bool(enabled)
    updated = await store.async_update_global_settings({"guest_mode_enabled": flag})
    tracker = get_house_perimeter_tracker(hass)
    if tracker is not None and callable(getattr(tracker, "set_house_mode", None)):
        tracker.set_house_mode("guest" if flag else "occupied")
    return {
        "status": "ok",
        "guest_mode_enabled": flag,
        "house_occupancy_mode": updated.get("house_occupancy_mode"),
    }


async def async_set_sleep_mode(
    hass: Any,
    store: Any,
    *,
    enabled: bool,
) -> dict[str, Any]:
    """Toggle manual Sleep Mode in PDDStore and notify the house tracker."""
    from ..engine.room_roles import is_sleep_mode_active

    flag = bool(enabled)
    updated = await store.async_update_global_settings({"sleep_mode_enabled": flag})
    tracker = get_house_perimeter_tracker(hass)
    if tracker is not None and callable(getattr(tracker, "_notify", None)):
        tracker._notify()
    return {
        "status": "ok",
        "sleep_mode_enabled": flag,
        "effective_sleep_mode": is_sleep_mode_active(updated, hass=hass),
        "sleep_schedule_enabled": bool(updated.get("sleep_schedule_enabled", False)),
        "sleep_schedule_start": str(updated.get("sleep_schedule_start") or "22:00"),
        "sleep_schedule_end": str(updated.get("sleep_schedule_end") or "07:00"),
    }


async def async_room_action(
    hass: Any,
    store: Any,
    *,
    room_name: str,
    action: str,
    camera_entity: str | None = None,
) -> dict[str, Any]:
    """Execute a live room action (force_refresh, verify_presence, override, force_clear, etc.)."""
    eid, coord = find_room_coordinator(hass, room_name)
    if coord is None or eid is None:
        raise ValueError(f"Room '{room_name}' not found")

    act = str(action or "").strip().lower()
    if act == "force_refresh":
        coord.async_refresh_all_states()
        coord.async_update_listeners()
    elif act == "verify_presence":
        await coord.async_manual_verify(camera_entity=camera_entity)
    elif act == "enable_override":
        coord.state_machine.set_override(True)
        coord.async_update_listeners()
    elif act == "disable_override":
        coord.state_machine.set_override(False)
        coord.async_update_listeners()
    elif act == "force_clear":
        coord.state_machine.force_clear_trigger(reason="mcp_force_clear")
        coord.async_update_listeners()
    elif act == "clear_manual_intent":
        tracker = getattr(coord, "actuation_tracker", None)
        if tracker is not None and callable(getattr(tracker, "clear", None)):
            tracker.clear()
        coord.async_update_listeners()
    else:
        raise ValueError(
            f"Unsupported action '{action}'. Expected one of: force_refresh, verify_presence, "
            "enable_override, disable_override, force_clear, clear_manual_intent"
        )

    return {
        "status": "ok",
        "entry_id": eid,
        "room_name": coord.room_name,
        "action": act,
        "is_present": bool(coord.state_machine.is_present),
        "occupancy_state": str(coord.state_machine.state),
        "override": bool(coord.state_machine.override),
    }


async def async_configure_room(
    hass: Any,
    store: Any,
    *,
    room_name: str,
    config: dict[str, Any],
) -> dict[str, Any]:
    """Persist and apply a room configuration update with revision tracking."""
    eid, coord = find_room_coordinator(hass, room_name)
    if coord is None or eid is None:
        raise ValueError(f"Room '{room_name}' not found")
    if not isinstance(config, dict) or not config:
        raise ValueError("config must be a non-empty object")

    merged = {**dict(coord.config), **config}
    await async_apply_and_persist_room_config(
        hass,
        eid,
        merged,
        note="Updated via MCP pdd_configure_room",
    )
    return {
        "status": "ok",
        "entry_id": eid,
        "room_name": coord.room_name,
        "updated_keys": sorted(config.keys()),
    }


async def async_set_proxy_calibration(
    hass: Any,
    store: Any,
    *,
    proxy_id: str,
    ref_power: float | None = None,
    attenuation: float | None = None,
    rssi_offset: float | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    """Update a floorplan BLE proxy's calibration parameters or enabled flag."""
    pid = str(proxy_id or "").strip()
    if not pid:
        raise ValueError("proxy_id is required")
    fp = store.get_floorplan()
    proxies = fp.get("ble_proxies") or []
    target = next(
        (
            p
            for p in proxies
            if isinstance(p, dict)
            and (
                str(p.get("id") or "").strip().lower() == pid.lower()
                or str(p.get("name") or "").strip().lower() == pid.lower()
            )
        ),
        None,
    )
    if target is None:
        raise ValueError(f"BLE proxy '{proxy_id}' not found on floorplan")

    if ref_power is not None:
        target["ref_power"] = float(ref_power)
    if attenuation is not None:
        target["attenuation"] = float(attenuation)
    if rssi_offset is not None:
        target["rssi_offset"] = float(rssi_offset)
    if enabled is not None:
        target["enabled"] = bool(enabled)

    await store.async_save_floorplan(fp)
    return {"status": "ok", "proxy": target}


async def async_reset_house_state(
    hass: Any,
    store: Any,
    *,
    action: str,
    mode: str | None = None,
    tracker_id: str | None = None,
) -> dict[str, Any]:
    """Reset house vacancy, reset EKF tracks, or explicitly set house occupancy mode."""
    act = str(action or "").strip().lower()
    if act == "reset_ekf":
        ekf_mgr = getattr(store, "ekf_manager", None)
        reset_ids: list[str] = []
        if ekf_mgr is not None and isinstance(getattr(ekf_mgr, "trackers", None), dict):
            for tid, tr in ekf_mgr.trackers.items():
                if tracker_id and tid != tracker_id:
                    continue
                tr.reset()
                reset_ids.append(tid)
        return {"status": "ok", "action": act, "reset_trackers": reset_ids}

    tracker = get_house_perimeter_tracker(hass)
    if act == "reset_vacancy":
        if tracker is not None and callable(getattr(tracker, "set_house_mode", None)):
            tracker.set_house_mode("vacant")
        resolver = getattr(store, "resident_resolver", None)
        if resolver is not None and callable(getattr(resolver, "reset_auto_guest", None)):
            resolver.reset_auto_guest()
        return {"status": "ok", "action": act, "house_mode": "vacant"}

    if act == "set_house_mode":
        norm = str(mode or "").strip().lower()
        if norm not in ("vacant", "occupied", "guest", "pet_only"):
            raise ValueError("mode must be one of: vacant, occupied, guest, pet_only")
        if tracker is not None and callable(getattr(tracker, "set_house_mode", None)):
            tracker.set_house_mode(norm)
        await store.async_update_global_settings({"house_occupancy_mode": norm})
        return {"status": "ok", "action": act, "house_mode": norm}

    raise ValueError(
        f"Unsupported action '{action}'. Expected one of: reset_vacancy, reset_ekf, set_house_mode"
    )


def get_domain_data(hass: Any) -> dict[str, Any]:
    """Return PDD hass.data dict safely."""
    data = getattr(hass, "data", None)
    return data.get(DOMAIN, {}) if isinstance(data, dict) else {}
