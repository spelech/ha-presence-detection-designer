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
    DATA_STORE,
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
EXTERIOR_FLOOR_IDS: frozenset[str] = frozenset({"exterior", "outside", "outdoors"})

_LIGHTING_MODE_ICONS: dict[str, str] = {
    ROOM_LIGHTING_MODE_AUTO: "mdi:lightbulb-auto",
    ROOM_LIGHTING_MODE_STAY_OFF: "mdi:lightbulb-off",
    ROOM_LIGHTING_MODE_STAY_ON: "mdi:lightbulb-on",
    ROOM_LIGHTING_MODE_PAUSED: "mdi:pause-circle-outline",
}


def resolve_room_lighting_scope(
    room_name: str,
    config: dict[str, Any] | None,
    floorplan: dict[str, Any] | None,
) -> str:
    """Resolve a room's lighting-mode group scope ('exterior' or floorplan floor id).

    Rooms with ``room_role == 'exterior_entry'`` or placed on an exterior/outside floor
    always resolve to ``'exterior'`` so floor-wide selectors (e.g. Main Floor) never
    unintentionally capture garages or outdoor spaces.
    """
    cfg = config if isinstance(config, dict) else {}
    if str(cfg.get("room_role") or "").strip().lower() == "exterior_entry":
        return "exterior"

    rn_low = str(room_name or "").strip().lower()
    for r_box in (floorplan or {}).get("rooms") or []:
        if not isinstance(r_box, dict):
            continue
        if str(r_box.get("name") or "").strip().lower() == rn_low:
            if str(r_box.get("room_role") or "").strip().lower() == "exterior_entry":
                return "exterior"
            fl = str(r_box.get("floor") or "").strip().lower()
            if fl in EXTERIOR_FLOOR_IDS:
                return "exterior"
            if fl:
                return fl

    cfg_fl = str(cfg.get("floor") or "").strip().lower()
    if cfg_fl in EXTERIOR_FLOOR_IDS:
        return "exterior"
    return cfg_fl or "unassigned"


class ScopedLightingModeSelect(HouseTrackerEntityMixin, RestoreEntity, SelectEntity):
    """House-, floor-, or exterior-scoped lighting mode selector that cascades to matching rooms."""

    def __init__(
        self,
        tracker: Any,
        *,
        suffix: str,
        name: str,
        scope_type: str,
        scope_id: str,
    ) -> None:
        self._init_house_entity(tracker, suffix, name)
        self._scope_type = scope_type  # "house" | "floor" | "exterior"
        self._scope_id = scope_id.strip().lower()
        self._attr_options = list(ROOM_LIGHTING_MODE_OPTIONS)
        self._selected_mode: str = ROOM_LIGHTING_MODE_AUTO

    def _get_hass(self) -> Any:
        return getattr(self, "hass", None) or getattr(self.tracker, "hass", None)

    def _get_floorplan(self) -> dict[str, Any]:
        hass = self._get_hass()
        domain_data = (getattr(hass, "data", None) or {}).get(DOMAIN, {}) if hass else {}
        store = domain_data.get(DATA_STORE) if isinstance(domain_data, dict) else None
        if store is None:
            return {}
        get_fp = getattr(store, "get_floorplan", None)
        fp = get_fp() if callable(get_fp) else getattr(store, "floorplan", None)
        return fp if isinstance(fp, dict) else {}

    def _matching_coordinators(self) -> list[RoomPresenceCoordinator]:
        hass = self._get_hass()
        domain_data = (getattr(hass, "data", None) or {}).get(DOMAIN, {}) if hass else {}
        if not isinstance(domain_data, dict):
            return []
        fp = self._get_floorplan()
        matched: list[RoomPresenceCoordinator] = []
        for obj in domain_data.values():
            if not isinstance(obj, RoomPresenceCoordinator):
                continue
            if self._scope_type == "house":
                matched.append(obj)
            else:
                scope = resolve_room_lighting_scope(obj.room_name, obj.config, fp)
                if self._scope_type == "exterior" and scope == "exterior":
                    matched.append(obj)
                elif self._scope_type == "floor" and scope == self._scope_id:
                    matched.append(obj)
        matched.sort(key=lambda c: c.room_name.lower())
        return matched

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
        """Return shared mode if all matching rooms agree, else last selected scope mode."""
        coords = self._matching_coordinators()
        if coords:
            modes = {getattr(c, "lighting_mode", ROOM_LIGHTING_MODE_AUTO) for c in coords}
            if len(modes) == 1:
                only = next(iter(modes))
                self._selected_mode = only
                return only
        return self._selected_mode

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose matching rooms and per-room mode breakdown."""
        coords = self._matching_coordinators()
        cur = self.current_option
        return {
            "scope_type": self._scope_type,
            "scope": self._scope_id,
            "rooms": [c.room_name for c in coords],
            "room_modes": {
                c.room_name: getattr(c, "lighting_mode", ROOM_LIGHTING_MODE_AUTO) for c in coords
            },
            "auto_on_allowed": cur not in (ROOM_LIGHTING_MODE_STAY_OFF, ROOM_LIGHTING_MODE_PAUSED),
            "auto_off_allowed": cur not in (ROOM_LIGHTING_MODE_STAY_ON, ROOM_LIGHTING_MODE_PAUSED),
        }

    async def async_added_to_hass(self) -> None:
        """Restore persisted mode and attach tracker listener."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in ROOM_LIGHTING_MODE_OPTIONS:
            self._selected_mode = last_state.state

    async def async_select_option(self, option: str) -> None:
        """Cascade selected lighting automation mode to all rooms in this scope."""
        raw = str(option or "").strip().lower().replace("_", " ").replace("-", " ")
        canonical = ROOM_LIGHTING_MODE_AUTO
        for opt in ROOM_LIGHTING_MODE_OPTIONS:
            if opt.lower() == raw:
                canonical = opt
                break
        self._selected_mode = canonical
        for coord in self._matching_coordinators():
            coord.set_lighting_mode(canonical, source=self._scope_type)
            coord.async_update_listeners()
        if getattr(self, "hass", None) is not None:
            self._handle_tracker_update()


class HouseLightingModeSelect(ScopedLightingModeSelect):
    """House-wide lighting automation mode selector (cascades to all rooms)."""

    def __init__(self, tracker: Any) -> None:
        super().__init__(
            tracker,
            suffix="house_lighting_mode",
            name="House Lighting Mode",
            scope_type="house",
            scope_id="house",
        )


class ExteriorLightingModeSelect(ScopedLightingModeSelect):
    """Exterior lighting automation mode selector (cascades to exterior_entry / outside rooms)."""

    def __init__(self, tracker: Any) -> None:
        super().__init__(
            tracker,
            suffix="exterior_lighting_mode",
            name="Exterior Lighting Mode",
            scope_type="exterior",
            scope_id="exterior",
        )


class FloorLightingModeSelect(ScopedLightingModeSelect):
    """Floor-wide lighting automation mode selector derived dynamically from floorplan floors."""

    def __init__(self, tracker: Any, floor_id: str, floor_name: str) -> None:
        clean_id = str(floor_id).strip().lower().replace(" ", "_")
        label = str(floor_name or floor_id).strip()
        super().__init__(
            tracker,
            suffix=f"floor_{clean_id}_lighting_mode",
            name=f"{label} Lighting Mode",
            scope_type="floor",
            scope_id=str(floor_id).strip().lower(),
        )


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
        """Expose helper booleans, source scope, and auto-reset window."""
        src = str(getattr(self.coordinator, "lighting_mode_source", "room"))
        reset_sec = float(getattr(self.coordinator, "lighting_mode_auto_reset_sec", 1800.0))
        return {
            "auto_on_allowed": bool(getattr(self.coordinator, "auto_on_allowed", True)),
            "auto_off_allowed": bool(getattr(self.coordinator, "auto_off_allowed", True)),
            "lighting_mode_source": src,
            "auto_reset_after_vacant_sec": reset_sec,
            "auto_reset_active": (
                self.current_option != ROOM_LIGHTING_MODE_AUTO and src == "room" and reset_sec > 0.0
            ),
        }

    async def async_added_to_hass(self) -> None:
        """Restore persisted lighting mode across HA restarts and attach coordinator listener."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in ROOM_LIGHTING_MODE_OPTIONS:
            attrs = getattr(last_state, "attributes", None) or {}
            src = str(attrs.get("lighting_mode_source", "room"))
            self.coordinator.set_lighting_mode(last_state.state, source=src)

    async def async_select_option(self, option: str) -> None:
        """Change the room's lighting automation mode."""
        self.coordinator.set_lighting_mode(option, source="room")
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

    domain_data = hass.data.setdefault(DOMAIN, {})
    entities: list[SelectEntity] = []
    coordinator = domain_data.get(entry.entry_id)
    if isinstance(coordinator, RoomPresenceCoordinator):
        entities.append(RoomLightingModeSelect(coordinator, entry.entry_id))

    tracker = None
    if not domain_data.get("_house_mode_select_registered"):
        tracker = get_house_perimeter_tracker(hass)
        domain_data["_house_mode_select_registered"] = True
        entities.append(HouseOccupancyModeSelect(tracker))
        entities.append(HouseLightingModeSelect(tracker))
        entities.append(ExteriorLightingModeSelect(tracker))

    # Dynamically register one FloorLightingModeSelect per non-exterior floor in the floorplan
    store = domain_data.get(DATA_STORE)
    get_fp = getattr(store, "get_floorplan", None) if store is not None else None
    floorplan = get_fp() if callable(get_fp) else getattr(store, "floorplan", None)
    registered_floors: set[str] = domain_data.setdefault(
        "_floor_lighting_selects_registered", set()
    )
    if isinstance(floorplan, dict):
        for fl in floorplan.get("floors") or []:
            if not isinstance(fl, dict):
                continue
            fl_id = str(fl.get("id") or "").strip().lower()
            if not fl_id or fl_id in EXTERIOR_FLOOR_IDS or fl_id in registered_floors:
                continue
            if tracker is None:
                tracker = get_house_perimeter_tracker(hass)
            registered_floors.add(fl_id)
            fl_name = str(fl.get("name") or fl_id.replace("_", " ").title())
            entities.append(FloorLightingModeSelect(tracker, fl_id, fl_name))

    if entities:
        async_add_entities(entities)
