"""Declarative room role profiles and entity capability definitions for PDD."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from typing import Any


class RoomRole(StrEnum):
    """Supported semantic room roles governing HMM decay, hold, and PIR behavior."""

    STANDARD = "standard"
    SLEEP = "sleep"
    BATH = "bath"
    TRANSIT = "transit"
    EXTERIOR_ENTRY = "exterior_entry"


class EntityRole(StrEnum):
    """Semantic role of an entity bound to a room."""

    CAMERA_SUBZONE = "camera_subzone"
    EDGE_PERSON = "edge_person"
    FAST_PIR = "fast_pir"
    SLOW_PIR = "slow_pir"
    DOOR_CONTACT = "door_contact"
    PET_DETECTOR = "pet_detector"
    SHADE_COVER = "shade_cover"
    SUSTAINING = "sustaining"


class CameraCoverageScope(StrEnum):
    """How completely interior vision covers a room."""

    NONE = "none"
    ADJACENT_SPILLOVER = "adjacent_spillover"
    PARTIAL = "partial"
    FULL_ROOM = "full_room"


class PIREntryPolicy(StrEnum):
    """Whether a clean fast PIR can enter a vacant room solo or requires corroboration."""

    SOLO_ALLOWED = "solo_allowed"
    CORROBORATION_REQUIRED = "corroboration_required"


@dataclass(frozen=True)
class RoomRoleProfile:
    """Immutable behavioral parameter bundle for a RoomRole."""

    role: RoomRole
    label: str
    description: str
    hazard_mult: float
    quiet_hazard_mult: float
    clear_camera_decay_mult: float
    allow_pir_latched_hold: bool
    pir_latched_hold_ignores_clear_cam: bool
    pir_self_entry_when_quiet: bool
    pir_retrigger_window_sec: float
    dead_end_hold_sec: float
    max_ekf_hold_sec: float
    exterior_entry_door_boost: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize profile to a JSON-friendly dictionary."""
        data = asdict(self)
        data["role"] = str(self.role)
        return data


ROOM_ROLE_PROFILES: dict[RoomRole, RoomRoleProfile] = {
    RoomRole.STANDARD: RoomRoleProfile(
        role=RoomRole.STANDARD,
        label="Standard Room",
        description="Living areas, offices, kitchens, dining rooms, and general-purpose spaces.",
        hazard_mult=0.22,
        quiet_hazard_mult=0.22,
        clear_camera_decay_mult=0.14,
        allow_pir_latched_hold=True,
        pir_latched_hold_ignores_clear_cam=False,
        pir_self_entry_when_quiet=False,
        pir_retrigger_window_sec=600.0,
        dead_end_hold_sec=0.0,
        max_ekf_hold_sec=1800.0,
        exterior_entry_door_boost=False,
    ),
    RoomRole.SLEEP: RoomRoleProfile(
        role=RoomRole.SLEEP,
        label="Sleep / Bedroom",
        description="Bedrooms and nurseries where blankets or darkness can hide occupants from cameras.",
        hazard_mult=0.35,
        quiet_hazard_mult=0.09,
        clear_camera_decay_mult=0.07,
        allow_pir_latched_hold=True,
        pir_latched_hold_ignores_clear_cam=True,
        pir_self_entry_when_quiet=True,
        pir_retrigger_window_sec=600.0,
        dead_end_hold_sec=0.0,
        max_ekf_hold_sec=28800.0,
        exterior_entry_door_boost=False,
    ),
    RoomRole.BATH: RoomRoleProfile(
        role=RoomRole.BATH,
        label="Bathroom",
        description="Bathrooms with shower/tub blind spots; holds dead-end rooms until exit is detected.",
        hazard_mult=0.22,
        quiet_hazard_mult=0.22,
        clear_camera_decay_mult=0.08,
        allow_pir_latched_hold=True,
        pir_latched_hold_ignores_clear_cam=True,
        pir_self_entry_when_quiet=False,
        pir_retrigger_window_sec=600.0,
        dead_end_hold_sec=2700.0,
        max_ekf_hold_sec=1800.0,
        exterior_entry_door_boost=False,
    ),
    RoomRole.TRANSIT: RoomRoleProfile(
        role=RoomRole.TRANSIT,
        label="Transit / Hallway",
        description="Hallways, stairs, and pass-through foyers that clear rapidly after brief movement.",
        hazard_mult=3.53188,
        quiet_hazard_mult=3.53188,
        clear_camera_decay_mult=1.0,
        allow_pir_latched_hold=False,
        pir_latched_hold_ignores_clear_cam=False,
        pir_self_entry_when_quiet=False,
        pir_retrigger_window_sec=0.0,
        dead_end_hold_sec=0.0,
        max_ekf_hold_sec=0.0,
        exterior_entry_door_boost=False,
    ),
    RoomRole.EXTERIOR_ENTRY: RoomRoleProfile(
        role=RoomRole.EXTERIOR_ENTRY,
        label="Exterior Entry",
        description="Garages, mudrooms, and entryways where exterior door openings trigger immediate occupancy.",
        hazard_mult=0.25,
        quiet_hazard_mult=0.25,
        clear_camera_decay_mult=0.16,
        allow_pir_latched_hold=True,
        pir_latched_hold_ignores_clear_cam=False,
        pir_self_entry_when_quiet=False,
        pir_retrigger_window_sec=600.0,
        dead_end_hold_sec=0.0,
        max_ekf_hold_sec=1800.0,
        exterior_entry_door_boost=True,
    ),
}

_OVERRIDABLE_FLOAT_FIELDS: frozenset[str] = frozenset(
    {
        "hazard_mult",
        "quiet_hazard_mult",
        "clear_camera_decay_mult",
        "pir_retrigger_window_sec",
        "dead_end_hold_sec",
        "max_ekf_hold_sec",
    }
)
_OVERRIDABLE_BOOL_FIELDS: frozenset[str] = frozenset(
    {
        "allow_pir_latched_hold",
        "pir_latched_hold_ignores_clear_cam",
        "pir_self_entry_when_quiet",
        "exterior_entry_door_boost",
    }
)


def parse_room_role(raw: Any) -> RoomRole:
    """Normalize a raw role string into a RoomRole enum (defaulting to STANDARD)."""
    val = str(raw or "").strip().lower()
    for role in RoomRole:
        if val == role.value:
            return role
    return RoomRole.STANDARD


def resolve_room_role_profile(
    role_raw: Any,
    overrides: dict[str, Any] | None = None,
) -> RoomRoleProfile:
    """Return the RoomRoleProfile for `role_raw`, applying validated per-room overrides."""
    base = ROOM_ROLE_PROFILES[parse_room_role(role_raw)]
    if not isinstance(overrides, dict) or not overrides:
        return base

    updates: dict[str, Any] = {}
    for key, val in overrides.items():
        if key in _OVERRIDABLE_FLOAT_FIELDS:
            try:
                num = float(val)
            except (TypeError, ValueError):
                continue
            if num >= 0.0:
                updates[key] = num
        elif key in _OVERRIDABLE_BOOL_FIELDS:
            updates[key] = bool(val)
    return replace(base, **updates) if updates else base


def serialize_room_role_profiles() -> dict[str, dict[str, Any]]:
    """Return all canonical RoomRoleProfile definitions for API and UI consumption."""
    return {role.value: prof.to_dict() for role, prof in ROOM_ROLE_PROFILES.items()}
