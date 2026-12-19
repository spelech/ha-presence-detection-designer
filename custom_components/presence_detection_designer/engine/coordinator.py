"""Coordinator managing transitions room state machine, evidence fusion, and LLM verification."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

try:
    from homeassistant.core import callback

    if type(callback).__name__ == "MagicMock":
        raise ImportError
except Exception:  # noqa: BLE001

    def callback(func: Any) -> Any:  # type: ignore[misc]
        """Fallback callback decorator when running outside Home Assistant."""
        return func


from ..const import (
    CONF_LIGHTING_MODE_AUTO_RESET,
    DATA_STORE,
    DEFAULT_LIGHTING_MODE_AUTO_RESET_SEC,
    DOMAIN,
    ROOM_LIGHTING_MODE_AUTO,
    ROOM_LIGHTING_MODE_OPTIONS,
    ROOM_LIGHTING_MODE_PAUSED,
    ROOM_LIGHTING_MODE_STAY_OFF,
    ROOM_LIGHTING_MODE_STAY_ON,
    OccupancyState,
)
from ..notifications import NotificationDispatcher
from ..spatial.spatial_catalog import PRIMARY_BLE_TRACKER_ENTITIES
from .bayesian_engine import BayesianEvaluation
from .causal_context import (
    RoomActuationTracker,
    process_coordinator_actuator_event,
)
from .condition_evaluator import evaluate_all, is_state_stale
from .coordinator_dispatch import (
    _safe_state_getter,
    async_send_coordinator_test_notification,
    attach_coordinator_timer_hooks,
    dispatch_presence_transition,
    evaluate_coordinator_bayesian,
    evaluate_coordinator_hmm,
    is_coupled_hmm_active,
    notify_connected_rooms_if_active,
    process_coordinator_trigger_event,
    record_coordinator_timeline_snapshot,
    resolve_global_llm_defaults,
    seed_coordinator_from_hmm_state,
    sync_coordinator_evidence,
)
from .coordinator_helpers import (
    apply_coordinator_config_fields,
    is_condition_contradicted_by_ble,
)
from .sensor_reliability import classify_sensor_reliability, is_camera_entity
from .state_machine import RoomPresenceStateMachine

__all__ = ["RoomPresenceCoordinator", "_safe_state_getter"]

_LOGGER = logging.getLogger(__name__)


class RoomPresenceCoordinator:
    """Coordinates transitions state machine, spatial/Bayesian evidence, entity listeners, and LLM checks."""

    def __init__(
        self,
        hass: Any,
        entry_id: str,
        config: dict[str, Any],
    ) -> None:
        self.hass = hass
        self.entry_id = entry_id
        self.config = dict(config)

        self._listeners: list[Callable[[], None]] = []
        self._unsub_trackers: list[Callable[[], None]] = []
        self._previous_presence = False
        self._occupied_start_time: float | None = None
        self._last_adjacent_arrival: str | None = None
        self._notification_dispatcher = NotificationDispatcher()
        self.actuation_tracker = RoomActuationTracker()
        self.monitored_actuator_entities: list[str] = []
        self.last_bayesian_eval: BayesianEvaluation | None = None
        self.last_hmm_snapshot: Any = None
        self.last_spatial_estimate: dict[str, Any] | None = None
        self._last_spatial_frame: dict[str, Any] | None = None
        self._settling_entity: str | None = None
        self._settling_ts: float = 0.0
        self._last_corroborated_path: list[str] | None = None
        self._last_suppressed_reason: str | None = None
        self.lighting_mode: str = ROOM_LIGHTING_MODE_AUTO
        self.lighting_mode_source: str = "room"
        self._lighting_mode_vacant_since: float | None = None

        self._active_triggers: set[str] = set()
        self._active_condition_descs: list[str] = []
        self._last_trigger_entity: str | None = None
        self._bayesian_drives_occupancy: bool = False
        self.pir_validation_enabled: bool = False
        self.pir_validator: Any = None
        self.state_machine: RoomPresenceStateMachine = None  # type: ignore[assignment]

        self._apply_config_fields(self.config, preserve_state=False)

    def _resolve_global_llm_defaults(self, config: dict[str, Any]) -> dict[str, Any]:
        """Merge global_settings from PDDStore for any unset LLM fields."""
        return resolve_global_llm_defaults(self.hass, config)

    def _apply_config_fields(self, config: dict[str, Any], preserve_state: bool = False) -> None:
        """Populate coordinator attributes and state machine from config dict."""
        apply_coordinator_config_fields(self, config, preserve_state=preserve_state)

    async def async_apply_config_in_place(self, new_config: dict[str, Any]) -> None:
        """Hot-apply an updated configuration without losing active room presence or entity listeners."""
        self._unsubscribe_trackers()
        self._apply_config_fields(new_config, preserve_state=True)
        await self.async_setup()
        self.async_update_listeners()

    def async_add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        """Add listener for state updates."""
        self._listeners.append(update_callback)

        def remove_listener() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return remove_listener

    @callback
    def async_update_listeners(self) -> None:
        """Notify all registered entity listeners and dispatch transition events."""
        for update_callback in self._listeners:
            try:
                update_callback()
            except Exception as err:  # noqa: BLE001
                _LOGGER.error("Error updating presence listener: %s", err)

        dispatch_presence_transition(self)

    def _attach_ha_timer_hooks(self) -> None:
        """Attach Home Assistant async timer callbacks to the state machine."""
        attach_coordinator_timer_hooks(self)

    async def async_setup(self) -> None:
        """Start listening to entity state changes and schedule event-driven timers."""
        if not self.hass or not hasattr(self.hass, "states"):
            return

        import datetime

        from homeassistant.helpers.event import (
            async_track_state_change_event,
            async_track_time_interval,
        )

        self._attach_ha_timer_hooks()

        if self.trigger_entities:
            unsub = async_track_state_change_event(
                self.hass,
                self.trigger_entities,
                self._handle_trigger_change,
            )
            self._unsub_trackers.append(unsub)

        if self.boundary_entities:
            unsub = async_track_state_change_event(
                self.hass,
                self.boundary_entities,
                self._handle_boundary_change,
            )
            self._unsub_trackers.append(unsub)

        cond_entities = [c["entity_id"] for c in self.conditions if c.get("entity_id")]
        if cond_entities:
            unsub = async_track_state_change_event(
                self.hass,
                cond_entities,
                self._handle_condition_change,
            )
            self._unsub_trackers.append(unsub)

        already_tracked = set(self.trigger_entities) | set(cond_entities)
        bayesian_only_entities = [
            obs["entity_id"]
            for obs in self.bayesian_observations
            if obs.get("entity_id") and obs["entity_id"] not in already_tracked
        ]
        store = (
            self.hass.data.get(DOMAIN, {}).get(DATA_STORE)
            if isinstance(getattr(self.hass, "data", None), dict)
            else None
        )
        if store is not None and isinstance(getattr(store, "global_settings", None), dict):
            for b_eid in store.global_settings.get("ble_trackers") or []:
                if b_eid and b_eid not in already_tracked:
                    bayesian_only_entities.append(b_eid)
        if any(
            classify_sensor_reliability(eid).category == "power_monitor" for eid in cond_entities
        ):
            for b_eid in PRIMARY_BLE_TRACKER_ENTITIES:
                if b_eid not in already_tracked:
                    bayesian_only_entities.append(b_eid)
        for aux_eid in (
            *(self.config.get("pet_entities") or ()),
            *(self.config.get("shade_entities") or ()),
        ):
            if aux_eid and aux_eid not in already_tracked:
                bayesian_only_entities.append(aux_eid)
        if bayesian_only_entities:
            unsub = async_track_state_change_event(
                self.hass,
                list(dict.fromkeys(bayesian_only_entities)),
                self._handle_bayesian_change,
            )
            self._unsub_trackers.append(unsub)

        if self.monitored_actuator_entities:
            unsub = async_track_state_change_event(
                self.hass,
                self.monitored_actuator_entities,
                self._handle_actuator_change,
            )
            self._unsub_trackers.append(unsub)

        unsub_tick = async_track_time_interval(
            self.hass,
            self._async_handle_tick,
            datetime.timedelta(seconds=1),
        )
        self._unsub_trackers.append(unsub_tick)
        seed_coordinator_from_hmm_state(self)
        self.async_refresh_all_states()

    def _unsubscribe_trackers(self) -> None:
        """Unsubscribe entity state listeners and cancel active state timers without clearing entity listeners."""
        for unsub in self._unsub_trackers:
            try:
                unsub()
            except Exception:  # noqa: BLE001
                pass
        self._unsub_trackers.clear()
        if self.state_machine is not None:
            self.state_machine._cancel_timer()
        if self.pir_validator is not None:
            self.pir_validator._cancel_timer()

    def async_unload(self) -> None:
        """Unsubscribe all entity listeners and timers."""
        self._unsubscribe_trackers()
        self._listeners.clear()

    def async_refresh_all_states(self) -> None:
        """Evaluate current HA states for triggers, conditions, and Bayesian/spatial fusion."""
        if not self.hass or not hasattr(self.hass, "states"):
            return

        from .camera_guard import is_camera_verification_rejected

        cam_rejected = is_camera_verification_rejected(self)
        self._active_triggers.clear()
        for t_eid in self.trigger_entities:
            if not classify_sensor_reliability(t_eid).is_human_exclusive:
                continue
            if cam_rejected and is_camera_entity(t_eid):
                continue
            st_obj = _safe_state_getter(self.hass, t_eid)
            if st_obj is not None and not is_state_stale(st_obj, max_age_seconds=60.0):
                if st_obj.state in ("on", "playing", "home"):
                    self._active_triggers.add(t_eid)
                    self._last_trigger_entity = t_eid

        self._eval_conditions_and_update()

    def _eval_bayesian_and_update(self) -> BayesianEvaluation | None:
        """Evaluate Bayesian sensor fusion across all configured observations and negative-space geometry."""
        return evaluate_coordinator_bayesian(self)

    def _sync_state_machine_evidence(self) -> None:
        """Normalize current triggers/conditions/Bayesian/spatial state and apply to state machine."""
        sync_coordinator_evidence(self)

    def _is_guest_mode_active(self) -> bool:
        """Return True if global Guest Mode is currently enabled."""
        if not self.hass or not isinstance(getattr(self.hass, "data", None), dict):
            return False
        store = self.hass.data.get(DOMAIN, {}).get(DATA_STORE)
        if store is not None and isinstance(getattr(store, "global_settings", None), dict):
            return bool(store.global_settings.get("guest_mode_enabled", False))
        return False

    def _is_definitive_tracker_pinned(self) -> bool:
        """Return True if Resident A's definitive BLE tracker or workstation load pins him to this room."""
        return bool(
            isinstance(self.last_spatial_estimate, dict)
            and self.last_spatial_estimate.get("definitive_tracker_pinned")
        )

    def notify_adjacent_occupancy(self, from_room_name: str) -> bool:
        """Clear cooling or PIR-latched room immediately if an adjacent connected room just detected an occupant."""
        if self._is_guest_mode_active() or self._is_definitive_tracker_pinned():
            return False
        if self.state_machine.handle_adjacent_room_occupied(from_room_name):
            self._active_triggers = {
                t for t in self._active_triggers if not classify_sensor_reliability(t).is_pir
            }
            if self.pir_validator is not None:
                self.pir_validator.active_pir_sensors.clear()
                self.pir_validator.pir_cleared()
            self._last_adjacent_arrival = f"Entered from {from_room_name}"
            self._record_timeline_snapshot()
            self.async_update_listeners()
            return True
        return False

    def _notify_connected_rooms_if_active(self) -> None:
        """Notify connected adjacent rooms when this room actively detects an occupant."""
        notify_connected_rooms_if_active(self)

    def _record_timeline_snapshot(self) -> None:
        """Record a compact sensor & state snapshot into PDDStore's rolling timeline buffer."""
        record_coordinator_timeline_snapshot(self)

    def _refresh_condition_descs(self) -> None:
        """Evaluate sustaining conditions, suppressing machine-power holds contradicted by BLE."""
        if not self.hass or not hasattr(self.hass, "states"):
            return

        any_active, descs = evaluate_all(
            self.conditions,
            lambda eid: (
                None
                if (
                    self.actuation_tracker.is_entity_auto_latched(eid)
                    or is_condition_contradicted_by_ble(self, eid)
                )
                else _safe_state_getter(self.hass, eid)
            ),
        )
        self._active_condition_descs = list(descs) if any_active else []

    def _eval_conditions_and_update(self) -> None:
        """Evaluate sustaining conditions and Bayesian/spatial observations."""
        if not self.hass or not hasattr(self.hass, "states"):
            return

        if is_coupled_hmm_active(self):
            evaluate_coordinator_hmm(self)
            return

        self._refresh_condition_descs()
        if not self._eval_bayesian_and_update():
            self._sync_state_machine_evidence()

    @callback
    def _handle_actuator_change(self, event: Any) -> None:
        """Handle manual wall switch, Google Assistant voice, or UI actuation event."""
        process_coordinator_actuator_event(self, event)

    @callback
    def _handle_trigger_change(self, event: Any) -> None:
        """Handle trigger sensor event with transient shielding and rate-limiting cooldown."""
        process_coordinator_trigger_event(self, event)

    @callback
    def _handle_boundary_change(self, event: Any) -> None:
        """Forward exterior door open/close events to HousePerimeterTracker (decoupled from room state)."""
        to_state = event.data.get("new_state")
        entity_id = event.data.get("entity_id")
        if not to_state or not entity_id:
            return

        is_open = to_state.state in ("on", "open", "opening")
        if is_open:
            self._cam_verify_rejected_until = 0.0
        if is_coupled_hmm_active(self):
            evaluate_coordinator_hmm(self)
            self.async_update_listeners()
            return
        if self.hass:
            from ..spatial.house_perimeter import get_house_perimeter_tracker

            get_house_perimeter_tracker(self.hass).handle_door_state_change(
                entity_id=entity_id,
                is_open=is_open,
            )
        self.async_update_listeners()

    @callback
    def _handle_condition_change(self, _event: Any) -> None:
        """Handle condition entity state change."""
        self._eval_conditions_and_update()
        self.async_update_listeners()

    @callback
    def _handle_bayesian_change(self, _event: Any) -> None:
        """Handle state change on a Bayesian or BLE entity."""
        self._refresh_condition_descs()
        self._eval_bayesian_and_update()
        self.async_update_listeners()

    @property
    def auto_on_allowed(self) -> bool:
        """Return True when automatic entry lighting is permitted by lighting_mode."""
        return self.lighting_mode not in (ROOM_LIGHTING_MODE_STAY_OFF, ROOM_LIGHTING_MODE_PAUSED)

    @property
    def auto_off_allowed(self) -> bool:
        """Return True when automatic vacancy shut-off is permitted by lighting_mode."""
        return self.lighting_mode not in (ROOM_LIGHTING_MODE_STAY_ON, ROOM_LIGHTING_MODE_PAUSED)

    @property
    def lighting_mode_auto_reset_sec(self) -> float:
        """Return seconds of continuous vacancy before non-Auto lighting_mode resets (0 = disabled)."""
        try:
            return max(
                0.0,
                float(
                    self.config.get(
                        CONF_LIGHTING_MODE_AUTO_RESET, DEFAULT_LIGHTING_MODE_AUTO_RESET_SEC
                    )
                ),
            )
        except (TypeError, ValueError):
            return float(DEFAULT_LIGHTING_MODE_AUTO_RESET_SEC)

    def set_lighting_mode(self, mode: str, *, source: str = "room") -> str:
        """Normalize and apply a room lighting automation mode with its origin scope."""
        raw = str(mode or "").strip().lower().replace("_", " ").replace("-", " ")
        canonical = ROOM_LIGHTING_MODE_AUTO
        for opt in ROOM_LIGHTING_MODE_OPTIONS:
            if opt.lower() == raw:
                canonical = opt
                break
        norm_source = str(source or "room").strip().lower()
        if norm_source not in ("room", "floor", "exterior", "house", "schedule"):
            norm_source = "room"
        if canonical == ROOM_LIGHTING_MODE_AUTO:
            norm_source = "room"
        if canonical != self.lighting_mode or norm_source != self.lighting_mode_source:
            _LOGGER.info(
                "Room '%s' lighting_mode changed: %s (%s) -> %s (%s)",
                self.room_name,
                self.lighting_mode,
                self.lighting_mode_source,
                canonical,
                norm_source,
            )
            self.lighting_mode = canonical
            self.lighting_mode_source = norm_source
        self._lighting_mode_vacant_since = None
        return self.lighting_mode

    def check_lighting_mode_auto_reset(self, now_ts: float | None = None) -> bool:
        """Auto-reset single-room non-Auto lighting_mode back to Auto after sustained vacancy.

        House-, floor-, and exterior-scoped modes stay sticky until explicitly changed back
        to Auto so vacant rooms on other floors do not silently revert while a whole-house
        or floor-wide mode (e.g., cleaners or party mode) is active.
        """
        if self.lighting_mode == ROOM_LIGHTING_MODE_AUTO:
            self._lighting_mode_vacant_since = None
            return False
        if self.lighting_mode_source != "room":
            self._lighting_mode_vacant_since = None
            return False
        if self.state_machine is not None and self.state_machine.is_present:
            self._lighting_mode_vacant_since = None
            return False
        reset_sec = self.lighting_mode_auto_reset_sec
        if reset_sec <= 0.0:
            return False
        ts = time.time() if now_ts is None else float(now_ts)
        if self._lighting_mode_vacant_since is None:
            self._lighting_mode_vacant_since = ts
            return False
        if (ts - self._lighting_mode_vacant_since) >= reset_sec:
            _LOGGER.info(
                "Room '%s' lighting_mode auto-reset to Auto after %.0fs vacancy",
                self.room_name,
                ts - self._lighting_mode_vacant_since,
            )
            self.lighting_mode = ROOM_LIGHTING_MODE_AUTO
            self.lighting_mode_source = "room"
            self._lighting_mode_vacant_since = None
            return True
        return False

    async def _async_handle_tick(self, _now: Any) -> None:
        """Advance deadline clock for virtual/non-timer environments and update cooling listeners."""
        if self.check_lighting_mode_auto_reset():
            self.async_update_listeners()
        if (
            self.actuation_tracker is not None
            and not self.state_machine.is_present
            and self.actuation_tracker.manual_intent == "manual_off_suppressed"
        ):
            from .causal_context import DEFAULT_MANUAL_OFF_BOUNDED_VACANCY_SEC
            from .coordinator_dispatch import has_corroborated_exit

            inactivity_cap = float(
                self.config.get("inactivity_timeout", DEFAULT_MANUAL_OFF_BOUNDED_VACANCY_SEC)
            )
            if (
                has_corroborated_exit(self, self.actuation_tracker.last_manual_ts)
                and self.actuation_tracker.on_corroborated_exit()
            ) or self.actuation_tracker.check_bounded_vacancy_expiry(max_vacant_sec=inactivity_cap):
                self.async_update_listeners()
        if is_coupled_hmm_active(self):
            evaluate_coordinator_hmm(self)
            return

        if self.hass:
            from ..spatial.house_perimeter import get_house_perimeter_tracker

            get_house_perimeter_tracker(self.hass).reconcile_headcount()

        if self.pir_validator is not None:
            self.pir_validator.advance_time(0.0 if self.pir_validator._timer_scheduler else 1.0)
        action = self.state_machine.advance_time(
            0.0 if self.state_machine._timer_scheduler else 1.0
        )
        if action == "REQUEST_LLM_VERIFY":
            if self._is_guest_mode_active():
                self.state_machine.handle_llm_result(
                    False, "Skipped LLM verification in Guest Mode"
                )
                self.async_update_listeners()
                return
            self.async_update_listeners()
            await self.async_run_llm_verification()
        elif action in ("VACATED", "HOLD_EXPIRED"):
            self._record_timeline_snapshot()
            self.async_update_listeners()
        elif self.state_machine.is_cooling_down:
            self.async_update_listeners()

    async def async_run_llm_verification(self, camera_entity_override: str | None = None) -> None:
        """Capture snapshot and run LLM verification."""
        from .camera_guard import DEFAULT_CAM_REJECT_COOLDOWN_SEC

        target_camera = (
            camera_entity_override.strip()
            if isinstance(camera_entity_override, str) and camera_entity_override.strip()
            else self.camera_entity
        )
        image_bytes = await self.verifier.async_acquire_snapshot(
            camera_entity_id=target_camera,
            direct_url=self.camera_snapshot_url,
        )
        if not image_bytes:
            _LOGGER.warning("Could not acquire snapshot for %s, vacating", self.room_name)
            self.state_machine.handle_llm_result(False, "Failed to capture snapshot")
            self.async_update_listeners()
            return

        detected, reasoning = await self.verifier.async_verify(image_bytes)
        if not detected:
            self._cam_verify_rejected_until = time.time() + DEFAULT_CAM_REJECT_COOLDOWN_SEC
            self._active_triggers = {
                t for t in self._active_triggers if not is_camera_entity(str(t))
            }
        else:
            self._cam_verify_rejected_until = 0.0
        self.state_machine.handle_llm_result(detected, reasoning)
        self._record_timeline_snapshot()
        self.async_update_listeners()

    async def async_manual_verify(self, camera_entity: str | None = None) -> None:
        """Trigger immediate LLM verification."""
        if self.state_machine.state == OccupancyState.OCCUPIED_COOLING:
            self.state_machine.trigger("countdown_expired", reason="Manual verification triggered")
        self.async_update_listeners()
        await self.async_run_llm_verification(camera_entity_override=camera_entity)

    async def async_explain_presence(self, use_llm: bool = True) -> dict[str, Any]:
        """Return natural-language explanation and YAML equivalents for this room."""
        self._eval_bayesian_and_update()
        live_explanation = self.state_machine.build_natural_language_explanation()
        result = await self.verifier.async_explain_presence(
            room_config=self.config,
            live_explanation=live_explanation,
            use_llm=use_llm,
        )
        result["entry_id"] = self.entry_id
        result["bayesian_probability_pct"] = self.state_machine.bayesian_probability_pct
        result["occupancy_state"] = str(self.state_machine.state)
        result["is_present"] = self.state_machine.is_present
        return result

    async def async_send_test_notification(
        self,
        service: str | None = None,
        target: str | None = None,
        verbosity: str | None = None,
    ) -> bool:
        """Send a test diagnostic notification via Home Assistant notify.* service."""
        return await async_send_coordinator_test_notification(
            self, service=service, target=target, verbosity=verbosity
        )
