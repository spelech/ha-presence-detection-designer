"""Test Presence Detection Designer Coordinator and Entities."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.presence_detection_designer.binary_sensor import (
    PresenceBinarySensor,
)
from custom_components.presence_detection_designer.button import (
    VerifyPresenceButton,
)
from custom_components.presence_detection_designer.const import (
    CONF_BOUNDARY_ENTITIES,
    CONF_EXTEND_TIMEOUT,
    CONF_GRACE_TIMEOUT,
    CONF_INACTIVITY_TIMEOUT,
    CONF_LLM_ENABLED,
    CONF_MODE,
    CONF_PIR_VALIDATION_ENABLED,
    CONF_ROOM_NAME,
    CONF_SUSTAINING_CONDITIONS,
    CONF_TRIGGER_ENTITIES,
    DOMAIN,
    Mode,
    OccupancyState,
)
from custom_components.presence_detection_designer.engine.coordinator import (
    RoomPresenceCoordinator,
)
from custom_components.presence_detection_designer.switch import (
    PresenceOverrideSwitch,
)


@pytest.fixture
def mock_hass():
    """Mock Home Assistant instance."""
    hass = MagicMock()
    hass.bus = MagicMock()
    hass.states = MagicMock()
    hass.data = {DOMAIN: {}}
    return hass


@pytest.fixture
def sample_config():
    """Sample room config."""
    return {
        CONF_ROOM_NAME: "Living Room",
        CONF_MODE: Mode.OPEN,
        CONF_BOUNDARY_ENTITIES: [],
        CONF_TRIGGER_ENTITIES: ["binary_sensor.lr_motion"],
        CONF_PIR_VALIDATION_ENABLED: False,
        CONF_SUSTAINING_CONDITIONS: [
            {"entity_id": "media_player.lr_tv", "operator": "equals", "state": "playing"}
        ],
        CONF_INACTIVITY_TIMEOUT: 60,
        CONF_GRACE_TIMEOUT: 30,
        CONF_EXTEND_TIMEOUT: 120,
        CONF_LLM_ENABLED: False,
    }


def test_coordinator_init(mock_hass, sample_config):
    """Test coordinator initialization and default state."""
    coord = RoomPresenceCoordinator(mock_hass, "entry_123", sample_config)
    assert coord.room_name == "Living Room"
    assert coord.state_machine.is_present is False
    assert coord.state_machine.state == OccupancyState.VACANT


@pytest.mark.requirement("ENTITY-01", category="ENTITY", req_type="PositiveFeature")
@pytest.mark.requirement("ENTITY-02", category="ENTITY", req_type="PositiveFeature")
@pytest.mark.requirement("ENTITY-03", category="ENTITY", req_type="PositiveFeature")
def test_entities_mapping(mock_hass, sample_config):
    """Test binary_sensor, button, and switch bindings."""
    coord = RoomPresenceCoordinator(mock_hass, "entry_123", sample_config)

    sensor = PresenceBinarySensor(coord, "entry_123")
    assert sensor.is_on is False
    assert sensor.name == "Living Room Presence"
    assert sensor.unique_id == "entry_123_presence"
    attrs = sensor.extra_state_attributes
    assert attrs["mode"] == Mode.OPEN
    assert attrs["occupancy_state"] == OccupancyState.VACANT
    assert attrs["is_cooling_down"] is False
    assert attrs["cooling_remaining_sec"] == 0
    assert "state_reason" in attrs
    assert attrs["verified_by"] == "none"
    assert isinstance(attrs["transition_history"], list)

    btn = VerifyPresenceButton(coord, "entry_123")
    assert btn.name == "Living Room Verify Presence"
    assert btn.unique_id == "entry_123_verify"

    switch = PresenceOverrideSwitch(coord, "entry_123")
    assert switch.name == "Living Room Presence Override"
    assert switch.unique_id == "entry_123_override"
    assert switch.is_on is False


@pytest.mark.asyncio
async def test_switch_override_toggle(mock_hass, sample_config):
    """Test toggling the override switch."""
    coord = RoomPresenceCoordinator(mock_hass, "entry_123", sample_config)
    sensor = PresenceBinarySensor(coord, "entry_123")
    switch = PresenceOverrideSwitch(coord, "entry_123")

    await switch.async_turn_on()
    assert switch.is_on is True
    assert sensor.is_on is True
    assert sensor.extra_state_attributes["occupancy_state"] == OccupancyState.OVERRIDE
    assert sensor.extra_state_attributes["verified_by"] == "manual_override"

    await switch.async_turn_off()
    assert switch.is_on is False
    assert sensor.is_on is False


@pytest.mark.requirement("ENTITY-04", category="ENTITY", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_component_lifecycle_and_services(mock_hass, sample_config):
    """Test async_setup, services, async_setup_entry, and unload."""
    from custom_components.presence_detection_designer import (
        async_setup,
        async_setup_entry,
        async_unload_entry,
        async_update_options,
    )
    from custom_components.presence_detection_designer.binary_sensor import (
        async_setup_entry as async_setup_binary_sensor,
    )
    from custom_components.presence_detection_designer.button import (
        async_setup_entry as async_setup_button,
    )
    from custom_components.presence_detection_designer.switch import (
        async_setup_entry as async_setup_switch,
    )

    registered_services = {}

    def mock_register(domain, service, handler):
        registered_services[f"{domain}.{service}"] = handler

    mock_hass.services = MagicMock()
    mock_hass.services.has_service = MagicMock(return_value=False)
    mock_hass.services.async_register = mock_register

    # 1. Component setup
    assert await async_setup(mock_hass, {}) is True
    assert "presence_detection_designer.verify_presence" in registered_services
    assert "presence_detection_designer.force_refresh" in registered_services

    # 2. Config entry setup
    mock_entry = MagicMock()
    mock_entry.entry_id = "test_entry"
    mock_entry.data = sample_config
    mock_entry.options = {}
    mock_hass.config_entries = MagicMock()
    mock_hass.config_entries.async_forward_entry_setups = AsyncMock(return_value=None)
    mock_hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    mock_hass.config_entries.async_reload = AsyncMock()

    assert await async_setup_entry(mock_hass, mock_entry) is True
    coord = mock_hass.data[DOMAIN]["test_entry"]

    # Test platform setup functions
    added_entities = []
    from custom_components.presence_detection_designer.select import (
        async_setup_entry as async_setup_select,
    )

    await async_setup_binary_sensor(mock_hass, mock_entry, lambda ents: added_entities.extend(ents))
    await async_setup_button(mock_hass, mock_entry, lambda ents: added_entities.extend(ents))
    await async_setup_switch(mock_hass, mock_entry, lambda ents: added_entities.extend(ents))
    await async_setup_select(mock_hass, mock_entry, lambda ents: added_entities.extend(ents))
    assert len(added_entities) == 10

    # Button press
    btn = [e for e in added_entities if isinstance(e, VerifyPresenceButton)][0]
    coord.async_manual_verify = AsyncMock()
    await btn.async_press()
    coord.async_manual_verify.assert_called_once()

    # Trigger services
    call_mock = MagicMock()
    call_mock.data = {"entry_id": "test_entry"}
    coord.async_manual_verify.reset_mock()
    await registered_services["presence_detection_designer.verify_presence"](call_mock)
    coord.async_manual_verify.assert_called_once()

    await registered_services["presence_detection_designer.force_refresh"](call_mock)

    # Coordinator event handlers (bind camera trigger on the room for immediate HMM confirmation)
    import time

    from custom_components.presence_detection_designer.engine.coordinator_dispatch import (
        evaluate_coordinator_hmm,
    )

    coord.config[CONF_TRIGGER_ENTITIES] = ["binary_sensor.lr_person_occupancy"]
    mock_hass.data[DOMAIN]["_store"]._hmm_sig = None
    mock_hass.states.get = lambda eid: (
        MagicMock(state="on") if eid == "binary_sensor.lr_person_occupancy" else None
    )
    trigger_event = MagicMock()
    trigger_event.data = {
        "entity_id": "binary_sensor.lr_person_occupancy",
        "new_state": MagicMock(state="on"),
    }
    coord._handle_trigger_change(trigger_event)
    evaluate_coordinator_hmm(coord, now_ts=time.time() + 2.0)
    evaluate_coordinator_hmm(coord, now_ts=time.time() + 4.0)
    assert coord.state_machine.is_present is True

    boundary_event = MagicMock()
    boundary_event.data = {"entity_id": "binary_sensor.door", "new_state": MagicMock(state="on")}
    coord._handle_boundary_change(boundary_event)

    condition_event = MagicMock()
    coord._handle_condition_change(condition_event)

    # Options update
    await async_update_options(mock_hass, mock_entry)
    mock_hass.config_entries.async_reload.assert_called_with("test_entry")

    # Unload entry
    assert await async_unload_entry(mock_hass, mock_entry) is True
    assert "test_entry" not in mock_hass.data[DOMAIN]


@pytest.mark.asyncio
async def test_setup_entry_assigns_area_using_async_get_device_by_identifier(
    mock_hass, sample_config
):
    """Verify HA 2027.8+ compatibility: async_setup_entry prefers async_get_device_by_identifier over deprecated async_get_device."""
    from unittest.mock import patch

    from custom_components.presence_detection_designer import async_setup_entry
    from custom_components.presence_detection_designer.const import CONF_AREA_ID

    config_with_area = {**sample_config, CONF_AREA_ID: "living_room_area"}
    mock_entry = MagicMock()
    mock_entry.entry_id = "test_entry_area"
    mock_entry.data = config_with_area
    mock_entry.options = {}

    mock_hass.config_entries = MagicMock()
    mock_hass.config_entries.async_forward_entry_setups = AsyncMock(return_value=None)

    mock_device = MagicMock()
    mock_device.id = "dev_room_1"
    mock_device.area_id = None

    mock_dev_reg = MagicMock()
    mock_dev_reg.async_get_device_by_identifier = MagicMock(return_value=mock_device)
    mock_dev_reg.async_get_device = MagicMock(
        side_effect=AssertionError("async_get_device is deprecated in HA 2027.8+")
    )
    mock_dev_reg.async_update_device = MagicMock()

    with patch(
        "homeassistant.helpers.device_registry.async_get",
        return_value=mock_dev_reg,
    ):
        assert await async_setup_entry(mock_hass, mock_entry) is True

    mock_dev_reg.async_get_device_by_identifier.assert_called_once_with(
        (DOMAIN, "test_entry_area"), "test_entry_area"
    )
    mock_dev_reg.async_update_device.assert_called_once_with(
        "dev_room_1", area_id="living_room_area"
    )


@pytest.mark.asyncio
async def test_house_guest_mode_switch_and_occupancy_mode_select(mock_hass):
    """Verify HouseGuestModeSwitch and HouseOccupancyModeSelect toggle mode, store, and register once."""
    from custom_components.presence_detection_designer.select import (
        HOUSE_MODE_OPTIONS,
        HouseOccupancyModeSelect,
    )
    from custom_components.presence_detection_designer.select import (
        async_setup_entry as async_setup_select,
    )
    from custom_components.presence_detection_designer.spatial.house_perimeter import (
        get_house_perimeter_tracker,
    )
    from custom_components.presence_detection_designer.store import PDDStore
    from custom_components.presence_detection_designer.switch import HouseGuestModeSwitch
    from custom_components.presence_detection_designer.switch import (
        async_setup_entry as async_setup_switch,
    )

    store = PDDStore(mock_hass)
    store._loaded = True
    store._data["global_settings"].update(
        {
            "guest_mode_enabled": True,
            "house_occupancy_mode": "guest",
            "house_occupant_count": 2,
        }
    )
    store.async_save = AsyncMock(return_value=None)

    mock_coord = MagicMock()
    mock_coord.room_name = "Living Room"
    mock_hass.data[DOMAIN] = {"_store": store, "entry_1": mock_coord}

    tracker = get_house_perimeter_tracker(mock_hass)
    tracker.set_house_mode("guest", persist=False, notify_digest=False)

    # Single-registration guard across multiple room entries
    sw_added = []
    sel_added = []
    entry1 = MagicMock(entry_id="entry_1")
    entry2 = MagicMock(entry_id="entry_1")
    await async_setup_switch(mock_hass, entry1, sw_added.extend)
    await async_setup_switch(mock_hass, entry2, sw_added.extend)
    await async_setup_select(mock_hass, entry1, sel_added.extend)
    await async_setup_select(mock_hass, entry2, sel_added.extend)

    guest_switches = [e for e in sw_added if isinstance(e, HouseGuestModeSwitch)]
    mode_selects = [e for e in sel_added if isinstance(e, HouseOccupancyModeSelect)]
    assert len(guest_switches) == 1
    assert len(mode_selects) == 1

    sw = guest_switches[0]
    sel = mode_selects[0]
    sw.hass = mock_hass
    sel.hass = mock_hass
    sw.entity_id = "switch.house_guest_mode"
    sel.entity_id = "select.house_occupancy_mode"
    sw.async_write_ha_state = MagicMock()
    sel.async_write_ha_state = MagicMock()
    await sw.async_added_to_hass()
    await sel.async_added_to_hass()

    assert sw.is_on is True
    assert sel.current_option == "guest"
    assert sel.options == HOUSE_MODE_OPTIONS

    # Turning off Guest Mode switch restores occupied mode and clears guest_mode_enabled
    await sw.async_turn_off()
    assert sw.is_on is False
    assert sel.current_option == "occupied"
    assert store.global_settings["guest_mode_enabled"] is False

    # Selecting guest via HouseOccupancyModeSelect turns Guest Mode switch back on
    await sel.async_select_option("guest")
    assert sw.is_on is True
    assert sel.current_option == "guest"
    assert store.global_settings["guest_mode_enabled"] is True

    # Selecting vacant clears guest_mode_enabled
    await sel.async_select_option("vacant")
    assert sw.is_on is False
    assert sel.current_option == "vacant"
    assert store.global_settings["guest_mode_enabled"] is False

    await sw.async_will_remove_from_hass()
    await sel.async_will_remove_from_hass()
