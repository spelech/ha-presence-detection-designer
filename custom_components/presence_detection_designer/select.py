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


from .const import DOMAIN
from .entity import HouseTrackerEntityMixin

HOUSE_MODE_OPTIONS = ["vacant", "occupied", "guest", "pet_only"]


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


async def async_setup_entry(hass: Any, _entry: Any, async_add_entities: Any) -> None:
    """Set up the select platform."""
    from .spatial.house_perimeter import get_house_perimeter_tracker

    if hass.data[DOMAIN].get("_house_mode_select_registered"):
        return
    tracker = get_house_perimeter_tracker(hass)
    hass.data[DOMAIN]["_house_mode_select_registered"] = True
    async_add_entities([HouseOccupancyModeSelect(tracker)])
