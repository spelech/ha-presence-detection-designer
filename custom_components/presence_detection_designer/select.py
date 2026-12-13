"""Select platform for Presence Detection Designer."""

from __future__ import annotations

from typing import Any

try:
    from homeassistant.components.select import SelectEntity

    if type(SelectEntity).__name__ == "MagicMock":
        raise ImportError
except Exception:  # noqa: BLE001

    class SelectEntity:  # type: ignore[no-redef]
        """Fallback SelectEntity."""


try:
    from homeassistant.helpers.restore_state import RestoreEntity

    if type(RestoreEntity).__name__ == "MagicMock":
        raise ImportError
except Exception:  # noqa: BLE001

    class RestoreEntity:  # type: ignore[no-redef]
        """Fallback RestoreEntity."""

        async def async_get_last_state(self) -> Any:
            return None


from .const import (
    DOMAIN,
    ROOM_LIGHTING_MODE_AUTO,
    ROOM_LIGHTING_MODE_OPTIONS,
    ROOM_LIGHTING_MODE_PAUSED,
    ROOM_LIGHTING_MODE_STAY_OFF,
    ROOM_LIGHTING_MODE_STAY_ON,
)
from .engine.coordinator import RoomPresenceCoordinator
from .entity import HouseTrackerEntityMixin, PresenceDesignerEntityMixin

HOUSE_MODE_OPTIONS = ["vacant", "occupied", "guest", "pet_only"]

_LIGHTING_MODE_ICONS: dict[str, str] = {
    ROOM_LIGHTING_MODE_AUTO: "mdi:lightbulb-auto",
    ROOM_LIGHTING_MODE_STAY_OFF: "mdi:lightbulb-off",
    ROOM_LIGHTING_MODE_STAY_ON: "mdi:lightbulb-on",
    ROOM_LIGHTING_MODE_PAUSED: "mdi:pause-circle-outline",
}


class RoomLightingModeSelect(PresenceDesignerEntityMixin, RestoreEntity, SelectEntity):
    """Per-room select entity to control auto-on / auto-off lighting behavior (Google Assistant compatible)."""

    def __init__(self, coordinator: RoomPresenceCoordinator, entry_id: str) -> None:
        self._init_designer_entity(coordinator, entry_id, "lighting_mode", "Lighting Mode")
        self._attr_options = list(ROOM_LIGHTING_MODE_OPTIONS)

    @property
    def icon(self) -> str:
        """Return icon reflecting the active lighting automation mode."""
        return _LIGHTING_MODE_ICONS.get(self.current_option, "mdi:lightbulb-auto")

    @property
    def options(self) -> list[str]:
        """Return selectable lighting automation modes."""
        return self._attr_options

    @property
    def current_option(self) -> str:
        """Return the room's current lighting automation mode."""
        return getattr(self.coordinator, "lighting_mode", ROOM_LIGHTING_MODE_AUTO)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose helper booleans and auto-reset window."""
        return {
            "auto_on_allowed": bool(getattr(self.coordinator, "auto_on_allowed", True)),
            "auto_off_allowed": bool(getattr(self.coordinator, "auto_off_allowed", True)),
            "auto_reset_after_vacant_sec": float(
                getattr(self.coordinator, "lighting_mode_auto_reset_sec", 1800.0)
            ),
        }

    async def async_added_to_hass(self) -> None:
        """Restore persisted lighting mode across HA restarts and attach coordinator listener."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in ROOM_LIGHTING_MODE_OPTIONS:
            self.coordinator.set_lighting_mode(last_state.state)

    async def async_select_option(self, option: str) -> None:
        """Change the room's lighting automation mode."""
        self.coordinator.set_lighting_mode(option)
        self.coordinator.async_update_listeners()


class HouseOccupancyModeSelect(HouseTrackerEntityMixin, SelectEntity):
    """House-wide select entity for canonical occupancy mode (vacant/occupied/guest/pet_only)."""

    def __init__(self, tracker: Any) -> None:
        self._init_house_entity(tracker, "house_occupancy_mode", "House Occupancy Mode")
        self._attr_icon = "mdi:home-account"
        self._attr_options = list(HOUSE_MODE_OPTIONS)

    @property
    def icon(self) -> str:
        """Return icon."""
        return self._attr_icon

    @property
    def options(self) -> list[str]:
        """Return selectable house occupancy modes."""
        return self._attr_options

    @property
    def current_option(self) -> str:
        """Return current canonical house occupancy mode."""
        mode = str(getattr(self.tracker.state, "mode", "occupied") or "occupied").lower()
        return mode if mode in HOUSE_MODE_OPTIONS else "occupied"

    async def async_select_option(self, option: str) -> None:
        """Change the canonical house occupancy mode."""
        from .spatial.perimeter_helpers import async_set_house_occupancy_mode

        hass = getattr(self, "hass", None) or getattr(self.tracker, "hass", None)
        if hass is not None:
            await async_set_house_occupancy_mode(hass, option)
        self._handle_tracker_update()


async def async_setup_entry(hass: Any, entry: Any, async_add_entities: Any) -> None:
    """Set up the select platform."""
    from .spatial.house_perimeter import get_house_perimeter_tracker

    entities: list[SelectEntity] = []
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if isinstance(coordinator, RoomPresenceCoordinator):
        entities.append(RoomLightingModeSelect(coordinator, entry.entry_id))

    if not hass.data[DOMAIN].get("_house_mode_select_registered"):
        tracker = get_house_perimeter_tracker(hass)
        hass.data[DOMAIN]["_house_mode_select_registered"] = True
        entities.append(HouseOccupancyModeSelect(tracker))

    if entities:
        async_add_entities(entities)
