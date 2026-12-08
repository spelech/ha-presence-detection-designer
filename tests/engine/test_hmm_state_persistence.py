"""Tests for retaining HMM & coordinator occupancy across config reloads and HA reboots."""

from __future__ import annotations

import copy
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.presence_detection_designer.const import (
    DATA_STORE,
    DOMAIN,
    EVENT_PRESENCE_TRANSITION,
    OccupancyState,
)
from custom_components.presence_detection_designer.engine.coordinator import (
    RoomPresenceCoordinator,
)
from custom_components.presence_detection_designer.engine.coordinator_dispatch import (
    evaluate_coordinator_hmm,
    seed_coordinator_from_hmm_state,
)
from custom_components.presence_detection_designer.engine.hmm_engine import HouseHMMEngine
from custom_components.presence_detection_designer.engine.hmm_topology import (
    _L_PRIOR,
    HouseTopologyModel,
)
from custom_components.presence_detection_designer.store import PDDStore
from tests.golden.floorplan_snapshot import HOUSE_ROOM_CONFIGS, load_golden_floorplan


def _make_fake_hass(tmp_path: Path, states: dict[str, str] | None = None) -> SimpleNamespace:
    state_map = states or {}
    fired_events: list[tuple[str, dict[str, Any]]] = []

    def _get_state(eid: str) -> SimpleNamespace | None:
        val = state_map.get(eid)
        if val is None:
            return None
        return SimpleNamespace(state=val, attributes={}, last_updated=None, last_changed=None)

    bus = SimpleNamespace(
        async_fire=lambda ev, data=None: fired_events.append((ev, dict(data or {}))),
        async_listen_once=MagicMock(),
    )
    return SimpleNamespace(
        config=SimpleNamespace(config_dir=str(tmp_path)),
        data={DOMAIN: {}},
        states=SimpleNamespace(get=_get_state),
        bus=bus,
        async_create_task=MagicMock(),
        _fired_events=fired_events,
    )


def test_hmm_export_and_restore_state_fresh_and_stale() -> None:
    """HouseHMMEngine exports and restores fresh belief state, and rejects stale snapshots."""
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    topo = HouseTopologyModel(fp, cfgs)

    now = 1_796_700_000.0
    hmm1 = HouseHMMEngine(topology=topo)
    hmm1.occupied["Master Bedroom"] = True
    hmm1.log_odds["Master Bedroom"] = 4.2
    hmm1.entered_at["Master Bedroom"] = now - 300.0
    hmm1.last_human_phys_ts["Master Bedroom"] = now - 15.0
    hmm1.entry_confirmed["Master Bedroom"] = True

    exported = hmm1.export_state(now_ts=now)
    assert exported["saved_at"] == now
    assert exported["rooms"]["Master Bedroom"]["occupied"] is True
    assert exported["rooms"]["Master Bedroom"]["log_odds"] == pytest.approx(4.2, abs=1e-4)

    # Fresh restore (60s later, e.g. HA reboot) succeeds
    hmm2 = HouseHMMEngine(topology=topo)
    restored_count = hmm2.restore_state(exported, now_ts=now + 60.0, max_age_sec=3600.0)
    assert restored_count >= 1
    assert hmm2.occupied["Master Bedroom"] is True
    assert hmm2.log_odds["Master Bedroom"] == pytest.approx(4.2, abs=1e-4)
    assert hmm2.entry_confirmed["Master Bedroom"] is True
    snap = hmm2.get_snapshot("Master Bedroom")
    assert snap is not None
    assert snap.is_occupied is True

    # Stale snapshot (> max_age_sec, e.g. multi-hour outage) fails vacant safely
    hmm3 = HouseHMMEngine(topology=topo)
    assert hmm3.restore_state(exported, now_ts=now + 7200.0, max_age_sec=3600.0) == 0
    assert hmm3.occupied["Master Bedroom"] is False
    assert hmm3.log_odds["Master Bedroom"] == pytest.approx(_L_PRIOR, abs=1e-4)

    # Bad future timestamp (> 5 min in future) is rejected
    hmm4 = HouseHMMEngine(topology=topo)
    assert hmm4.restore_state(exported, now_ts=now - 600.0, max_age_sec=3600.0) == 0
    assert hmm4.occupied["Master Bedroom"] is False

    # NaN / corrupt numeric fields fall back safely without raising or pinning to _L_MAX
    corrupt = copy.deepcopy(exported)
    corrupt["rooms"]["Master Bedroom"]["log_odds"] = float("nan")
    corrupt["rooms"]["Master Bedroom"]["entered_at"] = "bad_value"
    hmm5 = HouseHMMEngine(topology=topo)
    assert hmm5.restore_state(corrupt, now_ts=now + 10.0, max_age_sec=3600.0) >= 1
    assert hmm5.log_odds["Master Bedroom"] == pytest.approx(_L_PRIOR, abs=1e-4)
    assert hmm5.entered_at["Master Bedroom"] == -1e9


@pytest.mark.asyncio
async def test_config_reload_retains_occupancy_without_fake_transition(tmp_path: Path) -> None:
    """Recreating a RoomPresenceCoordinator on config reload must NOT fire a fake off->on event."""
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    now = time.time()

    hass = _make_fake_hass(
        tmp_path,
        {
            "media_player.master_bedroom_tv_androidtv": "playing",
            "binary_sensor.master_bed_person_occupancy": "on",
        },
    )
    store = PDDStore(hass)
    store._store = SimpleNamespace(async_load=AsyncMock(return_value=None), async_save=AsyncMock())
    store._data["floorplan"] = fp
    store._data["rooms"] = {
        f"entry_{i}": copy.deepcopy(r) for i, r in enumerate(HOUSE_ROOM_CONFIGS)
    }
    hass.data[DOMAIN][DATA_STORE] = store

    # Pre-occupy Master Bedroom in the live house HMM
    hmm = store.get_or_create_hmm_engine(fp, cfgs, now_ts=now)
    hmm.occupied["Master Bedroom"] = True
    hmm.log_odds["Master Bedroom"] = 4.6
    hmm.entered_at["Master Bedroom"] = now - 600.0
    hmm.last_human_phys_ts["Master Bedroom"] = now - 5.0
    hmm.entry_confirmed["Master Bedroom"] = True
    hmm.rebuild_snapshots(now_ts=now)

    # Simulate config entry reload: brand-new coordinator created with updated trigger_entities
    updated_cfg = copy.deepcopy(cfgs["Master Bedroom"])
    updated_cfg["trigger_entities"] = list(updated_cfg.get("trigger_entities", [])) + [
        "binary_sensor.master_bedroom_entryway_person_occupancy"
    ]
    coord = RoomPresenceCoordinator(hass, "entry_mb", updated_cfg)
    hass.data[DOMAIN]["entry_mb"] = coord

    seeded = seed_coordinator_from_hmm_state(coord, now_ts=now)
    assert seeded is True
    assert coord.state_machine.state == OccupancyState.OCCUPIED_CONFIRMED
    assert coord.state_machine.is_present is True
    assert coord._previous_presence is True

    # Stepping the HMM on the next tick must NOT fire a fake vacant -> occupied transition
    evaluate_coordinator_hmm(coord, now_ts=now + 1.0)
    coord.async_update_listeners()
    transition_events = [e for e in hass._fired_events if e[0] == EVENT_PRESENCE_TRANSITION]
    assert transition_events == []


@pytest.mark.asyncio
async def test_ha_reboot_restores_persisted_hmm_state_without_fake_transition(
    tmp_path: Path,
) -> None:
    """Persisted runtime_state restores occupied rooms on cold HA boot with zero fake transitions."""
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    now = time.time()

    saved_disk: dict[str, Any] = {}

    async def _fake_save(data: dict[str, Any]) -> None:
        saved_disk.clear()
        saved_disk.update(copy.deepcopy(data))

    async def _fake_load() -> dict[str, Any]:
        return copy.deepcopy(saved_disk)

    # --- Pre-reboot HA instance ---
    hass1 = _make_fake_hass(tmp_path, {"media_player.master_bedroom_tv_androidtv": "playing"})
    store1 = PDDStore(hass1)
    store1._store = SimpleNamespace(async_load=_fake_load, async_save=_fake_save)
    store1._data["floorplan"] = fp
    store1._data["rooms"] = {
        f"entry_{i}": copy.deepcopy(r) for i, r in enumerate(HOUSE_ROOM_CONFIGS)
    }
    hass1.data[DOMAIN][DATA_STORE] = store1

    hmm1 = store1.get_or_create_hmm_engine(fp, cfgs, now_ts=now)
    hmm1.occupied["Master Bedroom"] = True
    hmm1.log_odds["Master Bedroom"] = 4.6
    hmm1.entered_at["Master Bedroom"] = now - 900.0
    hmm1.last_human_phys_ts["Master Bedroom"] = now - 10.0
    hmm1.entry_confirmed["Master Bedroom"] = True

    await store1.async_save_runtime_state(now_ts=now)
    assert "hmm" in saved_disk.get("runtime_state", {})

    # --- Post-reboot HA instance (fresh PDDStore loaded from disk, hmm_engine is None) ---
    hass2 = _make_fake_hass(tmp_path, {"media_player.master_bedroom_tv_androidtv": "playing"})
    store2 = PDDStore(hass2)
    store2._store = SimpleNamespace(async_load=_fake_load, async_save=_fake_save)
    await store2.async_load()
    assert store2.hmm_engine is None
    hass2.data[DOMAIN][DATA_STORE] = store2

    coord2 = RoomPresenceCoordinator(hass2, "entry_mb", copy.deepcopy(cfgs["Master Bedroom"]))
    hass2.data[DOMAIN]["entry_mb"] = coord2

    seeded = seed_coordinator_from_hmm_state(coord2, now_ts=now + 45.0)
    assert seeded is True
    assert coord2.state_machine.state == OccupancyState.OCCUPIED_CONFIRMED
    assert coord2.state_machine.is_present is True
    assert coord2._previous_presence is True

    # Next tick after boot stays occupied with ZERO fake off -> on transition
    evaluate_coordinator_hmm(coord2, now_ts=now + 46.0)
    coord2.async_update_listeners()
    transition_events = [e for e in hass2._fired_events if e[0] == EVENT_PRESENCE_TRANSITION]
    assert transition_events == []


@pytest.mark.asyncio
async def test_multi_room_cold_boot_does_not_thrash_hmm_or_wipe_unloaded_room(
    tmp_path: Path,
) -> None:
    """Booting 15 other rooms before Master Bedroom must not rebuild HMM or drain Master Bedroom."""
    fp = load_golden_floorplan()
    cfgs = {r["room_name"]: dict(r) for r in HOUSE_ROOM_CONFIGS}
    now = time.time()

    saved_disk: dict[str, Any] = {}

    async def _fake_save(data: dict[str, Any]) -> None:
        saved_disk.clear()
        saved_disk.update(copy.deepcopy(data))

    async def _fake_load() -> dict[str, Any]:
        return copy.deepcopy(saved_disk)

    # Pre-reboot: Master Bedroom occupied at moderate log_odds=1.0 with TV playing
    hass1 = _make_fake_hass(tmp_path, {"media_player.master_bedroom_tv_androidtv": "playing"})
    store1 = PDDStore(hass1)
    store1._store = SimpleNamespace(async_load=_fake_load, async_save=_fake_save)
    store1._data["floorplan"] = fp
    store1._data["rooms"] = {
        f"entry_{i}": copy.deepcopy(r) for i, r in enumerate(HOUSE_ROOM_CONFIGS)
    }
    hass1.data[DOMAIN][DATA_STORE] = store1

    hmm1 = store1.get_or_create_hmm_engine(fp, cfgs, now_ts=now)
    hmm1.occupied["Master Bedroom"] = True
    hmm1.log_odds["Master Bedroom"] = 1.0
    hmm1.entered_at["Master Bedroom"] = now - 600.0
    hmm1.last_human_phys_ts["Master Bedroom"] = now - 10.0
    hmm1.entry_confirmed["Master Bedroom"] = True
    await store1.async_save_runtime_state(now_ts=now)

    # Post-reboot: boot ALL other rooms first, calling seed + async_refresh_all_states() on each
    hass2 = _make_fake_hass(tmp_path, {"media_player.master_bedroom_tv_androidtv": "playing"})
    store2 = PDDStore(hass2)
    store2._store = SimpleNamespace(async_load=_fake_load, async_save=_fake_save)
    await store2.async_load()
    hass2.data[DOMAIN][DATA_STORE] = store2

    other_rooms = [r for r in HOUSE_ROOM_CONFIGS if r["room_name"] != "Master Bedroom"]
    first_hmm_ref = None
    for idx, rcfg in enumerate(other_rooms):
        eid = f"entry_other_{idx}"
        c = RoomPresenceCoordinator(hass2, eid, copy.deepcopy(rcfg))
        hass2.data[DOMAIN][eid] = c
        seed_coordinator_from_hmm_state(c, now_ts=now + 30.0)
        if first_hmm_ref is None:
            first_hmm_ref = store2.hmm_engine
        c.async_refresh_all_states()
        # Same HMM instance throughout boot (zero rebuild thrashing!)
        assert store2.hmm_engine is first_hmm_ref

    # Now boot Master Bedroom last -> must STILL be occupied with zero fake transitions
    mb_coord = RoomPresenceCoordinator(hass2, "entry_mb", copy.deepcopy(cfgs["Master Bedroom"]))
    hass2.data[DOMAIN]["entry_mb"] = mb_coord
    assert seed_coordinator_from_hmm_state(mb_coord, now_ts=now + 30.0) is True
    assert mb_coord.state_machine.is_present is True
    assert mb_coord._previous_presence is True
    mb_coord.async_refresh_all_states()
    assert mb_coord.state_machine.is_present is True
    transition_events = [e for e in hass2._fired_events if e[0] == EVENT_PRESENCE_TRANSITION]
    assert transition_events == []
