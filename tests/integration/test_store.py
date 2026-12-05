"""Unit tests for the native .storage manager (PDDStore)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from custom_components.presence_detection_designer.const import (
    CONF_BAYESIAN_PRIOR,
    CONF_BAYESIAN_THRESHOLD,
    CONF_LLM_API_KEY,
    CONF_LLM_API_URL,
    CONF_LLM_MODEL,
    CONF_LLM_PROVIDER_TYPE,
    CONF_MODE,
    CONF_ROOM_NAME,
    MAX_ROOM_REVISIONS,
    Mode,
)
from custom_components.presence_detection_designer.store import (
    PDDStore,
    async_get_store,
)

pytestmark = pytest.mark.requirement("STORE-01", category="STORE", req_type="PositiveFeature")


@pytest.mark.anyio
async def test_store_load_and_config_entry_sync(mock_hass):
    """Test PDDStore initializes default structure and syncs existing ConfigEntries."""
    entry = MagicMock()
    entry.entry_id = "entry_office"
    entry.data = {
        CONF_ROOM_NAME: "Office",
        CONF_MODE: str(Mode.OPEN),
        CONF_LLM_API_URL: "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        CONF_LLM_API_KEY: "test-secret-key",
        CONF_LLM_MODEL: "gemini-2.5-flash",
        CONF_LLM_PROVIDER_TYPE: "vision_api",
    }
    entry.options = {CONF_BAYESIAN_THRESHOLD: 0.78}
    mock_hass.config_entries.async_entries = MagicMock(return_value=[entry])

    store = await async_get_store(mock_hass)
    # Calling async_get_store again returns the exact same singleton
    assert await async_get_store(mock_hass) is store

    office = store.get_room("entry_office")
    assert office is not None
    assert office[CONF_ROOM_NAME] == "Office"
    assert office[CONF_BAYESIAN_THRESHOLD] == 0.78
    assert store.global_settings["llm_api_key"] == "test-secret-key"
    assert store.global_settings["llm_model"] == "gemini-2.5-flash"


@pytest.mark.anyio
async def test_store_revisions_and_rollback(mock_hass):
    """Test saving room revisions, capping at MAX_ROOM_REVISIONS, and rolling back."""
    store = PDDStore(mock_hass)
    await store.async_load()

    initial_cfg = {
        CONF_ROOM_NAME: "Master Bedroom",
        CONF_MODE: str(Mode.BOUNDED),
        CONF_BAYESIAN_PRIOR: 0.22,
        CONF_BAYESIAN_THRESHOLD: 0.75,
    }
    await store.async_save_room("entry_mb", initial_cfg, note="Initial setup")
    assert store.get_revisions("entry_mb") == []

    # Saving identical config does not add a duplicate revision
    await store.async_save_room("entry_mb", initial_cfg, note="No-op save")
    assert store.get_revisions("entry_mb") == []

    # Push 18 revisions and verify cap at MAX_ROOM_REVISIONS (15)
    for idx in range(1, 19):
        updated = dict(initial_cfg)
        updated[CONF_BAYESIAN_THRESHOLD] = round(0.50 + idx * 0.01, 2)
        await store.async_save_room("entry_mb", updated, note=f"Tune #{idx}")

    revs = store.get_revisions("entry_mb")
    assert len(revs) == MAX_ROOM_REVISIONS
    # Most recent revision (before #18 was applied) had threshold from #17 (0.67)
    assert revs[0]["config"][CONF_BAYESIAN_THRESHOLD] == 0.67
    assert revs[0]["note"] == "Tune #18"

    # Rollback to index 0 (restores 0.67 and records 0.68 in revision history)
    restored = await store.async_rollback_room("entry_mb", 0)
    assert restored[CONF_BAYESIAN_THRESHOLD] == 0.67
    assert store.get_room("entry_mb")[CONF_BAYESIAN_THRESHOLD] == 0.67
    revs_after = store.get_revisions("entry_mb")
    assert revs_after[0]["config"][CONF_BAYESIAN_THRESHOLD] == 0.68

    # Out-of-bounds rollback raises ValueError
    with pytest.raises(ValueError, match="out of range"):
        await store.async_rollback_room("entry_mb", 99)


@pytest.mark.anyio
async def test_store_global_settings_and_remove_room(mock_hass):
    """Test updating global settings (string and list BLE trackers) and removing rooms."""
    store = PDDStore(mock_hass)
    await store.async_load()

    await store.async_save_room("entry_temp", {CONF_ROOM_NAME: "Temp"})
    await store.async_save_room("entry_temp", {CONF_ROOM_NAME: "Temp 2"})
    assert store.get_room("entry_temp") is not None
    assert len(store.get_revisions("entry_temp")) == 1

    await store.async_remove_room("entry_temp")
    assert store.get_room("entry_temp") is None
    assert store.get_revisions("entry_temp") == []

    gs = await store.async_update_global_settings(
        {
            "llm_model": "gemini-2.5-pro",
            "ble_trackers": "sensor.phone_a_ble, sensor.tablet_b_ble",
        }
    )
    assert gs["llm_model"] == "gemini-2.5-pro"
    assert gs["ble_trackers"] == ["sensor.phone_a_ble", "sensor.tablet_b_ble"]

    gs2 = await store.async_update_global_settings({"ble_trackers": ["sensor.watch_ble"]})
    assert gs2["ble_trackers"] == ["sensor.watch_ble"]

    # Verify notification and negative_space_enabled global settings persist
    gs3 = await store.async_update_global_settings(
        {
            "notifications_enabled": True,
            "notify_service": "notify.mobile_app_phone",
            "notify_target": "phone",
            "negative_space_enabled": False,
        }
    )
    assert gs3["notifications_enabled"] is True
    assert gs3["notify_service"] == "notify.mobile_app_phone"
    assert gs3["notify_target"] == "phone"
    assert gs3["negative_space_enabled"] is False
    assert gs["ble_decider_enabled"] is False

    gs4 = await store.async_update_global_settings(
        {"ble_decider_enabled": True, "designer_ui_enabled": False}
    )
    assert gs4["ble_decider_enabled"] is True
    assert gs4["designer_ui_enabled"] is False


def test_hmm_cache_invalidates_on_room_config_and_floorplan_changes(mock_hass):
    """Updating sustaining_conditions or floorplan details rebuilds HMM without restart."""
    store = PDDStore(mock_hass)
    floorplan = {
        "floors": [{"id": "main", "name": "Main"}],
        "rooms": [
            {"name": "Living Room", "floor": "main", "x": 0, "y": 0, "width": 200, "height": 200},
            {"name": "Office", "floor": "main", "x": 200, "y": 0, "width": 200, "height": 200},
        ],
        "connections": [{"from_room": "Living Room", "to_room": "Office"}],
        "cameras": [],
        "sensors": [
            {
                "entity_id": "binary_sensor.lr_motion",
                "host_room": "Living Room",
                "floor": "main",
                "sensor_type": "pir_motion",
                "x": 50,
                "y": 50,
            }
        ],
    }
    room_configs = {
        "Living Room": {
            "mode": "open",
            "trigger_entities": ["binary_sensor.lr_motion"],
            "sustaining_conditions": [
                {
                    "entity_id": "media_player.living_room_tv",
                    "operator": "equals",
                    "state": "on",
                }
            ],
            "connected_rooms": ["Office"],
        },
        "Office": {
            "mode": "open",
            "trigger_entities": [],
            "sustaining_conditions": [],
            "connected_rooms": ["Living Room"],
        },
    }

    hmm1 = store.get_or_create_hmm_engine(floorplan, room_configs)
    # Identical inputs return the cached engine
    assert store.get_or_create_hmm_engine(floorplan, room_configs) is hmm1

    # Mark Office occupied to verify live beliefs are preserved across topology rebuilds
    hmm1.occupied["Office"] = True
    hmm1.log_odds["Office"] = 2.5

    states = {"media_player.living_room_tv": "on"}
    snaps1 = hmm1.step(now_ts=1000.0, state_getter=states.get)
    assert snaps1["Living Room"].sustaining_active is True
    assert "sustain:media_player.living_room_tv" in snaps1["Living Room"].active_drivers

    # Clear sustaining_conditions on Living Room (same room keys, same sensor/camera counts)
    updated_configs = {
        "Living Room": {
            **room_configs["Living Room"],
            "sustaining_conditions": [],
        },
        "Office": dict(room_configs["Office"]),
    }
    hmm2 = store.get_or_create_hmm_engine(floorplan, updated_configs)
    assert hmm2 is not hmm1
    # Unrelated room belief state is preserved
    assert hmm2.occupied["Office"] is True
    assert hmm2.log_odds["Office"] == pytest.approx(hmm1.log_odds["Office"])

    # Next HMM step immediately drops the removed sustain:* driver without HA restart
    snaps2 = hmm2.step(now_ts=1002.0, state_getter=states.get)
    assert snaps2["Living Room"].sustaining_active is False
    assert "sustain:media_player.living_room_tv" not in snaps2["Living Room"].active_drivers

    # Modifying sensor details in-place (same len(sensors)) also invalidates the cache
    updated_floorplan = {
        **floorplan,
        "sensors": [
            {
                **floorplan["sensors"][0],
                "entity_id": "binary_sensor.lr_motion_v2",
                "x": 120,
            }
        ],
    }
    hmm3 = store.get_or_create_hmm_engine(updated_floorplan, updated_configs)
    assert hmm3 is not hmm2
