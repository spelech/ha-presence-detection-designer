"""Generic spatial entity catalog schemas and BLE area normalization helpers.

No installation-specific room names or entity IDs are hardcoded here; per-room
pet detectors, shade covers, sunlit sub-zones, and actuators are configured via
room/floorplan settings.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# Generic empty compatibility catalogs (installation-specific bindings belong in room/floorplan config)
CAMERA_WHOLE_FRAME_ENTITY: dict[str, str] = {}
PRIMARY_BLE_TRACKER_ENTITIES: tuple[str, ...] = ()
PRIMARY_RESIDENT_BLE_ENTITIES: tuple[str, ...] = ()
SECONDARY_BLE_TRACKER_ENTITIES: tuple[str, ...] = ()
BLE_TRACKER_ENTITIES: tuple[str, ...] = ()

ROOM_DOG_OCCUPANCY_ENTITIES: dict[str, tuple[str, ...]] = {}
ROOM_ACTUATOR_ENTITIES: dict[str, tuple[str, ...]] = {}
UNCOVERED_SUBREGION_LABELS: dict[str, str] = {}
BLIND_POCKET_DEFINITIONS: dict[str, dict[str, Any]] = {}
ROOM_SHADE_ENTITIES: dict[str, tuple[str, ...]] = {}
ALL_SHADE_ENTITIES: tuple[str, ...] = ()
SHADE_SETTLE_WINDOW_SEC: float = 180.0
FRIGATE_PIXEL_MOTION_ENTITIES: frozenset[str] = frozenset()
SUNLIT_STATIC_SUBZONES: dict[str, dict[str, Any]] = {}

HOUSEHOLD_PEOPLE_PROFILES: dict[str, dict[str, Any]] = {
    "resident_a": {
        "label": "Resident A",
        "type": "tracked_human",
        "ble_entities": PRIMARY_RESIDENT_BLE_ENTITIES,
        "power_entities": (),
    },
    "resident_b": {
        "label": "Resident B",
        "type": "untracked_human",
        "ble_entities": SECONDARY_BLE_TRACKER_ENTITIES,
        "power_entities": (),
    },
    "guest": {
        "label": "Guest",
        "type": "untracked_human",
    },
}

HOUSEHOLD_ANIMAL_PROFILES: dict[str, dict[str, Any]] = {
    "pet": {
        "label": "Household Pet (Dog)",
        "type": "pet",
        "species": "pet",
        "room_entities": ROOM_DOG_OCCUPANCY_ENTITIES,
    },
}


def infer_whole_frame_person_entity(cam: dict[str, Any] | str) -> str:
    """Derive a camera's whole-frame person occupancy entity_id generically.

    Uses explicit ``whole_frame_entity`` if present, else ``CAMERA_WHOLE_FRAME_ENTITY``,
    else standard Frigate convention ``camera.<slug>`` -> ``binary_sensor.<slug>_person_occupancy``.
    """
    if isinstance(cam, dict):
        explicit = str(cam.get("whole_frame_entity") or "").strip()
        if explicit:
            return explicit
        cam_id = str(cam.get("id") or "").strip()
    else:
        cam_id = str(cam or "").strip()
    if not cam_id:
        return ""
    if cam_id in CAMERA_WHOLE_FRAME_ENTITY:
        return CAMERA_WHOLE_FRAME_ENTITY[cam_id]
    if cam_id.startswith("camera."):
        slug = cam_id.split(".", 1)[1]
        return f"binary_sensor.{slug}_person_occupancy"
    return ""


def _normalize_ble_area_to_room(
    raw_state: str | None,
    *,
    known_rooms: Iterable[str] | None = None,
    aliases: dict[str, str] | None = None,
) -> str | None:
    """Normalize a BLE tracker area string to a matching floorplan room name."""
    if not raw_state:
        return None
    cleaned = str(raw_state).strip()
    s = cleaned.lower().replace("_", " ")
    if s in ("unknown", "unavailable", "none", "not home", "away", ""):
        return None
    if aliases:
        alias_norm = {str(k).strip().lower().replace("_", " "): str(v) for k, v in aliases.items()}
        if s in alias_norm:
            return alias_norm[s]
    if known_rooms:
        by_norm = {str(r).strip().lower().replace("_", " "): str(r) for r in known_rooms if r}
        if s in by_norm:
            return by_norm[s]
        prefix_matches = [orig for norm, orig in by_norm.items() if norm.startswith(f"{s} ")]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
        return None
    return cleaned.replace("_", " ").title()
