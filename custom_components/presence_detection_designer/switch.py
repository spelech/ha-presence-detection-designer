"""Switch platform for Presence Detection Designer."""

from __future__ import annotations

from typing import Any

try:
    from homeassistant.components.switch import SwitchEntity

    if type(SwitchEntity).__name__ == "MagicMock":
        raise ImportError
except Exception:  # noqa: BLE001

    class SwitchEntity:  # type: ignore[no-redef]
        """Fallback SwitchEntity."""


from .const import DOMAIN
from .engine.coordinator import RoomPresenceCoordinator
from .entity import HouseTrackerEntityMixin, PresenceDesignerEntityMixin


class PresenceOverrideSwitch(PresenceDesignerEntityMixin, SwitchEntity):
    """Switch to manually lock room presence on."""

    def __init__(self, coordinator: RoomPresenceCoordinator, entry_id: str) -> None:
        self._init_designer_entity(coordinator, entry_id, "override", "Presence Override")
        self._attr_icon = "mdi:lock-alert"

    @property
    def icon(self) -> str:
        """Return icon."""
        return self._attr_icon

    @property
    def is_on(self) -> bool:
        """Return true if override is active."""
        return self.coordinator.state_machine.override

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on override."""
        self.coordinator.state_machine.set_override(True)
        self.coordinator.async_update_listeners()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off override."""
        self.coordinator.state_machine.set_override(False)
        self.coordinator.async_update_listeners()


class HouseGuestModeSwitch(HouseTrackerEntityMixin, SwitchEntity):
    """House-wide switch to enable or disable Guest Mode."""

    def __init__(self, tracker: Any) -> None:
        self._init_house_entity(tracker, "house_guest_mode", "House Guest Mode")
        self._attr_icon = "mdi:account-multiple-plus"

    @property
    def icon(self) -> str:
        """Return icon."""
        return self._attr_icon

    @property
    def is_on(self) -> bool:
        """Return True when Guest Mode is active."""
        gs = (
            self.tracker._global_settings()
            if callable(getattr(self.tracker, "_global_settings", None))
            else {}
        )
        if "guest_mode_enabled" in gs:
            return bool(gs.get("guest_mode_enabled", False))
        return getattr(self.tracker.state, "mode", None) == "guest"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return house occupancy mode and auto-guest context."""
        hass = getattr(self, "hass", None) or getattr(self.tracker, "hass", None)
        domain_data = (getattr(hass, "data", None) or {}).get(DOMAIN, {}) if hass else {}
        store = domain_data.get("_store") if isinstance(domain_data, dict) else None
        resolver = getattr(store, "resident_resolver", None) if store is not None else None
        house_ctx = getattr(resolver, "last_context", None) if resolver is not None else None
        return {
            "house_occupancy_mode": getattr(self.tracker.state, "mode", None),
            "auto_guest_active": bool(getattr(house_ctx, "auto_guest_active", False))
            if house_ctx is not None
            else False,
            "house_presence_mode": getattr(house_ctx, "house_mode", None)
            if house_ctx is not None
            else None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable Guest Mode."""
        from .spatial.perimeter_helpers import async_set_house_guest_mode

        hass = getattr(self, "hass", None) or getattr(self.tracker, "hass", None)
        if hass is not None:
            await async_set_house_guest_mode(hass, True)
        self._handle_tracker_update()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Guest Mode."""
        from .spatial.perimeter_helpers import async_set_house_guest_mode

        hass = getattr(self, "hass", None) or getattr(self.tracker, "hass", None)
        if hass is not None:
            await async_set_house_guest_mode(hass, False)
        self._handle_tracker_update()


class HouseSleepModeSwitch(HouseTrackerEntityMixin, SwitchEntity):
    """House-wide switch to enable or disable Sleep Mode for sleep-role rooms."""

    def __init__(self, tracker: Any) -> None:
        self._init_house_entity(tracker, "house_sleep_mode", "House Sleep Mode")
        self._attr_icon = "mdi:sleep"

    @property
    def icon(self) -> str:
        """Return icon."""
        return self._attr_icon

    @property
    def is_on(self) -> bool:
        """Return True when manual Sleep Mode is enabled."""
        gs = (
            self.tracker._global_settings()
            if callable(getattr(self.tracker, "_global_settings", None))
            else {}
        )
        return bool(gs.get("sleep_mode_enabled", False))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return effective and scheduled sleep mode state."""
        from .engine.room_roles import (
            is_in_sleep_schedule,
            is_sleep_mode_active,
            resolve_hass_timezone,
        )

        hass = getattr(self, "hass", None) or getattr(self.tracker, "hass", None)
        gs = (
            self.tracker._global_settings()
            if callable(getattr(self.tracker, "_global_settings", None))
            else {}
        )
        sched_enabled = bool(gs.get("sleep_schedule_enabled", False))
        sched_start = str(gs.get("sleep_schedule_start") or "22:00")
        sched_end = str(gs.get("sleep_schedule_end") or "07:00")
        scheduled_active = (
            is_in_sleep_schedule(
                __import__("time").time(),
                sched_start,
                sched_end,
                tz=resolve_hass_timezone(hass),
            )
            if sched_enabled
            else False
        )
        return {
            "effective_sleep_mode": is_sleep_mode_active(gs, hass=hass),
            "scheduled_sleep_active": scheduled_active,
            "sleep_schedule_enabled": sched_enabled,
            "sleep_schedule_start": sched_start,
            "sleep_schedule_end": sched_end,
        }

    async def _async_set_sleep(self, enabled: bool) -> None:
        from .api.pdd_service_control import async_set_sleep_mode
        from .const import DATA_STORE

        hass = getattr(self, "hass", None) or getattr(self.tracker, "hass", None)
        domain_data = (getattr(hass, "data", None) or {}).get(DOMAIN, {}) if hass else {}
        store = domain_data.get(DATA_STORE) if isinstance(domain_data, dict) else None
        if hass is not None and store is not None:
            await async_set_sleep_mode(hass, store, enabled=enabled)
        self._handle_tracker_update()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable Sleep Mode."""
        await self._async_set_sleep(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Sleep Mode."""
        await self._async_set_sleep(False)


async def async_setup_entry(hass: Any, entry: Any, async_add_entities: Any) -> None:
    """Set up the switch platform."""
    from .spatial.house_perimeter import get_house_perimeter_tracker

    coordinator: RoomPresenceCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SwitchEntity] = [PresenceOverrideSwitch(coordinator, entry.entry_id)]
    if not hass.data[DOMAIN].get("_house_guest_switch_registered"):
        tracker = get_house_perimeter_tracker(hass)
        entities.append(HouseGuestModeSwitch(tracker))
        hass.data[DOMAIN]["_house_guest_switch_registered"] = True
    if not hass.data[DOMAIN].get("_house_sleep_switch_registered"):
        tracker = get_house_perimeter_tracker(hass)
        entities.append(HouseSleepModeSwitch(tracker))
        hass.data[DOMAIN]["_house_sleep_switch_registered"] = True
    async_add_entities(entities)
