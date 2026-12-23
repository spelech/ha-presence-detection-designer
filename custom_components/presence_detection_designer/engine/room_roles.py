"""Declarative room role profiles and entity capability definitions for PDD."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime, tzinfo
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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


def normalize_hhmm(raw: Any, default: str) -> str:
    """Normalize a time string into 24-hour 'HH:MM' format, falling back to `default`."""
    text = str(raw or "").strip()
    parts = text.split(":")
    if len(parts) >= 2:
        try:
            hour = int(parts[0])
            minute = int(parts[1])
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return f"{hour:02d}:{minute:02d}"
        except (TypeError, ValueError):
            pass
    return default


def _parse_hhmm_minutes(hhmm: str, default: str) -> int:
    norm = normalize_hhmm(hhmm, default)
    h, m = norm.split(":")
    return int(h) * 60 + int(m)


def resolve_hass_timezone(hass: Any | None) -> tzinfo | None:
    """Resolve Home Assistant's configured local timezone, if available."""
    tz_name = getattr(getattr(hass, "config", None), "time_zone", None) if hass else None
    if isinstance(tz_name, str) and tz_name.strip():
        try:
            return ZoneInfo(tz_name.strip())
        except ZoneInfoNotFoundError:
            return None
    return None


def is_in_sleep_schedule(
    now_ts: float,
    start_hhmm: str,
    end_hhmm: str,
    tz: tzinfo | None = None,
) -> bool:
    """Return True when `now_ts` falls inside the [start, end) local time window."""
    start_min = _parse_hhmm_minutes(start_hhmm, "22:00")
    end_min = _parse_hhmm_minutes(end_hhmm, "07:00")
    if start_min == end_min:
        return False
    dt = (
        datetime.fromtimestamp(float(now_ts), tz=tz)
        if tz is not None
        else datetime.fromtimestamp(float(now_ts)).astimezone()
    )
    cur_min = dt.hour * 60 + dt.minute
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def is_sleep_mode_active(
    global_settings: Mapping[str, Any] | None,
    *,
    now_ts: float | None = None,
    tz: tzinfo | None = None,
    hass: Any | None = None,
) -> bool:
    """Return True when Sleep Mode is manually enabled or within the active sleep schedule."""
    if not isinstance(global_settings, Mapping):
        return False
    if bool(global_settings.get("sleep_mode_enabled", False)):
        return True
    if not bool(global_settings.get("sleep_schedule_enabled", False)):
        return False
    ts = float(now_ts if now_ts is not None else time.time())
    eff_tz = tz if tz is not None else resolve_hass_timezone(hass)
    return is_in_sleep_schedule(
        ts,
        str(global_settings.get("sleep_schedule_start") or "22:00"),
        str(global_settings.get("sleep_schedule_end") or "07:00"),
        tz=eff_tz,
    )
