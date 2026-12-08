"""Unit tests for PDD read-only automation completeness audit and explain_room fallbacks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from custom_components.presence_detection_designer.api.automation_audit import (
    build_automation_audit,
)
from custom_components.presence_detection_designer.api.mcp_view import (
    async_dispatch_mcp_tool,
)
from custom_components.presence_detection_designer.api.pdd_service_read import (
    explain_room,
    get_live_diagnostics,
)
from custom_components.presence_detection_designer.const import DATA_STORE, DOMAIN
from custom_components.presence_detection_designer.engine.coordinator import RoomPresenceCoordinator
from custom_components.presence_detection_designer.engine.state_machine import (
    RoomPresenceStateMachine,
)
from custom_components.presence_detection_designer.spatial.resident_presence import (
    ResidentPresenceResolver,
)
from custom_components.presence_detection_designer.spatial.spatial_topology import (
    get_default_floorplan,
)


@dataclass
class _FakeState:
    entity_id: str
    state: str
    attributes: dict[str, Any] = field(default_factory=dict)


class _FakeStates:
    def __init__(self, states: list[_FakeState]) -> None:
        self._states = {s.entity_id: s for s in states}

    def get(self, eid: str) -> _FakeState | None:
        return self._states.get(eid)

    def async_all(self, domain: str | None = None) -> list[_FakeState]:
        if not domain:
            return list(self._states.values())
        return [s for k, s in self._states.items() if k.startswith(f"{domain}.")]


class _FakeStore:
    def __init__(self) -> None:
        self.global_settings: dict[str, Any] = {
            "guest_mode_enabled": False,
            "auto_guest_mode_enabled": False,
            "ble_trackers": [],
        }
        self.rooms: dict[str, Any] = {}
        self.resident_resolver = ResidentPresenceResolver()
        self.ble_hub = None

    def get_floorplan(self) -> dict[str, Any]:
        return get_default_floorplan()

    async def async_save(self) -> None:
        return None


def _make_coord(
    room_name: str,
    *,
    area_id: str | None = None,
    monitored_actuators: list[str] | None = None,
) -> MagicMock:
    coord = MagicMock(spec=RoomPresenceCoordinator)
    coord.room_name = room_name
    coord.area_id = area_id
    coord.monitored_actuator_entities = list(monitored_actuators or [])
    coord.config = {
        "room_name": room_name,
        "area_id": area_id,
        "trigger_entities": [],
        "sustaining_conditions": [],
    }
    coord.state_machine = RoomPresenceStateMachine(room_name)
    coord.last_hmm_snapshot = None
    return coord


def _make_hass(
    coords: dict[str, MagicMock],
    states: list[_FakeState],
) -> tuple[MagicMock, _FakeStore]:
    store = _FakeStore()
    hass = MagicMock()
    hass.states = _FakeStates(states)
    hass.data = {
        DOMAIN: {
            DATA_STORE: store,
            **coords,
        }
    }
    return hass, store


def test_automation_audit_healthy_missing_auto_off_and_disabled():
    """Audit flags missing auto-off and disabled automations while passing healthy rooms."""
    kitchen = _make_coord("Kitchen")
    laundry = _make_coord("Laundry Room")
    office = _make_coord("Office")
    hallway = _make_coord("Hallway")
    pantry = _make_coord("Pantry")

    states = [
        # Kitchen: healthy with split entry + auto-off automations
        _FakeState("light.kitchen_overhead", "off", {"friendly_name": "Kitchen Overhead"}),
        _FakeState(
            "automation.kitchen_entry_lighting",
            "on",
            {"friendly_name": "Kitchen Entry Lighting"},
        ),
        _FakeState(
            "automation.kitchen_lights_auto_off",
            "on",
            {"friendly_name": "Kitchen Lights Auto Off"},
        ),
        # Laundry Room: has light + entry lighting, missing auto-off
        _FakeState("light.laundry_room_ceiling", "on", {"friendly_name": "Laundry Room Ceiling"}),
        _FakeState(
            "automation.laundry_room_entry_lights",
            "on",
            {"friendly_name": "Laundry Room Entry Lights"},
        ),
        # Office: has light + entry on, but auto-off is disabled ("off")
        _FakeState("light.office_lamp", "off", {"friendly_name": "Office Lamp"}),
        _FakeState(
            "automation.office_entry_lighting",
            "on",
            {"friendly_name": "Office Entry Lighting"},
        ),
        _FakeState(
            "automation.office_lights_auto_off",
            "off",
            {"friendly_name": "Office Lights Auto Off"},
        ),
        # Hallway: healthy with combined presence lighting automation
        _FakeState("light.hallway_sconces", "off", {"friendly_name": "Hallway Sconces"}),
        _FakeState(
            "automation.hallway_presence_lighting",
            "on",
            {"friendly_name": "Hallway Presence Lighting"},
        ),
        # Pantry: no lights or monitored actuators -> not flagged
    ]

    hass, store = _make_hass(
        {
            "e_kitchen": kitchen,
            "e_laundry": laundry,
            "e_office": office,
            "e_hallway": hallway,
            "e_pantry": pantry,
        },
        states,
    )

    diag = get_live_diagnostics(hass, store)
    audit = diag["automation_audit"]

    assert audit["audited_rooms"] == 5
    assert audit["healthy_rooms"] == 2
    assert audit["flagged_count"] == 2

    # Healthy split room
    assert audit["rooms"]["Kitchen"]["status"] == "ok"
    assert audit["rooms"]["Kitchen"]["issues"] == []
    assert audit["rooms"]["Kitchen"]["presence_entity_id"] == "binary_sensor.kitchen_presence"
    assert audit["rooms"]["Kitchen"]["entry_automations"] == ["automation.kitchen_entry_lighting"]
    assert audit["rooms"]["Kitchen"]["auto_off_automations"] == [
        "automation.kitchen_lights_auto_off"
    ]

    # Healthy combined room
    assert audit["rooms"]["Hallway"]["status"] == "ok"
    assert audit["rooms"]["Hallway"]["issues"] == []

    # Missing auto-off
    assert audit["rooms"]["Laundry Room"]["status"] == "incomplete"
    assert audit["rooms"]["Laundry Room"]["issues"] == ["missing_auto_off"]
    assert (
        audit["rooms"]["Laundry Room"]["presence_entity_id"]
        == "binary_sensor.laundry_room_presence"
    )

    # Disabled auto-off
    assert audit["rooms"]["Office"]["status"] == "incomplete"
    assert audit["rooms"]["Office"]["issues"] == ["disabled_auto_off"]
    assert audit["rooms"]["Office"]["disabled_automations"] == ["automation.office_lights_auto_off"]

    # No lights or actuators -> not applicable, not flagged
    assert audit["rooms"]["Pantry"]["status"] == "no_lights_or_actuators"
    assert audit["rooms"]["Pantry"]["issues"] == []

    flagged_names = {r["room_name"] for r in audit["flagged_rooms"]}
    assert flagged_names == {"Laundry Room", "Office"}


def test_automation_audit_respects_room_filter_and_monitored_actuators():
    """Filtering get_live_diagnostics by room_name audits only that room, using monitored actuators."""
    bedroom = _make_coord(
        "Master Bedroom",
        monitored_actuators=["light.bedside_lamps", "fan.master_ceiling_fan"],
    )
    garage = _make_coord("Garage", monitored_actuators=["light.garage_overhead"])

    hass, store = _make_hass(
        {"e_mb": bedroom, "e_gar": garage},
        states=[],
    )

    diag = get_live_diagnostics(hass, store, room_name="Master Bedroom")
    audit = diag["automation_audit"]

    assert audit["audited_rooms"] == 1
    assert list(audit["rooms"].keys()) == ["Master Bedroom"]
    assert audit["flagged_count"] == 1
    mb_report = audit["rooms"]["Master Bedroom"]
    assert mb_report["issues"] == ["missing_entry_lighting", "missing_auto_off"]
    assert "light.bedside_lamps" in mb_report["lights_and_actuators"]
    assert "fan.master_ceiling_fan" in mb_report["lights_and_actuators"]


def test_automation_audit_uses_area_registry_and_handles_missing_states():
    """Area-associated lights are discovered via registries and mocked/broken states never crash."""
    study = _make_coord("Study", area_id="area_study")
    hass, _store = _make_hass({"e_study": study}, states=[])

    fake_area = MagicMock(id="area_study", name="Study")
    fake_area_reg = MagicMock()
    fake_area_reg.async_list_areas.return_value = [fake_area]

    fake_ent = MagicMock(area_id="area_study", device_id=None, disabled_by=None)
    fake_ent_reg = MagicMock()
    fake_ent_reg.entities = {"light.desk_bar": fake_ent}

    fake_dev_reg = MagicMock()

    with (
        patch("homeassistant.helpers.area_registry.async_get", return_value=fake_area_reg),
        patch("homeassistant.helpers.entity_registry.async_get", return_value=fake_ent_reg),
        patch("homeassistant.helpers.device_registry.async_get", return_value=fake_dev_reg),
    ):
        audit = build_automation_audit(hass, [("e_study", study)])

    assert audit["flagged_count"] == 1
    assert audit["rooms"]["Study"]["lights_and_actuators"] == ["light.desk_bar"]
    assert audit["rooms"]["Study"]["issues"] == ["missing_entry_lighting", "missing_auto_off"]

    # Resilient when hass.states is None
    hass.states = None
    audit_no_states = build_automation_audit(hass, [("e_study", study)])
    assert audit_no_states["audited_rooms"] == 1


@pytest.mark.asyncio
async def test_explain_room_uses_build_natural_language_explanation_and_alias():
    """pdd_explain_room uses build_natural_language_explanation and supports safe fallbacks."""
    coord = _make_coord("Living Room")
    hass, store = _make_hass({"e_lr": coord}, states=[])

    # State machine exposes both build_natural_language_explanation and legacy alias
    assert (
        coord.state_machine.get_natural_language_explanation()
        == coord.state_machine.build_natural_language_explanation()
    )

    res = await async_dispatch_mcp_tool(
        hass, store, "pdd_explain_room", {"room_name": "Living Room"}
    )
    assert res["explanation"] == coord.state_machine.build_natural_language_explanation()
    assert res["room_name"] == "Living Room"

    # Safe fallback if a state machine object only provides bayesian_summary
    minimal_sm = MagicMock(
        spec=["is_present", "state", "bayesian_probability_pct", "bayesian_summary"]
    )
    minimal_sm.is_present = True
    minimal_sm.state = "occupied"
    minimal_sm.bayesian_probability_pct = 92.5
    minimal_sm.bayesian_summary = "Occupied via fallback summary"
    coord.state_machine = minimal_sm

    fallback_res = explain_room(hass, store, room_name="Living Room")
    assert fallback_res["explanation"] == "Occupied via fallback summary"
