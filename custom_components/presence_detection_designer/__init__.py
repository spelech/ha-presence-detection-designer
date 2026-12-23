"""Presence Detection Designer custom component."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.helpers import config_validation as cv

from .api.views import async_apply_and_persist_room_config, async_register_views
from .const import (
    CONF_LLM_AGENT_ID,
    CONF_LLM_API_KEY,
    CONF_LLM_API_URL,
    CONF_LLM_MODEL,
    CONF_LLM_PROVIDER_TYPE,
    CONF_ROOM_NAME,
    DATA_STORE,
    DOMAIN,
    EVENT_PRESENCE_EXPLANATION,
    PANEL_REGISTERED,
    VIEWS_REGISTERED,
    LLMProviderType,
)
from .engine.bayesian_engine import parse_yaml_or_dict_to_config
from .engine.coordinator import RoomPresenceCoordinator
from .llm.config_translator import _collect_available_entities_for_room
from .llm.llm_verifier import LLMVerifier
from .store import async_get_store

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["binary_sensor", "sensor", "button", "switch", "select"]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def _async_ensure_panel_and_views(hass: Any) -> None:
    """Register static path, HTTP API views, and custom sidebar panel once."""
    if not hass or not hasattr(hass, "data") or not isinstance(hass.data, dict):
        return
    domain_data = hass.data.setdefault(DOMAIN, {})
    setup_lock = domain_data.setdefault("_setup_lock", asyncio.Lock())
    async with setup_lock:
        await _async_ensure_panel_and_views_locked(hass, domain_data)


async def _async_ensure_panel_and_views_locked(hass: Any, domain_data: dict[str, Any]) -> None:
    """Locked registration of static paths, HTTP views, and sidebar panel."""
    version = "0.1.0"
    try:
        from homeassistant.loader import async_get_integration

        integration = await async_get_integration(hass, DOMAIN)
        if getattr(integration, "version", None):
            version = str(integration.version)
    except Exception:  # noqa: BLE001
        pass

    if not domain_data.get(VIEWS_REGISTERED):
        try:
            if hasattr(hass, "http") and hasattr(hass.http, "async_register_static_paths"):
                from homeassistant.components.http import StaticPathConfig

                static_dir = hass.config.path(
                    "custom_components/presence_detection_designer/static"
                )
                await hass.http.async_register_static_paths(
                    [
                        StaticPathConfig("/presence_detection_designer/static", static_dir, False),
                        StaticPathConfig("/presence_detection_designer_static", static_dir, False),
                    ]
                )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Skipping static path registration: %s", err)

        try:
            async_register_views(hass)
            domain_data[VIEWS_REGISTERED] = True
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Skipping HTTP view registration: %s", err)

    store = domain_data.get("_store")
    gs = getattr(store, "global_settings", None) if store is not None else None
    designer_enabled = (
        True if not isinstance(gs, dict) else bool(gs.get("designer_ui_enabled", True))
    )

    if not designer_enabled:
        if domain_data.get(PANEL_REGISTERED):
            try:
                from homeassistant.components.frontend import async_remove_panel

                async_remove_panel(hass, DOMAIN, warn_if_unknown=False)
                domain_data[PANEL_REGISTERED] = False
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Skipping sidebar panel removal: %s", err)
    elif domain_data.get(PANEL_REGISTERED) != version:
        try:
            from homeassistant.components.frontend import (
                async_register_built_in_panel,
                async_remove_panel,
            )

            if (
                callable(async_register_built_in_panel)
                and type(async_register_built_in_panel).__name__ != "MagicMock"
            ):
                async_remove_panel(hass, DOMAIN, warn_if_unknown=False)
                async_register_built_in_panel(
                    hass=hass,
                    component_name="custom",
                    sidebar_title="Presence Designer",
                    sidebar_icon="mdi:floor-plan",
                    frontend_url_path=DOMAIN,
                    require_admin=False,
                    config={
                        "_panel_custom": {
                            "name": "presence-detection-designer-panel",
                            "module_url": f"/presence_detection_designer/static/panel.js?v={version}",
                        },
                        "version": version,
                    },
                )
                try:
                    from homeassistant.components.frontend import add_extra_js_url

                    if (
                        callable(add_extra_js_url)
                        and type(add_extra_js_url).__name__ != "MagicMock"
                    ):
                        add_extra_js_url(
                            hass,
                            f"/presence_detection_designer/static/pdd-presence-card.js?v={version}",
                        )
                except Exception as card_err:  # noqa: BLE001
                    _LOGGER.debug("Skipping Lovelace card registration: %s", card_err)
                domain_data[PANEL_REGISTERED] = version
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Skipping sidebar panel registration: %s", err)


def _register_service(
    hass: Any,
    service: str,
    handler: Any,
    supports_optional_response: bool = False,
) -> None:
    """Register a HA service, supporting SupportsResponse.OPTIONAL when available."""
    if supports_optional_response:
        try:
            from homeassistant.core import SupportsResponse

            hass.services.async_register(
                DOMAIN,
                service,
                handler,
                supports_response=SupportsResponse.OPTIONAL,
            )
            return
        except (ImportError, TypeError):
            pass
    hass.services.async_register(DOMAIN, service, handler)


def _get_default_llm_verifier(hass: Any) -> LLMVerifier:
    """Return an LLMVerifier configured from the first room entry that has LLM settings."""
    for coord in hass.data.get(DOMAIN, {}).values():
        if isinstance(coord, RoomPresenceCoordinator) and (
            coord.verifier.api_url or coord.verifier.agent_id
        ):
            return coord.verifier
    return LLMVerifier(hass=hass, provider_type=LLMProviderType.CONVERSATION)


async def async_setup(hass: Any, config: dict[str, Any]) -> bool:
    """Set up the Presence Detection Designer component."""
    hass.data.setdefault(DOMAIN, {})
    await async_get_store(hass)
    await _async_ensure_panel_and_views(hass)

    async def handle_verify_presence(call: Any) -> None:
        """Service call to verify presence across rooms or specific entry."""
        entry_id = call.data.get("entry_id")
        for eid, coordinator in hass.data[DOMAIN].items():
            if isinstance(coordinator, RoomPresenceCoordinator) and (
                not entry_id or eid == entry_id
            ):
                await coordinator.async_manual_verify()

    async def handle_force_refresh(call: Any) -> None:
        """Service call to refresh conditions and Bayesian observations."""
        entry_id = call.data.get("entry_id")
        for eid, coordinator in hass.data[DOMAIN].items():
            if isinstance(coordinator, RoomPresenceCoordinator) and (
                not entry_id or eid == entry_id
            ):
                coordinator.async_refresh_all_states()
                coordinator.async_update_listeners()

    async def handle_explain_presence(call: Any) -> dict[str, Any] | None:
        """Generate natural-language and YAML explanations for one or all rooms."""
        entry_id = call.data.get("entry_id")
        room_name_filter = call.data.get("room_name", "").strip().lower()
        use_llm = bool(call.data.get("use_llm", True))

        explanations: dict[str, Any] = {}
        for eid, coordinator in hass.data[DOMAIN].items():
            if not isinstance(coordinator, RoomPresenceCoordinator):
                continue
            if entry_id and eid != entry_id:
                continue
            if room_name_filter and coordinator.room_name.lower() != room_name_filter:
                continue
            explanations[coordinator.room_name] = await coordinator.async_explain_presence(
                use_llm=use_llm
            )

        payload = {"rooms": explanations}
        if hasattr(hass, "bus"):
            try:
                hass.bus.async_fire(EVENT_PRESENCE_EXPLANATION, payload)
            except Exception:  # noqa: BLE001
                pass
        if getattr(call, "return_response", True):
            return payload
        return None

    async def handle_translate_config(call: Any) -> dict[str, Any] | None:
        """Translate back and forth between natural-language descriptions and YAML/Designer configs."""
        entry_id = call.data.get("entry_id")
        room_name = call.data.get("room_name")
        direction = call.data.get("direction", "auto")
        description = call.data.get("description")
        yaml_config = call.data.get("yaml_config")
        use_llm = bool(call.data.get("use_llm", True))

        verifier = _get_default_llm_verifier(hass)
        if not yaml_config and (entry_id or (room_name and not description)):
            for eid, coord in hass.data[DOMAIN].items():
                if not isinstance(coord, RoomPresenceCoordinator):
                    continue
                if (entry_id and eid == entry_id) or (
                    room_name and coord.room_name.lower() == room_name.strip().lower()
                ):
                    yaml_config = coord.config
                    room_name = coord.room_name
                    verifier = coord.verifier
                    break

        if call.data.get(CONF_LLM_API_URL) or call.data.get(CONF_LLM_AGENT_ID):
            verifier = LLMVerifier(
                hass=hass,
                provider_type=call.data.get(CONF_LLM_PROVIDER_TYPE, verifier.provider_type),
                agent_id=call.data.get(CONF_LLM_AGENT_ID, verifier.agent_id),
                api_url=call.data.get(CONF_LLM_API_URL, verifier.api_url),
                api_key=call.data.get(CONF_LLM_API_KEY, verifier.api_key),
                model=call.data.get(CONF_LLM_MODEL, verifier.model),
            )

        candidates = _collect_available_entities_for_room(hass, room_name)
        result = await verifier.async_translate_config(
            direction=direction,
            room_name=room_name,
            description=description,
            yaml_config=yaml_config,
            available_entities=candidates,
            use_llm=use_llm,
        )
        if hasattr(hass, "bus"):
            try:
                hass.bus.async_fire(EVENT_PRESENCE_EXPLANATION, result)
            except Exception:  # noqa: BLE001
                pass
        if getattr(call, "return_response", True):
            return result
        return None

    async def handle_configure_room(call: Any) -> dict[str, Any] | None:
        """Apply a YAML or dict room configuration to an existing or matching room entry."""
        entry_id = call.data.get("entry_id")
        room_name = call.data.get("room_name")
        raw_cfg = call.data.get("config") or dict(call.data)
        normalized = parse_yaml_or_dict_to_config(raw_cfg)
        if room_name:
            normalized[CONF_ROOM_NAME] = room_name
        target_name = str(normalized.get(CONF_ROOM_NAME, "")).strip()

        target_entry = None
        if hasattr(hass, "config_entries") and hasattr(hass.config_entries, "async_entries"):
            for entry in hass.config_entries.async_entries(DOMAIN):
                if (entry_id and entry.entry_id == entry_id) or (
                    target_name and entry.title.strip().lower() == target_name.lower()
                ):
                    target_entry = entry
                    break

        if target_entry is not None:
            await async_apply_and_persist_room_config(
                hass=hass,
                entry_id=target_entry.entry_id,
                raw_config=normalized,
                note="Updated via configure_room service",
                record_revision=True,
            )
            out = {
                "status": "updated",
                "entry_id": target_entry.entry_id,
                "room_name": normalized.get(CONF_ROOM_NAME, target_entry.title),
            }
            return out if getattr(call, "return_response", True) else None

        out = {"status": "not_found", "room_name": target_name}
        return out if getattr(call, "return_response", True) else None

    async def handle_set_guest_mode(call: Any) -> None:
        """Enable or disable global Guest Mode across all rooms."""
        from .spatial.perimeter_helpers import async_set_house_guest_mode

        enabled = bool(call.data.get("enabled", True))
        await async_set_house_guest_mode(hass, enabled)

    async def handle_set_sleep_mode(call: Any) -> None:
        """Enable or disable global Sleep Mode for sleep-role rooms."""
        from .api.pdd_service_control import async_set_sleep_mode
        from .store import async_get_store

        enabled = bool(call.data.get("enabled", True))
        store = await async_get_store(hass)
        await async_set_sleep_mode(hass, store, enabled=enabled)

    async def handle_clear_manual_intent(call: Any) -> None:
        """Reset manual switch / Google Assistant override state back to 'auto' for one or all rooms."""
        entry_id, room_filter = (
            call.data.get("entry_id"),
            str(call.data.get("room_name", "")).strip().lower(),
        )
        for eid, coordinator in hass.data[DOMAIN].items():
            if not isinstance(coordinator, RoomPresenceCoordinator):
                continue
            if (entry_id and eid != entry_id) or (
                room_filter and coordinator.room_name.strip().lower() != room_filter
            ):
                continue
            coordinator.actuation_tracker.clear_manual_intent()
            coordinator.async_update_listeners()

    async def handle_set_house_occupant_count(call: Any) -> None:
        """Set whole-house occupancy mode (vacant/occupied/guest/pet_only) or mapped count."""
        from .spatial.house_perimeter import get_house_perimeter_tracker

        tracker = get_house_perimeter_tracker(hass)
        raw_mode = str(call.data.get("mode") or "").strip().lower()
        if raw_mode in ("vacant", "occupied", "guest", "pet_only"):
            tracker.set_house_mode(raw_mode, persist=False, notify_digest=False)
        else:
            tracker.set_headcount(
                int(call.data.get("count", 1)), persist=False, notify_digest=False
            )
        store = await async_get_store(hass)
        await store.async_update_global_settings(
            {
                "house_occupancy_mode": tracker.state.mode,
                "house_occupant_count": tracker.state.count,
                "guest_mode_enabled": tracker.state.mode == "guest",
            }
        )

    async def handle_reset_vacancy(call: Any) -> None:
        """Reset house vacancy to 0 (and optionally clear occupied rooms)."""
        from .spatial.perimeter_helpers import async_reset_house_vacancy

        await async_reset_house_vacancy(hass, clear_rooms=bool(call.data.get("clear_rooms", False)))

    async def handle_set_proxy_calibration(call: Any) -> dict[str, Any]:
        """Update BLE proxy calibration parameters (rssi_offset, ref_power, attenuation, enabled)."""
        store = await async_get_store(hass)
        fp = store.get_floorplan()
        ble_proxies = fp.get("ble_proxies") or []
        by_id = {str(p.get("id")): p for p in ble_proxies if isinstance(p, dict) and p.get("id")}

        updates: list[dict[str, Any]] = []
        raw_proxies = call.data.get("proxies")
        if isinstance(raw_proxies, dict):
            for pid, patch in raw_proxies.items():
                if isinstance(patch, dict):
                    updates.append({"proxy_id": str(pid), **patch})
        elif isinstance(raw_proxies, list):
            for item in raw_proxies:
                if isinstance(item, dict) and (item.get("proxy_id") or item.get("id")):
                    updates.append(dict(item))
        elif call.data.get("proxy_id"):
            updates.append(dict(call.data))

        updated_ids: list[str] = []
        not_found: list[str] = []
        for upd in updates:
            pid = str(upd.get("proxy_id") or upd.get("id") or "").strip()
            proxy = by_id.get(pid)
            if proxy is None:
                if pid:
                    not_found.append(pid)
                continue
            for num_key in ("rssi_offset", "ref_power", "attenuation"):
                if num_key in upd:
                    val = upd[num_key]
                    if val is None or val == "":
                        proxy.pop(num_key, None)
                    else:
                        proxy[num_key] = float(val)
            if "enabled" in upd:
                proxy["enabled"] = bool(upd["enabled"])
            if "scanner_source" in upd:
                src = str(upd["scanner_source"] or "").strip()
                if src:
                    proxy["scanner_source"] = src
                else:
                    proxy.pop("scanner_source", None)
            updated_ids.append(pid)

        if updated_ids:
            await store.async_save_floorplan(fp)

        return {"updated": updated_ids, "not_found": not_found}

    async def handle_set_lighting_mode(call: Any) -> dict[str, Any]:
        """Set lighting mode (Auto/Stay Off/Stay On/Paused) for one, several, or all rooms."""
        from .select import resolve_room_lighting_scope

        raw_mode = call.data.get("mode", "Auto")
        sticky = bool(call.data.get("sticky", True))
        entry_id = call.data.get("entry_id")
        floor_filter = str(call.data.get("floor") or "").strip().lower()

        raw_rooms = call.data.get("room_name")
        if isinstance(raw_rooms, str):
            room_filters = {raw_rooms.strip().lower()} if raw_rooms.strip() else set()
        elif isinstance(raw_rooms, (list, tuple, set)):
            room_filters = {str(r).strip().lower() for r in raw_rooms if str(r).strip()}
        else:
            room_filters = set()

        floorplan: dict[str, Any] = {}
        if floor_filter:
            store = await async_get_store(hass)
            floorplan = store.get_floorplan()

        source = "schedule" if sticky else "room"
        updated_rooms: list[str] = []
        applied_mode = str(raw_mode)

        for eid, coordinator in hass.data[DOMAIN].items():
            if not isinstance(coordinator, RoomPresenceCoordinator):
                continue
            if entry_id and eid != entry_id:
                continue
            if room_filters and coordinator.room_name.strip().lower() not in room_filters:
                continue
            if floor_filter:
                scope = resolve_room_lighting_scope(
                    coordinator.room_name, coordinator.config, floorplan
                )
                if scope != floor_filter:
                    continue
            applied_mode = coordinator.set_lighting_mode(raw_mode, source=source)
            coordinator.async_update_listeners()
            updated_rooms.append(coordinator.room_name)

        return {
            "mode": applied_mode,
            "sticky": sticky,
            "source": source,
            "updated_rooms": updated_rooms,
        }

    if hasattr(hass, "services") and not hass.services.has_service(DOMAIN, "verify_presence"):
        _register_service(hass, "verify_presence", handle_verify_presence)
        _register_service(hass, "force_refresh", handle_force_refresh)
        _register_service(hass, "set_guest_mode", handle_set_guest_mode)
        _register_service(hass, "set_sleep_mode", handle_set_sleep_mode)
        _register_service(hass, "clear_manual_intent", handle_clear_manual_intent)
        _register_service(hass, "set_house_occupant_count", handle_set_house_occupant_count)
        _register_service(hass, "reset_vacancy", handle_reset_vacancy)
        _register_service(
            hass,
            "set_lighting_mode",
            handle_set_lighting_mode,
            supports_optional_response=True,
        )
        _register_service(
            hass,
            "set_proxy_calibration",
            handle_set_proxy_calibration,
            supports_optional_response=True,
        )
        _register_service(
            hass, "explain_presence", handle_explain_presence, supports_optional_response=True
        )
        _register_service(
            hass, "translate_config", handle_translate_config, supports_optional_response=True
        )
        _register_service(
            hass, "configure_room", handle_configure_room, supports_optional_response=True
        )

    return True


async def async_setup_entry(hass: Any, entry: Any) -> bool:
    """Set up Presence Detection Designer from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    store = await async_get_store(hass)
    if (
        not hass.data[DOMAIN].get("_stop_listener_registered")
        and hasattr(hass, "bus")
        and hasattr(hass.bus, "async_listen_once")
    ):

        async def _async_persist_runtime_on_stop(_event: Any) -> None:
            try:
                await store.async_save_runtime_state()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Failed to persist PDD runtime state on stop: %s", err)

        hass.bus.async_listen_once("homeassistant_stop", _async_persist_runtime_on_stop)
        hass.data[DOMAIN]["_stop_listener_registered"] = True
    await _async_ensure_panel_and_views(hass)

    config_data = {**entry.data, **entry.options}
    stored_room = store.get_room(entry.entry_id)
    if stored_room:
        config_data = {**entry.data, **entry.options, **stored_room}

    await store.async_save_room(
        entry.entry_id,
        config_data,
        note="Initial entry setup",
        record_revision=False,
    )

    coordinator = RoomPresenceCoordinator(hass, entry.entry_id, config_data)
    hass.data[DOMAIN][entry.entry_id] = coordinator
    try:
        await coordinator.async_setup()
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise

    if hasattr(hass.config_entries, "async_forward_entry_setups"):
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    else:
        for platform in PLATFORMS:
            await hass.config_entries.async_forward_entry_setup(entry, platform)

    # Assign created device to configured area_id if specified
    if coordinator.area_id:
        try:
            from homeassistant.helpers import device_registry as dr

            dev_reg = dr.async_get(hass)
            device = None
            if hasattr(dev_reg, "async_get_device_by_identifier"):
                device = dev_reg.async_get_device_by_identifier(
                    (DOMAIN, entry.entry_id), entry.entry_id
                )
            elif hasattr(dev_reg, "async_get_device"):
                device = dev_reg.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
            if device and getattr(device, "area_id", None) != coordinator.area_id:
                dev_reg.async_update_device(device.id, area_id=coordinator.area_id)
        except Exception:  # noqa: BLE001
            pass

    entry.async_on_unload(entry.add_update_listener(async_update_options))
    return True


async def async_update_options(hass: Any, entry: Any) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: Any, entry: Any) -> bool:
    """Unload a config entry."""
    store = hass.data.get(DOMAIN, {}).get(DATA_STORE)
    if store is not None and callable(getattr(store, "async_save_runtime_state", None)):
        try:
            await store.async_save_runtime_state()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Failed to persist PDD runtime state on unload: %s", err)

    coordinator: RoomPresenceCoordinator | None = hass.data[DOMAIN].pop(entry.entry_id, None)
    if coordinator:
        coordinator.async_unload()

    if hasattr(hass.config_entries, "async_unload_platforms"):
        unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    else:
        unload_ok = True

    domain_data = hass.data.get(DOMAIN, {})
    if isinstance(domain_data, dict):
        if domain_data.get("_house_mode_select_owner") == entry.entry_id:
            domain_data.pop("_house_mode_select_owner", None)
        floor_owners = domain_data.get("_floor_lighting_select_owners")
        if isinstance(floor_owners, dict):
            for fl_id in [k for k, v in floor_owners.items() if v == entry.entry_id]:
                floor_owners.pop(fl_id, None)

    remaining_coords = [
        v for v in hass.data.get(DOMAIN, {}).values() if isinstance(v, RoomPresenceCoordinator)
    ]
    if not remaining_coords:
        if hass.data.get(DOMAIN, {}).get(PANEL_REGISTERED):
            try:
                from homeassistant.components.frontend import async_remove_panel

                async_remove_panel(hass, DOMAIN, warn_if_unknown=False)
                hass.data[DOMAIN][PANEL_REGISTERED] = False
            except Exception:  # noqa: BLE001
                pass

    return unload_ok


async def async_remove_entry(hass: Any, entry: Any) -> None:
    """Handle removal of a room config entry from .storage."""
    store = await async_get_store(hass)
    await store.async_remove_room(entry.entry_id)
