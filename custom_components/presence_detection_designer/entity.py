"""Shared base entity for Presence Detection Designer platforms."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

try:
    from homeassistant.core import callback

    if type(callback).__name__ == "MagicMock":
        raise ImportError
except Exception:  # noqa: BLE001

    def callback(func: Any) -> Any:  # type: ignore[misc]
        """Fallback callback decorator when running outside Home Assistant."""
        return func


try:
    from homeassistant.helpers.device_registry import DeviceInfo

    if type(DeviceInfo).__name__ == "MagicMock":
        raise ImportError
except Exception:  # noqa: BLE001

    class DeviceInfo:  # type: ignore[no-redef]
        """Fallback DeviceInfo when running outside Home Assistant."""

        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs


from .const import DOMAIN

if TYPE_CHECKING:
    from .engine.coordinator import RoomPresenceCoordinator


class PresenceDesignerEntityMixin:
    """DRY mixin providing shared DeviceInfo and listener registration."""

    coordinator: RoomPresenceCoordinator
    entry_id: str
    _attr_name: str
    _attr_unique_id: str
    _attr_device_info: DeviceInfo

    def _init_designer_entity(
        self,
        coordinator: RoomPresenceCoordinator,
        entry_id: str,
        suffix: str,
        name_suffix: str,
    ) -> None:
        """Initialize common entity attributes and device info."""
        self.coordinator = coordinator
        self.entry_id = entry_id
        self._attr_name = f"{coordinator.room_name} {name_suffix}"
        self._attr_unique_id = f"{entry_id}_{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=coordinator.room_name,
            manufacturer="Resident An T. Pelech",
            model="Presence Detection Designer",
        )

    @property
    def name(self) -> str:
        """Return the name of the entity."""
        return self._attr_name

    @property
    def unique_id(self) -> str:
        """Return the unique ID of the entity."""
        return self._attr_unique_id

    @property
    def device_info(self) -> DeviceInfo:
        """Return device registry info."""
        return self._attr_device_info

    async def async_added_to_hass(self) -> None:
        """Register coordinator listener when entity is added to HA."""
        on_remove = getattr(self, "async_on_remove", None)
        unsub = self.coordinator.async_add_listener(self.async_write_ha_state)
        if callable(on_remove):
            on_remove(unsub)

    @callback
    def async_write_ha_state(self) -> None:
        """Safely write state to Home Assistant when running in HA or unit tests."""
        super_method = getattr(super(), "async_write_ha_state", None)
        if callable(super_method):
            super_method()


class HouseTrackerEntityMixin:
    """Shared mixin for house-wide entities backed by HousePerimeterTracker."""

    _attr_has_entity_name = True
    tracker: Any
    _attr_name: str
    _attr_unique_id: str
    _unsub: Any = None

    def _init_house_entity(self, tracker: Any, suffix: str, name: str) -> None:
        """Initialize house-wide entity attributes."""
        self.tracker = tracker
        self._attr_name = name
        self._attr_unique_id = f"{DOMAIN}_{suffix}"
        self._unsub = None

    @property
    def name(self) -> str:
        """Return entity name."""
        return self._attr_name

    @property
    def unique_id(self) -> str:
        """Return unique ID."""
        return self._attr_unique_id

    async def async_added_to_hass(self) -> None:
        """Register listener for house tracker changes."""
        self._unsub = self.tracker.async_add_listener(self._handle_tracker_update)

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe listener."""
        if self._unsub:
            self._unsub()
            self._unsub = None

    @callback
    def _handle_tracker_update(self) -> None:
        """Thread-safe state write when house tracker changes."""
        write_fn = getattr(self, "async_write_ha_state", None)
        if not callable(write_fn):
            return
        hass_obj = getattr(self, "hass", None)
        loop = getattr(hass_obj, "loop", None) if hass_obj is not None else None
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if (
            loop is not None
            and type(loop).__name__ != "MagicMock"
            and callable(getattr(loop, "is_running", None))
            and loop.is_running()
            and loop is not running
            and callable(getattr(loop, "call_soon_threadsafe", None))
        ):
            loop.call_soon_threadsafe(write_fn)
            return
        write_fn()
