"""Native Home Assistant .storage persistence repository for Presence Detection Designer."""

from __future__ import annotations

import asyncio
import copy
import datetime
import hashlib
import json
import logging
import time
from typing import Any

try:
    from homeassistant.helpers.storage import Store

    if type(Store).__name__ == "MagicMock":
        raise ImportError
except Exception:  # noqa: BLE001

    class Store:  # type: ignore[no-redef]
        """In-memory fallback Store when running outside Home Assistant."""

        def __init__(self, hass: Any, version: int, key: str) -> None:
            self.hass = hass
            self.version = version
            self.key = key
            self._mem: dict[str, Any] | None = None

        async def async_load(self) -> dict[str, Any] | None:
            return copy.deepcopy(self._mem)

        async def async_save(self, data: dict[str, Any]) -> None:
            self._mem = copy.deepcopy(data)


from .const import (
    DATA_STORE,
    DOMAIN,
    MAX_ROOM_REVISIONS,
    MAX_TIMELINE_EVENTS,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .engine.hmm_engine import DEFAULT_HMM_PARAMS, HouseHMMEngine, HouseTopologyModel
from .spatial.ble_kalman_tracker import HouseEKFManager
from .spatial.ble_scanner_hub import NativeBLEScannerHub
from .spatial.floorplan_presets import (
    merge_device_presets,
    normalize_device_preset,
)
from .spatial.resident_presence import ResidentPresenceResolver
from .spatial.spatial_topology import get_default_floorplan
from .store_defaults import (
    DEFAULT_GLOBAL_SETTINGS,
    _default_store_data,
    _normalize_store_payload,
)

__all__ = [
    "DEFAULT_GLOBAL_SETTINGS",
    "PDDStore",
    "_default_store_data",
    "_normalize_store_payload",
    "async_get_store",
]

_LOGGER = logging.getLogger(__name__)

_HMM_FLOORPLAN_KEYS: tuple[str, ...] = (
    "rooms",
    "connections",
    "cameras",
    "sensors",
    "floor_wall_segments",
)

_HMM_ROOM_CONFIG_KEYS: tuple[str, ...] = (
    "sustaining_conditions",
    "trigger_entities",
    "boundary_entities",
    "mode",
    "connected_rooms",
    "num_doorways",
    "bayesian_observations",
    "camera_entity",
    "edge_vision_entities",
    "lighting_confidence_threshold",
    "room_role",
    "role_overrides",
    "pet_entities",
    "shade_entities",
    "sunlit_subzones",
)


def _compute_hmm_signature(
    floorplan: dict[str, Any],
    room_configs: dict[str, dict[str, Any]],
    raw_params: Any,
) -> str:
    """Return deterministic SHA-256 digest of all HMM topology-relevant inputs."""
    fp_sig: dict[str, Any] = {
        "floors": [
            str(fl.get("id", "")) for fl in (floorplan.get("floors") or []) if isinstance(fl, dict)
        ],
    }
    for key in _HMM_FLOORPLAN_KEYS:
        fp_sig[key] = floorplan.get(key)

    rooms_sig: dict[str, dict[str, Any]] = {}
    for room_name in sorted(room_configs.keys()):
        cfg = room_configs.get(room_name)
        if isinstance(cfg, dict):
            rooms_sig[str(room_name)] = {k: cfg.get(k) for k in _HMM_ROOM_CONFIG_KEYS}
        else:
            rooms_sig[str(room_name)] = {}

    params_sig = (
        sorted((str(k), float(v)) for k, v in raw_params.items())
        if isinstance(raw_params, dict)
        else []
    )
    payload = {
        "floorplan": fp_sig,
        "rooms": rooms_sig,
        "params": params_sig,
    }
    canonical = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PDDStore:
    """Persist and retrieve .storage state for Presence Detection Designer."""

    def __init__(self, hass: Any) -> None:
        self.hass = hass
        self._store: Any = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._data: dict[str, Any] = _default_store_data()
        self._loaded: bool = False
        self.ekf_manager: HouseEKFManager = HouseEKFManager()
        self.ble_hub: NativeBLEScannerHub = NativeBLEScannerHub()
        self.resident_resolver: ResidentPresenceResolver = ResidentPresenceResolver()
        self.hmm_engine: HouseHMMEngine | None = None
        self._hmm_sig: Any = None
        self._ble_ranges_provider: Any = None
        self._save_locks: dict[int, asyncio.Lock] = {}
        self._last_runtime_save_ts: float = 0.0

    def snapshot_runtime_state(self, now_ts: float | None = None) -> dict[str, Any]:
        """Capture current live HMM belief state into store._data['runtime_state']."""
        rt = self._data.setdefault("runtime_state", {})
        if not isinstance(rt, dict):
            rt = {}
            self._data["runtime_state"] = rt
        if self.hmm_engine is not None:
            rt["hmm"] = self.hmm_engine.export_state(now_ts=now_ts)
        return rt

    async def async_save_runtime_state(self, now_ts: float | None = None) -> None:
        """Snapshot and immediately persist live HMM state to .storage."""
        if self.hmm_engine is None:
            return
        self.snapshot_runtime_state(now_ts=now_ts)
        self._last_runtime_save_ts = float(now_ts if now_ts is not None else time.time())
        await self.async_save()

    def schedule_runtime_state_save(
        self,
        *,
        min_interval_sec: float = 15.0,
        now_ts: float | None = None,
    ) -> None:
        """Debounced async persistence of runtime HMM state on occupancy changes."""
        now = float(now_ts if now_ts is not None else time.time())
        self.snapshot_runtime_state(now_ts=now)
        if (now - self._last_runtime_save_ts) < float(min_interval_sec):
            return
        self._last_runtime_save_ts = now
        if self.hass and hasattr(self.hass, "async_create_task"):
            coro = self.async_save()
            self.hass.async_create_task(coro)
            if (
                type(self.hass.async_create_task).__name__ == "MagicMock"
                and getattr(self.hass.async_create_task, "side_effect", None) is None
                and hasattr(coro, "close")
            ):
                coro.close()

    def get_or_create_hmm_engine(
        self,
        floorplan: dict[str, Any],
        room_configs: dict[str, dict[str, Any]],
        *,
        now_ts: float | None = None,
    ) -> HouseHMMEngine:
        """Return house-wide Coupled Log-Odds HMM engine, rebuilding if topology changed."""
        raw_params = self.global_settings.get("hmm_params")
        sig = _compute_hmm_signature(floorplan, room_configs, raw_params)
        if self.hmm_engine is None or self._hmm_sig != sig:
            prev_hmm = self.hmm_engine
            topo = HouseTopologyModel(floorplan, room_configs)
            params = dict(DEFAULT_HMM_PARAMS)
            if isinstance(raw_params, dict):
                params.update({str(k): float(v) for k, v in raw_params.items()})
            new_hmm = HouseHMMEngine(topology=topo, params=params)
            if prev_hmm is not None:
                for room in topo.tracked_rooms:
                    if room in prev_hmm.log_odds:
                        new_hmm.log_odds[room] = prev_hmm.log_odds[room]
                        new_hmm.occupied[room] = prev_hmm.occupied[room]
                        new_hmm.entered_at[room] = prev_hmm.entered_at[room]
                        new_hmm.last_human_phys_ts[room] = prev_hmm.last_human_phys_ts[room]
                        new_hmm.cam_active_ever[room] = prev_hmm.cam_active_ever[room]
                        new_hmm.last_fresh_trigger_ts[room] = prev_hmm.last_fresh_trigger_ts[room]
                        new_hmm.ambiguity_dwell_sec[room] = prev_hmm.ambiguity_dwell_sec[room]
                        new_hmm.entry_confirmed[room] = prev_hmm.entry_confirmed[room]
                        new_hmm.fast_correction_clear[room] = prev_hmm.fast_correction_clear[room]
                new_hmm._last_decay_ts = prev_hmm._last_decay_ts
                new_hmm._prev_states = dict(prev_hmm._prev_states)
                new_hmm._last_rise_ts = dict(prev_hmm._last_rise_ts)
                new_hmm._last_dog_ts = dict(prev_hmm._last_dog_ts)
                new_hmm._last_shade_move_ts = dict(prev_hmm._last_shade_move_ts)
                new_hmm._last_door_open_ts = dict(prev_hmm._last_door_open_ts)
                new_hmm.rebuild_snapshots(now_ts=now_ts)
            else:
                saved_rt = self._data.get("runtime_state")
                if isinstance(saved_rt, dict) and isinstance(saved_rt.get("hmm"), dict):
                    new_hmm.restore_state(saved_rt["hmm"], now_ts=now_ts)
            self.hmm_engine = new_hmm
            self._hmm_sig = sig
        return self.hmm_engine

    async def async_load(self) -> dict[str, Any]:
        """Load .storage data and synchronize any existing ConfigEntries."""
        try:
            stored = await self._store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not load .storage/%s: %s", STORAGE_KEY, err)
            stored = None

        stored, dirty = _normalize_store_payload(self.hass, stored)

        self._data = stored
        self._loaded = True
        if dirty:
            await self.async_save()
        return self._data

    def _get_save_lock(self) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        lock = self._save_locks.get(loop_id)
        if lock is None:
            lock = asyncio.Lock()
            self._save_locks[loop_id] = lock
        return lock

    async def async_save(self) -> None:
        """Persist current store state to .storage."""
        async with self._get_save_lock():
            try:
                await self._store.async_save(self._data)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Failed to save .storage/%s: %s", STORAGE_KEY, err)

    @property
    def global_settings(self) -> dict[str, Any]:
        """Return global shared settings."""
        return self._data["global_settings"]

    def get_custom_device_presets(self) -> dict[str, dict[str, Any]]:
        """Return user-defined custom hardware model presets."""
        raw = self._data["global_settings"].get("custom_device_presets")
        return copy.deepcopy(raw) if isinstance(raw, dict) else {}

    def get_device_presets(self) -> dict[str, dict[str, Any]]:
        """Return merged catalog of built-in and custom hardware model presets."""
        return merge_device_presets(self.get_custom_device_presets())

    async def async_save_device_preset(self, raw_preset: dict[str, Any]) -> dict[str, Any]:
        """Validate and persist a custom hardware model preset."""
        saved = normalize_device_preset(raw_preset, builtin=False)
        custom = self._data["global_settings"].get("custom_device_presets")
        if not isinstance(custom, dict):
            custom = {}
            self._data["global_settings"]["custom_device_presets"] = custom
        custom[saved["id"]] = copy.deepcopy(saved)
        await self.async_save()
        return saved

    async def async_delete_device_preset(self, preset_id: str) -> bool:
        """Delete a user-defined custom preset by ID (restores built-in if it was an override)."""
        pid = str(preset_id or "").strip()
        custom = self._data["global_settings"].get("custom_device_presets")
        if not isinstance(custom, dict) or pid not in custom:
            return False
        custom.pop(pid, None)
        await self.async_save()
        return True

    async def async_import_device_presets(
        self,
        raw_presets: list[dict[str, Any]] | dict[str, Any],
        *,
        replace: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Import multiple custom hardware model presets from a list or mapping."""
        items: list[tuple[str | None, dict[str, Any]]] = []
        if isinstance(raw_presets, list):
            for entry in raw_presets:
                if isinstance(entry, dict):
                    items.append((None, entry))
        elif isinstance(raw_presets, dict):
            for pid, entry in raw_presets.items():
                if isinstance(entry, dict):
                    items.append((str(pid), entry))
        else:
            raise ValueError("Presets payload must be a list or dict")

        if not items:
            raise ValueError("No valid preset objects found in import payload")

        normalized: dict[str, dict[str, Any]] = {}
        for pid, entry in items:
            norm = normalize_device_preset(entry, preset_id=pid, builtin=False)
            normalized[norm["id"]] = norm

        if replace or not isinstance(
            self._data["global_settings"].get("custom_device_presets"), dict
        ):
            self._data["global_settings"]["custom_device_presets"] = {}
        self._data["global_settings"]["custom_device_presets"].update(copy.deepcopy(normalized))
        await self.async_save()
        return normalized

    @property
    def rooms(self) -> dict[str, dict[str, Any]]:
        """Return mapping of entry_id -> room config."""
        return self._data["rooms"]

    def get_room(self, entry_id: str) -> dict[str, Any] | None:
        """Return stored config for a specific room entry_id."""
        room = self._data["rooms"].get(entry_id)
        return copy.deepcopy(room) if isinstance(room, dict) else None

    def get_revisions(self, entry_id: str) -> list[dict[str, Any]]:
        """Return list of saved revisions for a room (most recent first)."""
        revs = self._data["revisions"].get(entry_id, [])
        return copy.deepcopy(revs) if isinstance(revs, list) else []

    async def async_save_room(
        self,
        entry_id: str,
        config: dict[str, Any],
        note: str = "Updated via Design Studio",
        record_revision: bool = True,
    ) -> dict[str, Any]:
        """Save a room's configuration to .storage and push previous config to revisions."""
        prev = self._data["rooms"].get(entry_id)
        if record_revision and isinstance(prev, dict) and prev != config:
            rev_list = list(self._data["revisions"].get(entry_id) or [])
            rev_list.insert(
                0,
                {
                    "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
                    "note": note,
                    "config": copy.deepcopy(prev),
                },
            )
            self._data["revisions"][entry_id] = rev_list[:MAX_ROOM_REVISIONS]

        self._data["rooms"][entry_id] = copy.deepcopy(config)
        await self.async_save()
        return copy.deepcopy(config)

    async def async_rollback_room(
        self,
        entry_id: str,
        revision_index: int = 0,
    ) -> dict[str, Any]:
        """Restore a room configuration from its revision history."""
        rev_list = list(self._data["revisions"].get(entry_id) or [])
        if revision_index < 0 or revision_index >= len(rev_list):
            raise ValueError(f"Revision index {revision_index} out of range for {entry_id}")

        target_rev = rev_list.pop(revision_index)
        restored_cfg = copy.deepcopy(target_rev["config"])
        current_cfg = self._data["rooms"].get(entry_id)

        if isinstance(current_cfg, dict) and current_cfg != restored_cfg:
            rev_list.insert(
                0,
                {
                    "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
                    "note": f"Before rollback to {target_rev.get('timestamp', 'prior revision')}",
                    "config": copy.deepcopy(current_cfg),
                },
            )

        self._data["revisions"][entry_id] = rev_list[:MAX_ROOM_REVISIONS]
        self._data["rooms"][entry_id] = copy.deepcopy(restored_cfg)
        await self.async_save()
        return restored_cfg

    async def async_remove_room(self, entry_id: str) -> None:
        """Remove a room and its revisions/timeline from .storage."""
        changed = False
        if entry_id in self._data["rooms"]:
            self._data["rooms"].pop(entry_id, None)
            changed = True
        if entry_id in self._data["revisions"]:
            self._data["revisions"].pop(entry_id, None)
            changed = True
        if entry_id in self._data.get("timeline", {}):
            self._data["timeline"].pop(entry_id, None)
            changed = True
        if changed:
            await self.async_save()

    def get_timeline_events(self, entry_id: str) -> list[dict[str, Any]]:
        """Return chronological timeline events recorded for a room."""
        events = self._data.get("timeline", {}).get(entry_id, [])
        return copy.deepcopy(events) if isinstance(events, list) else []

    def record_timeline_event(
        self,
        entry_id: str,
        event: dict[str, Any],
    ) -> None:
        """Append a state transition / sensor snapshot to the room's rolling timeline buffer."""
        timeline_dict = self._data.setdefault("timeline", {})
        events = list(timeline_dict.get(entry_id) or [])
        now_dt = datetime.datetime.now(datetime.UTC)
        payload: dict[str, Any] = {
            "ts": float(event.get("ts") or now_dt.timestamp()),
            "iso": str(event.get("iso") or now_dt.isoformat()),
            "is_present": bool(event.get("is_present", False)),
            "occupancy_state": str(event.get("occupancy_state", "vacant")),
            "probability_pct": float(event.get("probability_pct", 0.0)),
            "entity_states": dict(event.get("entity_states") or {}),
        }
        for opt_str in (
            "verified_by",
            "reason",
            "last_handoff_room",
            "inferred_subregion",
            "house_occupancy_mode",
        ):
            val = event.get(opt_str)
            if val:
                payload[opt_str] = str(val)
        for opt_bool in ("camera_confirmed", "pet_present"):
            if opt_bool in event and event.get(opt_bool) is not None:
                payload[opt_bool] = bool(event.get(opt_bool))
        for opt_list in ("positive_drivers", "negative_exclusions"):
            val = event.get(opt_list)
            if isinstance(val, list) and val:
                payload[opt_list] = list(val)
        if event.get("house_occupant_count") is not None:
            try:
                payload["house_occupant_count"] = max(0, int(event["house_occupant_count"]))
            except (TypeError, ValueError):
                pass
        if events:
            last = events[-1]
            if (
                last.get("is_present") == payload["is_present"]
                and last.get("occupancy_state") == payload["occupancy_state"]
                and last.get("probability_pct") == payload["probability_pct"]
                and last.get("entity_states") == payload["entity_states"]
                and (payload["ts"] - float(last.get("ts", 0.0))) < 60.0
            ):
                return

        events.append(payload)
        if len(events) > MAX_TIMELINE_EVENTS:
            events = events[-MAX_TIMELINE_EVENTS:]
        timeline_dict[entry_id] = events

    async def async_update_global_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Update shared global settings in .storage."""
        gs = self._data["global_settings"]
        for key in (
            "llm_provider_type",
            "llm_api_url",
            "llm_api_key",
            "llm_model",
            "llm_agent_id",
            "notify_service",
            "notify_target",
            "notify_verbosity",
        ):
            if key in updates and updates[key] is not None:
                gs[key] = str(updates[key]).strip()

        for bkey in (
            "notifications_enabled",
            "designer_ui_enabled",
            "negative_space_enabled",
            "guest_mode_enabled",
            "sleep_mode_enabled",
            "sleep_schedule_enabled",
            "auto_guest_mode_enabled",
            "ble_decider_enabled",
            "ekf_floor_stability_v2",
            "pir_validation_enabled",
            "light_change_camera_filter_enabled",
            "enable_conservation_law",
            "ui_advanced_mode",
        ):
            if bkey in updates and updates[bkey] is not None:
                gs[bkey] = bool(updates[bkey])

        if "pir_candidate_window" in updates and updates["pir_candidate_window"] is not None:
            gs["pir_candidate_window"] = max(3, int(float(updates["pir_candidate_window"])))

        if "light_change_settle_sec" in updates and updates["light_change_settle_sec"] is not None:
            gs["light_change_settle_sec"] = max(
                1.0, min(60.0, float(updates["light_change_settle_sec"]))
            )

        if "sleep_schedule_start" in updates and updates["sleep_schedule_start"] is not None:
            from .engine.room_roles import normalize_hhmm

            gs["sleep_schedule_start"] = normalize_hhmm(
                updates["sleep_schedule_start"],
                str(gs.get("sleep_schedule_start") or "22:00"),
            )
        if "sleep_schedule_end" in updates and updates["sleep_schedule_end"] is not None:
            from .engine.room_roles import normalize_hhmm

            gs["sleep_schedule_end"] = normalize_hhmm(
                updates["sleep_schedule_end"],
                str(gs.get("sleep_schedule_end") or "07:00"),
            )

        raw_mode = updates.get("house_occupancy_mode")
        norm_mode = str(raw_mode).strip().lower() if raw_mode is not None else ""
        if norm_mode in ("vacant", "occupied", "guest", "pet_only"):
            gs["house_occupancy_mode"] = norm_mode
            if "guest_mode_enabled" not in updates:
                gs["guest_mode_enabled"] = norm_mode == "guest"
            if "house_occupant_count" not in updates:
                gs["house_occupant_count"] = (
                    0 if norm_mode in ("vacant", "pet_only") else (2 if norm_mode == "guest" else 1)
                )

        if "house_occupant_count" in updates and updates["house_occupant_count"] is not None:
            cnt = (
                0
                if int(updates["house_occupant_count"]) <= 0
                else (2 if int(updates["house_occupant_count"]) >= 2 else 1)
            )
            gs["house_occupant_count"] = cnt
            if norm_mode not in ("vacant", "occupied", "guest", "pet_only"):
                gs["house_occupancy_mode"] = (
                    "vacant" if cnt == 0 else ("guest" if cnt >= 2 else "occupied")
                )
            if "guest_mode_enabled" not in updates:
                gs["guest_mode_enabled"] = gs.get("house_occupancy_mode") == "guest"
        elif "guest_mode_enabled" in updates and norm_mode not in (
            "vacant",
            "occupied",
            "guest",
            "pet_only",
        ):
            if gs["guest_mode_enabled"] and gs.get("house_occupancy_mode") == "occupied":
                gs["house_occupancy_mode"] = "guest"
                gs["house_occupant_count"] = 2
            elif not gs["guest_mode_enabled"] and gs.get("house_occupancy_mode") == "guest":
                gs["house_occupancy_mode"] = "occupied"
                gs["house_occupant_count"] = 1

        if "ble_trackers" in updates and updates["ble_trackers"] is not None:
            raw_ble = updates["ble_trackers"]
            if isinstance(raw_ble, str):
                gs["ble_trackers"] = [x.strip() for x in raw_ble.split(",") if x.strip()]
            elif isinstance(raw_ble, list):
                gs["ble_trackers"] = [str(x).strip() for x in raw_ble if str(x).strip()]

        if "resident_persons" in updates and updates["resident_persons"] is not None:
            raw_res = updates["resident_persons"]
            if isinstance(raw_res, str):
                gs["resident_persons"] = [x.strip() for x in raw_res.split(",") if x.strip()]
            elif isinstance(raw_res, list):
                gs["resident_persons"] = [str(x).strip() for x in raw_res if str(x).strip()]

        if "resident_profiles" in updates and isinstance(updates["resident_profiles"], dict):
            gs["resident_profiles"] = copy.deepcopy(updates["resident_profiles"])

        await self.async_save()
        return copy.deepcopy(gs)

    async def async_save_global_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Alias for async_update_global_settings."""
        return await self.async_update_global_settings(updates)

    def get_floorplan(self) -> dict[str, Any]:
        """Return a deep copy of the stored 2D spatial floorplan and camera view cones."""
        fp = self._data.get("floorplan")
        if not isinstance(fp, dict) or not fp.get("floors"):
            fp = get_default_floorplan()
            self._data["floorplan"] = fp
        else:
            default_fp = get_default_floorplan()
            for layer_key in ("sensors", "ble_proxies"):
                if not fp.get(layer_key) and default_fp.get(layer_key):
                    fp[layer_key] = copy.deepcopy(default_fp[layer_key])
            default_cams = {c["id"]: c for c in default_fp.get("cameras", []) if c.get("id")}
            for cam in fp.get("cameras", []):
                cid = cam.get("id")
                if (
                    cid in default_cams
                    and not cam.get("sub_zones")
                    and default_cams[cid].get("sub_zones")
                ):
                    cam["sub_zones"] = copy.deepcopy(default_cams[cid]["sub_zones"])
        return copy.deepcopy(fp)

    async def async_save_floorplan(self, floorplan: dict[str, Any]) -> dict[str, Any]:
        """Persist an updated 2D spatial floorplan to .storage."""
        if not isinstance(floorplan, dict) or not floorplan.get("floors"):
            floorplan = get_default_floorplan()
        fp_copy = copy.deepcopy(floorplan)
        self._data["floorplan"] = fp_copy
        self._hmm_sig = None
        await self.async_save()
        return copy.deepcopy(self._data["floorplan"])


async def async_get_store(hass: Any) -> PDDStore:
    """Get or initialize the singleton PDDStore in hass.data."""
    if not hasattr(hass, "data") or not isinstance(hass.data, dict):
        store = PDDStore(hass)
        await store.async_load()
        return store

    domain_data = hass.data.setdefault(DOMAIN, {})
    store = domain_data.get(DATA_STORE)
    if not isinstance(store, PDDStore):
        store = PDDStore(hass)
        await store.async_load()
        domain_data[DATA_STORE] = store
    return store
