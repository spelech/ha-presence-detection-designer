"""Unit tests for per-room Lighting Mode select entity, attributes, and vacancy auto-reset."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.presence_detection_designer.binary_sensor import PresenceBinarySensor
from custom_components.presence_detection_designer.const import (
    CONF_LIGHTING_MODE_AUTO_RESET,
    CONF_ROOM_NAME,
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
    RoomLightingModeSelect,
    async_setup_entry,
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
