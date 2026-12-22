"""Unit tests for per-room Lighting Mode select entity, attributes, and vacancy auto-reset."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.presence_detection_designer.binary_sensor import PresenceBinarySensor
from custom_components.presence_detection_designer.const import (
    CONF_LIGHTING_MODE_AUTO_RESET,
    CONF_ROOM_NAME,
    DATA_STORE,
    DOMAIN,
    ROOM_LIGHTING_MODE_AUTO,
    ROOM_LIGHTING_MODE_OPTIONS,
    ROOM_LIGHTING_MODE_PAUSED,
    ROOM_LIGHTING_MODE_STAY_OFF,
    ROOM_LIGHTING_MODE_STAY_ON,
)
from custom_components.presence_detection_designer.engine.coordinator import RoomPresenceCoordinator
from custom_components.presence_detection_designer.engine.evidence_snapshot import (
    RoomEvidenceSnapshot,
)
from custom_components.presence_detection_designer.select import (
    ExteriorLightingModeSelect,
    FloorLightingModeSelect,
    HouseLightingModeSelect,
    RoomLightingModeSelect,
    async_setup_entry,
    resolve_room_lighting_scope,
)


def _make_coord(mock_hass, *, auto_reset_sec: float = 1800.0) -> RoomPresenceCoordinator:
    return RoomPresenceCoordinator(
        mock_hass,
        "entry_rec_room",
        {
            CONF_ROOM_NAME: "Rec Room",
            CONF_LIGHTING_MODE_AUTO_RESET: auto_reset_sec,
            "trigger_entities": ["binary_sensor.rec_room_motion"],
        },
    )


def test_lighting_mode_flags_and_normalization(mock_hass) -> None:
    coord = _make_coord(mock_hass)
    assert coord.lighting_mode == ROOM_LIGHTING_MODE_AUTO
    assert coord.auto_on_allowed is True
    assert coord.auto_off_allowed is True

    assert coord.set_lighting_mode("stay_off") == ROOM_LIGHTING_MODE_STAY_OFF
    assert coord.auto_on_allowed is False
    assert coord.auto_off_allowed is True

    assert coord.set_lighting_mode("Stay On") == ROOM_LIGHTING_MODE_STAY_ON
    assert coord.auto_on_allowed is True
    assert coord.auto_off_allowed is False

    assert coord.set_lighting_mode("PAUSED") == ROOM_LIGHTING_MODE_PAUSED
    assert coord.auto_on_allowed is False
    assert coord.auto_off_allowed is False

    assert coord.set_lighting_mode("unknown_value") == ROOM_LIGHTING_MODE_AUTO
    assert coord.auto_on_allowed is True
    assert coord.auto_off_allowed is True


def test_lighting_mode_auto_resets_after_vacancy_only(mock_hass) -> None:
    coord = _make_coord(mock_hass, auto_reset_sec=600.0)
    coord.set_lighting_mode(ROOM_LIGHTING_MODE_STAY_OFF)

    # While occupied, auto-reset timer never starts
    coord.state_machine.apply_evidence(
        RoomEvidenceSnapshot(
            active_triggers=frozenset({"binary_sensor.rec_room_motion"}),
            human_present=True,
        )
    )
    assert coord.state_machine.is_present is True
    assert coord.check_lighting_mode_auto_reset(now_ts=1000.0) is False
    assert coord.check_lighting_mode_auto_reset(now_ts=5000.0) is False
    assert coord.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF

    # Once vacant, starts countdown at t=6000 and resets at t=6600
    coord.state_machine.force_clear(reason="test")
    assert coord.check_lighting_mode_auto_reset(now_ts=6000.0) is False
    assert coord.check_lighting_mode_auto_reset(now_ts=6599.0) is False
    assert coord.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF
    assert coord.check_lighting_mode_auto_reset(now_ts=6600.0) is True
    assert coord.lighting_mode == ROOM_LIGHTING_MODE_AUTO


def test_lighting_mode_auto_reset_disabled_by_default(mock_hass) -> None:
    """Manual single-room lighting mode stays sticky by default (auto_reset_sec=0)."""
    coord = RoomPresenceCoordinator(mock_hass, "entry_default", {CONF_ROOM_NAME: "Rec Room"})
    assert coord.lighting_mode_auto_reset_sec == 0.0
    coord.set_lighting_mode(ROOM_LIGHTING_MODE_PAUSED)
    assert coord.check_lighting_mode_auto_reset(now_ts=1000.0) is False
    assert coord.check_lighting_mode_auto_reset(now_ts=999999.0) is False
    assert coord.lighting_mode == ROOM_LIGHTING_MODE_PAUSED


def test_lighting_mode_auto_reset_disabled_when_zero(mock_hass) -> None:
    coord = _make_coord(mock_hass, auto_reset_sec=0.0)
    coord.set_lighting_mode(ROOM_LIGHTING_MODE_PAUSED)
    assert coord.check_lighting_mode_auto_reset(now_ts=1000.0) is False
    assert coord.check_lighting_mode_auto_reset(now_ts=999999.0) is False
    assert coord.lighting_mode == ROOM_LIGHTING_MODE_PAUSED


@pytest.mark.asyncio
async def test_room_lighting_mode_select_entity_and_binary_sensor_attrs(mock_hass) -> None:
    coord = _make_coord(mock_hass)
    mock_hass.data[DOMAIN] = {coord.entry_id: coord}
    entry = SimpleNamespace(entry_id=coord.entry_id)

    added: list = []
    await async_setup_entry(mock_hass, entry, added.extend)
    sel_entities = [e for e in added if isinstance(e, RoomLightingModeSelect)]
    assert len(sel_entities) == 1

    sel = sel_entities[0]
    assert sel.options == list(ROOM_LIGHTING_MODE_OPTIONS)
    assert sel.current_option == ROOM_LIGHTING_MODE_AUTO
    assert sel.icon == "mdi:lightbulb-auto"

    await sel.async_select_option(ROOM_LIGHTING_MODE_STAY_OFF)
    assert sel.current_option == ROOM_LIGHTING_MODE_STAY_OFF
    assert sel.icon == "mdi:lightbulb-off"
    assert sel.extra_state_attributes["auto_on_allowed"] is False
    assert sel.extra_state_attributes["auto_off_allowed"] is True

    # Binary sensor exposes lighting_mode + auto_on_allowed / auto_off_allowed
    sensor = PresenceBinarySensor(coord, coord.entry_id)
    attrs = sensor.extra_state_attributes
    assert attrs["lighting_mode"] == ROOM_LIGHTING_MODE_STAY_OFF
    assert attrs["auto_on_allowed"] is False
    assert attrs["auto_off_allowed"] is True

    # Verify RestoreEntity path
    sel2 = RoomLightingModeSelect(coord, coord.entry_id)
    sel2.async_get_last_state = MagicMock(
        side_effect=lambda: _async_val(SimpleNamespace(state=ROOM_LIGHTING_MODE_PAUSED))
    )
    await sel2.async_added_to_hass()
    assert coord.lighting_mode == ROOM_LIGHTING_MODE_PAUSED


async def _async_val(val):
    return val


@pytest.mark.asyncio
async def test_house_floor_and_exterior_lighting_mode_selectors(mock_hass) -> None:
    """Verify House, Floor, and Exterior lighting selectors cascade cleanly without cross-leakage."""
    floorplan = {
        "floors": [
            {"id": "main", "name": "Main Floor"},
            {"id": "basement", "name": "Basement Level"},
            {"id": "exterior", "name": "Exterior"},
        ],
        "rooms": [
            {"name": "Lounge", "floor": "main"},
            {"name": "Prep Area", "floor": "main"},
            {"name": "Rec Room", "floor": "basement"},
            {"name": "Garage Bay", "floor": "main"},
            {"name": "Patio", "floor": "outside"},
        ],
    }

    c_lounge = RoomPresenceCoordinator(
        mock_hass,
        "e_lounge",
        {CONF_ROOM_NAME: "Lounge", "room_role": "standard", CONF_LIGHTING_MODE_AUTO_RESET: 1800.0},
    )
    c_prep = RoomPresenceCoordinator(
        mock_hass, "e_prep", {CONF_ROOM_NAME: "Prep Area", "room_role": "standard"}
    )
    c_rec = RoomPresenceCoordinator(
        mock_hass, "e_rec", {CONF_ROOM_NAME: "Rec Room", "room_role": "standard"}
    )
    c_garage = RoomPresenceCoordinator(
        mock_hass, "e_garage", {CONF_ROOM_NAME: "Garage Bay", "room_role": "exterior_entry"}
    )
    c_patio = RoomPresenceCoordinator(
        mock_hass, "e_patio", {CONF_ROOM_NAME: "Patio", "room_role": "standard"}
    )

    # Scope resolution keeps exterior_entry and outside rooms out of main floor
    assert resolve_room_lighting_scope("Lounge", c_lounge.config, floorplan) == "main"
    assert resolve_room_lighting_scope("Rec Room", c_rec.config, floorplan) == "basement"
    assert resolve_room_lighting_scope("Garage Bay", c_garage.config, floorplan) == "exterior"
    assert resolve_room_lighting_scope("Patio", c_patio.config, floorplan) == "exterior"

    store = SimpleNamespace(get_floorplan=lambda: floorplan)
    mock_hass.data[DOMAIN] = {
        DATA_STORE: store,
        "e_lounge": c_lounge,
        "e_prep": c_prep,
        "e_rec": c_rec,
        "e_garage": c_garage,
        "e_patio": c_patio,
    }

    added: list = []
    await async_setup_entry(mock_hass, SimpleNamespace(entry_id="e_lounge"), added.extend)

    house_sel = next(e for e in added if isinstance(e, HouseLightingModeSelect))
    ext_sel = next(e for e in added if isinstance(e, ExteriorLightingModeSelect))
    floor_sels = {e._scope_id: e for e in added if isinstance(e, FloorLightingModeSelect)}
    assert set(floor_sels.keys()) == {"main", "basement"}
    assert floor_sels["main"].name == "Main Floor Lighting Mode"
    assert floor_sels["basement"].name == "Basement Level Lighting Mode"

    # 1) Main Floor -> Stay Off affects Lounge & Prep Area, NOT Garage Bay or Rec Room
    await floor_sels["main"].async_select_option(ROOM_LIGHTING_MODE_STAY_OFF)
    assert c_lounge.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF
    assert c_prep.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF
    assert c_garage.lighting_mode == ROOM_LIGHTING_MODE_AUTO
    assert c_rec.lighting_mode == ROOM_LIGHTING_MODE_AUTO
    assert floor_sels["main"].current_option == ROOM_LIGHTING_MODE_STAY_OFF
    assert floor_sels["main"].extra_state_attributes["rooms"] == ["Lounge", "Prep Area"]

    # 2) Exterior -> Stay On affects Garage Bay & Patio only
    await ext_sel.async_select_option(ROOM_LIGHTING_MODE_STAY_ON)
    assert c_garage.lighting_mode == ROOM_LIGHTING_MODE_STAY_ON
    assert c_patio.lighting_mode == ROOM_LIGHTING_MODE_STAY_ON
    assert c_lounge.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF
    assert ext_sel.extra_state_attributes["rooms"] == ["Garage Bay", "Patio"]

    # 3) House -> Paused sets source='house' and does NOT auto-reset on vacancy
    await house_sel.async_select_option(ROOM_LIGHTING_MODE_PAUSED)
    for c in (c_lounge, c_prep, c_rec, c_garage, c_patio):
        assert c.lighting_mode == ROOM_LIGHTING_MODE_PAUSED
        assert c.lighting_mode_source == "house"
        assert c.check_lighting_mode_auto_reset(now_ts=1000.0) is False
        assert c.check_lighting_mode_auto_reset(now_ts=999999.0) is False
        assert c.lighting_mode == ROOM_LIGHTING_MODE_PAUSED

    # 4) Floor -> Stay Off also skips per-room auto-reset
    await floor_sels["main"].async_select_option(ROOM_LIGHTING_MODE_STAY_OFF)
    assert c_lounge.lighting_mode_source == "floor"
    assert c_lounge.check_lighting_mode_auto_reset(now_ts=1000.0) is False
    assert c_lounge.check_lighting_mode_auto_reset(now_ts=999999.0) is False
    assert c_lounge.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF

    # 5) Single-room override restores source='room' and re-enables vacancy auto-reset
    c_lounge.set_lighting_mode(ROOM_LIGHTING_MODE_STAY_OFF, source="room")
    assert c_lounge.lighting_mode_source == "room"
    assert c_lounge.check_lighting_mode_auto_reset(now_ts=1000.0) is False
    assert c_lounge.check_lighting_mode_auto_reset(now_ts=3000.0) is True
    assert c_lounge.lighting_mode == ROOM_LIGHTING_MODE_AUTO

    # 6) House -> Auto resets every room back to Auto
    await house_sel.async_select_option(ROOM_LIGHTING_MODE_AUTO)
    for c in (c_lounge, c_prep, c_rec, c_garage, c_patio):
        assert c.lighting_mode == ROOM_LIGHTING_MODE_AUTO
        assert c.lighting_mode_source == "room"
    assert floor_sels["main"].current_option == ROOM_LIGHTING_MODE_AUTO
    assert ext_sel.current_option == ROOM_LIGHTING_MODE_AUTO
    assert house_sel.current_option == ROOM_LIGHTING_MODE_AUTO


@pytest.mark.asyncio
async def test_set_lighting_mode_service_sticky_and_filters(mock_hass) -> None:
    """set_lighting_mode service supports single/multi-room, floor, and sticky scheduling."""
    from custom_components.presence_detection_designer import async_setup

    c_lounge = RoomPresenceCoordinator(
        mock_hass,
        "e_lounge",
        {CONF_ROOM_NAME: "Lounge", "floor": "main", CONF_LIGHTING_MODE_AUTO_RESET: 1800.0},
    )
    c_bedroom = RoomPresenceCoordinator(
        mock_hass, "e_bed", {CONF_ROOM_NAME: "Master Bedroom", "floor": "upstairs"}
    )
    c_guest = RoomPresenceCoordinator(
        mock_hass, "e_guest", {CONF_ROOM_NAME: "Guest Room", "floor": "upstairs"}
    )
    store = SimpleNamespace(
        get_floorplan=lambda: {
            "rooms": [
                {"name": "Lounge", "floor": "main"},
                {"name": "Master Bedroom", "floor": "upstairs"},
                {"name": "Guest Room", "floor": "upstairs"},
            ]
        },
        async_get_runtime_state=lambda: {},
    )
    mock_hass.data[DOMAIN] = {
        DATA_STORE: store,
        c_lounge.entry_id: c_lounge,
        c_bedroom.entry_id: c_bedroom,
        c_guest.entry_id: c_guest,
    }
    registered: dict[str, object] = {}
    mock_hass.services = SimpleNamespace(
        has_service=lambda dom, svc: svc in registered,
        async_register=lambda dom, svc, handler, **kwargs: registered.setdefault(svc, handler),
    )

    assert await async_setup(mock_hass, {}) is True
    handler = registered["set_lighting_mode"]

    # 1) Sticky single-room list -> source='schedule', skips vacancy auto-reset
    res = await handler(
        SimpleNamespace(
            data={"mode": "Stay Off", "room_name": ["Master Bedroom", "Guest Room"], "sticky": True}
        )
    )
    assert res["mode"] == ROOM_LIGHTING_MODE_STAY_OFF
    assert res["source"] == "schedule"
    assert set(res["updated_rooms"]) == {"Master Bedroom", "Guest Room"}
    assert c_bedroom.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF
    assert c_bedroom.lighting_mode_source == "schedule"
    assert c_bedroom.check_lighting_mode_auto_reset(now_ts=1000.0) is False
    assert c_bedroom.check_lighting_mode_auto_reset(now_ts=999999.0) is False
    assert c_bedroom.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF
    assert c_lounge.lighting_mode == ROOM_LIGHTING_MODE_AUTO

    # 2) Non-sticky single-room -> source='room', auto-resets after vacancy
    await handler(
        SimpleNamespace(data={"mode": "Stay Off", "room_name": "Lounge", "sticky": False})
    )
    assert c_lounge.lighting_mode == ROOM_LIGHTING_MODE_STAY_OFF
    assert c_lounge.lighting_mode_source == "room"
    assert c_lounge.check_lighting_mode_auto_reset(now_ts=1000.0) is False
    assert c_lounge.check_lighting_mode_auto_reset(now_ts=3000.0) is True
    assert c_lounge.lighting_mode == ROOM_LIGHTING_MODE_AUTO

    # 3) Floor filter -> Auto resets upstairs back to Auto
    res_floor = await handler(SimpleNamespace(data={"mode": "Auto", "floor": "upstairs"}))
    assert set(res_floor["updated_rooms"]) == {"Master Bedroom", "Guest Room"}
    assert c_bedroom.lighting_mode == ROOM_LIGHTING_MODE_AUTO
    assert c_guest.lighting_mode == ROOM_LIGHTING_MODE_AUTO


@pytest.mark.asyncio
async def test_group_lighting_selects_reregister_after_owner_entry_unload(mock_hass) -> None:
    """Reloading the room config entry that owns house/exterior/floor selects re-registers them."""
    from unittest.mock import AsyncMock

    from custom_components.presence_detection_designer import async_unload_entry

    mock_hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

    floorplan = {
        "floors": [
            {"id": "main", "name": "Main Floor"},
            {"id": "basement", "name": "Basement Level"},
        ],
        "rooms": [{"name": "Lounge", "floor": "main"}],
    }
    c_lounge = RoomPresenceCoordinator(mock_hass, "e_lounge", {CONF_ROOM_NAME: "Lounge"})
    store = SimpleNamespace(get_floorplan=lambda: floorplan)
    mock_hass.data[DOMAIN] = {DATA_STORE: store, "e_lounge": c_lounge}
    entry = SimpleNamespace(entry_id="e_lounge")

    first_added: list = []
    await async_setup_entry(mock_hass, entry, first_added.extend)
    assert any(isinstance(e, HouseLightingModeSelect) for e in first_added)
    assert any(isinstance(e, ExteriorLightingModeSelect) for e in first_added)
    assert len([e for e in first_added if isinstance(e, FloorLightingModeSelect)]) == 2

    # Unload the owning entry -> ownership must be released
    assert await async_unload_entry(mock_hass, entry) is True
    assert "_house_mode_select_owner" not in mock_hass.data[DOMAIN]
    assert mock_hass.data[DOMAIN].get("_floor_lighting_select_owners") == {}

    # Reload the entry -> house, exterior, and floor selects must be re-registered
    mock_hass.data[DOMAIN]["e_lounge"] = c_lounge
    reload_added: list = []
    await async_setup_entry(mock_hass, entry, reload_added.extend)
    assert any(isinstance(e, HouseLightingModeSelect) for e in reload_added)
    assert any(isinstance(e, ExteriorLightingModeSelect) for e in reload_added)
    assert len([e for e in reload_added if isinstance(e, FloorLightingModeSelect)]) == 2
