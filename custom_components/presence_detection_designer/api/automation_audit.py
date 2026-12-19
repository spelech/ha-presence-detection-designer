"""Read-only Automation Completeness Audit for PDD live diagnostics.

Inspects Home Assistant ``automation.*`` and ``light.*`` states (plus optional
area/entity registries and coordinator ``monitored_actuator_entities``) to flag
configured PDD rooms that have controllable lights/actuators but are missing
matching entry-lighting or auto-off automations, or where a matching automation
is currently disabled (``off`` / ``unavailable`` / ``unknown``).

Strictly read-only and resilient to mocked Home Assistant registries/states.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_AUTO_OFF_MARKERS: tuple[str, ...] = (
    "auto_off",
    "turn_off",
    "lights_off",
    "light_off",
    "vacant",
    "vacancy",
    "unoccupied",
    "no_presence",
    "no_occupancy",
    "cleared",
    "absence",
    "empty",
    "off_when_vacant",
    "off_on_vacant",
    "off_on_clear",
    "presence_off",
    "occupancy_off",
    "shutoff",
    "shut_off",
)

_ENTRY_ON_MARKERS: tuple[str, ...] = (
    "entry",
    "turn_on",
    "lights_on",
    "light_on",
    "occupied",
    "arrival",
    "arrive",
    "enter",
    "welcome",
    "on_presence",
    "on_occupied",
    "on_motion",
    "presence_on",
    "occupancy_on",
    "auto_on",
)

_COMBINED_LIGHTING_MARKERS: tuple[str, ...] = (
    "presence_light",
    "presence_lighting",
    "occupancy_light",
    "occupancy_lighting",
    "pdd_light",
    "pdd_lighting",
    "motion_light",
    "motion_lighting",
    "smart_light",
    "smart_lighting",
)

_CONTEXT_KEYWORDS: tuple[str, ...] = (
    "presence",
    "occupancy",
    "pdd",
    "light",
    "lights",
    "lighting",
    "lamp",
    "motion",
)

_ACTUATOR_PREFIXES: tuple[str, ...] = (
    "light.",
    "switch.",
    "fan.",
    "cover.",
    "media_player.",
)


def slugify_room_name(name: str) -> str:
    """Return a Home Assistant entity-style slug for a room name."""
    return _NON_ALNUM_RE.sub("_", str(name or "").strip().lower()).strip("_")


def _contains_token_seq(haystack_slug: str, needle_slug: str) -> bool:
    """Return True if ``needle_slug`` appears on underscore token boundaries in ``haystack_slug``."""
    if not haystack_slug or not needle_slug:
        return False
    return f"_{needle_slug}_" in f"_{haystack_slug}_"


def _safe_states_for_domain(hass: Any, domain: str) -> list[Any]:
    """Read states for a single domain safely from ``hass.states``."""
    states = getattr(hass, "states", None)
    if states is None:
        return []
    async_all = getattr(states, "async_all", None)
    if not callable(async_all):
        return []
    prefix = f"{domain}."
    try:
        raw = async_all(domain)
    except TypeError:
        try:
            raw = async_all()
        except Exception:  # noqa: BLE001
            return []
    except Exception:  # noqa: BLE001
        return []

    if not isinstance(raw, (list, tuple, set)):
        return []
    out: list[Any] = []
    for st in raw:
        eid = getattr(st, "entity_id", None)
        if isinstance(eid, str) and eid.startswith(prefix):
            out.append(st)
    return out


def _collect_registry_area_maps(hass: Any) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(entity_area_map, area_name_to_id)`` safely from HA registries."""
    entity_area_map: dict[str, str] = {}
    area_name_to_id: dict[str, str] = {}
    if hass is None:
        return entity_area_map, area_name_to_id

    try:
        from homeassistant.helpers import (
            area_registry as ar,
        )
        from homeassistant.helpers import (
            device_registry as dr,
        )
        from homeassistant.helpers import (
            entity_registry as er,
        )

        area_reg = ar.async_get(hass)
        if area_reg is not None and callable(getattr(area_reg, "async_list_areas", None)):
            areas = area_reg.async_list_areas()
            if isinstance(areas, (list, tuple, set)):
                for area in areas:
                    aid = getattr(area, "id", None)
                    aname = getattr(area, "name", None)
                    if isinstance(aid, str) and aid:
                        area_name_to_id[slugify_room_name(aid)] = aid
                        if isinstance(aname, str) and aname:
                            area_name_to_id[slugify_room_name(aname)] = aid

        dev_reg = dr.async_get(hass)
        ent_reg = er.async_get(hass)
        entities = getattr(ent_reg, "entities", None)
        if isinstance(entities, Mapping):
            for eid, entry in entities.items():
                if not isinstance(eid, str):
                    continue
                if getattr(entry, "disabled_by", None) is not None:
                    continue
                aid = getattr(entry, "area_id", None)
                if not isinstance(aid, str) or not aid:
                    dev_id = getattr(entry, "device_id", None)
                    if (
                        isinstance(dev_id, str)
                        and dev_id
                        and dev_reg is not None
                        and callable(getattr(dev_reg, "async_get", None))
                    ):
                        dev = dev_reg.async_get(dev_id)
                        dev_aid = getattr(dev, "area_id", None) if dev is not None else None
                        if isinstance(dev_aid, str) and dev_aid:
                            aid = dev_aid
                if isinstance(aid, str) and aid:
                    entity_area_map[eid] = aid
    except Exception:  # noqa: BLE001
        pass

    return entity_area_map, area_name_to_id


def _resolve_room_area_id(
    coord: Any, room_slug: str, area_name_to_id: dict[str, str]
) -> str | None:
    """Resolve the HA area_id associated with a room coordinator."""
    raw_aid = getattr(coord, "area_id", None)
    if isinstance(raw_aid, str) and raw_aid.strip():
        return raw_aid.strip()
    cfg = getattr(coord, "config", None)
    if isinstance(cfg, dict):
        cfg_aid = cfg.get("area_id")
        if isinstance(cfg_aid, str) and cfg_aid.strip():
            return cfg_aid.strip()
    return area_name_to_id.get(room_slug)


def _collect_room_lights_and_actuators(
    coord: Any,
    room_slug: str,
    room_area_id: str | None,
    light_states: list[Any],
    entity_area_map: dict[str, str],
) -> list[str]:
    """Return sorted deduplicated light/actuator entity IDs belonging to a room."""
    found: set[str] = set()

    monitored = getattr(coord, "monitored_actuator_entities", None)
    if isinstance(monitored, (list, tuple, set)):
        for eid in monitored:
            if isinstance(eid, str) and eid.startswith(_ACTUATOR_PREFIXES):
                found.add(eid)

    cfg = getattr(coord, "config", None)
    if isinstance(cfg, dict):
        custom_actuators = cfg.get("actuator_entities")
        if isinstance(custom_actuators, (list, tuple, set)):
            for eid in custom_actuators:
                if isinstance(eid, str) and eid.startswith(_ACTUATOR_PREFIXES):
                    found.add(eid)

    if room_area_id:
        for eid, aid in entity_area_map.items():
            if aid == room_area_id and eid.startswith("light."):
                found.add(eid)

    for st in light_states:
        eid = st.entity_id
        if room_area_id and entity_area_map.get(eid) == room_area_id:
            found.add(eid)
            continue
        obj_slug = slugify_room_name(eid.split(".", 1)[1])
        attrs = getattr(st, "attributes", None)
        fname = attrs.get("friendly_name", "") if isinstance(attrs, dict) else ""
        fname_slug = slugify_room_name(fname) if isinstance(fname, str) else ""
        if _contains_token_seq(obj_slug, room_slug) or _contains_token_seq(fname_slug, room_slug):
            found.add(eid)

    return sorted(found)


def _classify_automation_roles(text_slug: str) -> tuple[bool, bool]:
    """Classify a room-matched automation into ``(is_entry_on, is_auto_off)``."""
    is_off = any(_contains_token_seq(text_slug, m) for m in _AUTO_OFF_MARKERS)
    is_on = any(_contains_token_seq(text_slug, m) for m in _ENTRY_ON_MARKERS)

    has_context = any(_contains_token_seq(text_slug, kw) for kw in _CONTEXT_KEYWORDS)
    if has_context:
        if not is_off and _contains_token_seq(text_slug, "off"):
            is_off = True
        if not is_on and _contains_token_seq(text_slug, "on"):
            is_on = True

    if not is_on and not is_off:
        if any(_contains_token_seq(text_slug, m) for m in _COMBINED_LIGHTING_MARKERS):
            return True, True
        has_presence = any(
            _contains_token_seq(text_slug, kw) for kw in ("presence", "occupancy", "pdd")
        )
        has_light = any(
            _contains_token_seq(text_slug, kw) for kw in ("light", "lights", "lighting")
        )
        if has_presence and has_light:
            return True, True

    return is_on, is_off


def build_automation_audit(
    hass: Any,
    coordinators: list[tuple[str, Any]],
) -> dict[str, Any]:
    """Audit PDD room coordinators against HA ``light.*`` and ``automation.*`` states."""
    entity_area_map, area_name_to_id = _collect_registry_area_maps(hass)
    light_states = _safe_states_for_domain(hass, "light")
    automation_states = _safe_states_for_domain(hass, "automation")

    # Precompute searchable metadata for each automation once.
    auto_records: list[dict[str, Any]] = []
    for st in automation_states:
        eid = st.entity_id
        state_val = str(getattr(st, "state", "") or "").strip().lower()
        attrs = getattr(st, "attributes", None)
        if not isinstance(attrs, dict):
            attrs = {}
        obj_part = eid.split(".", 1)[1]
        fname = str(attrs.get("friendly_name") or "")
        alias = str(attrs.get("alias") or "")
        auto_id = str(attrs.get("id") or "")
        combined_slug = slugify_room_name(f"{obj_part} {fname} {alias} {auto_id}")
        auto_records.append(
            {
                "entity_id": eid,
                "enabled": state_val == "on",
                "state": state_val or "unknown",
                "area_id": entity_area_map.get(eid),
                "text_slug": combined_slug,
            }
        )

    rooms_audit: dict[str, dict[str, Any]] = {}
    flagged_rooms: list[dict[str, Any]] = []
    healthy_count = 0

    for entry_id, coord in coordinators:
        rname = str(getattr(coord, "room_name", entry_id))
        room_slug = slugify_room_name(rname)
        presence_eid = f"binary_sensor.{room_slug}_presence"
        room_area_id = _resolve_room_area_id(coord, room_slug, area_name_to_id)

        lights_and_actuators = _collect_room_lights_and_actuators(
            coord, room_slug, room_area_id, light_states, entity_area_map
        )

        entry_autos: list[str] = []
        auto_off_autos: list[str] = []
        active_entry_autos: list[str] = []
        active_auto_off_autos: list[str] = []
        disabled_autos: list[str] = []

        for rec in auto_records:
            matches_room = bool(
                (room_area_id and rec["area_id"] == room_area_id)
                or _contains_token_seq(rec["text_slug"], room_slug)
            )
            if not matches_room:
                continue
            is_entry, is_off = _classify_automation_roles(rec["text_slug"])
            if not is_entry and not is_off:
                continue

            eid = rec["entity_id"]
            if is_entry:
                entry_autos.append(eid)
                if rec["enabled"]:
                    active_entry_autos.append(eid)
            if is_off:
                auto_off_autos.append(eid)
                if rec["enabled"]:
                    active_auto_off_autos.append(eid)
            if not rec["enabled"] and eid not in disabled_autos:
                disabled_autos.append(eid)

        issues: list[str] = []
        if not lights_and_actuators:
            status = "no_lights_or_actuators"
        else:
            if not entry_autos:
                issues.append("missing_entry_lighting")
            elif not active_entry_autos:
                issues.append("disabled_entry_lighting")

            if not auto_off_autos:
                issues.append("missing_auto_off")
            elif not active_auto_off_autos:
                issues.append("disabled_auto_off")

            if disabled_autos and not any(i.startswith("disabled_") for i in issues):
                issues.append("disabled_automation")

            if issues:
                status = "incomplete"
            else:
                status = "ok"
                healthy_count += 1

        room_report: dict[str, Any] = {
            "entry_id": str(entry_id),
            "room_name": rname,
            "presence_entity_id": presence_eid,
            "status": status,
            "issues": issues,
            "lights_and_actuators": lights_and_actuators,
            "entry_automations": sorted(set(entry_autos)),
            "auto_off_automations": sorted(set(auto_off_autos)),
            "disabled_automations": sorted(set(disabled_autos)),
        }
        rooms_audit[rname] = room_report
        if issues:
            flagged_rooms.append(room_report)

    return {
        "audited_rooms": len(rooms_audit),
        "healthy_rooms": healthy_count,
        "flagged_count": len(flagged_rooms),
        "flagged_rooms": flagged_rooms,
        "rooms": rooms_audit,
    }
