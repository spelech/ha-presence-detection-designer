"""Authenticated HTTP API views for the Presence Detection Designer Visual Studio panel."""

from __future__ import annotations

import logging
import time
from typing import Any

from ..const import (
    CONF_BAYESIAN_OBSERVATIONS,
    CONF_BAYESIAN_PRIOR,
    CONF_BAYESIAN_THRESHOLD,
    DEFAULT_BAYESIAN_PRIOR,
    DEFAULT_BAYESIAN_THRESHOLD,
    DOMAIN,
    LLMProviderType,
)
from ..diagnostics.spatial_inference import evaluate_spatial_frame
from ..engine.bayesian_engine import (
    build_effective_observations,
    classify_sensor_reliability,
    config_to_yaml_representations,
    evaluate_bayesian,
    explain_config_in_natural_language,
    parse_yaml_or_dict_to_config,
)
from ..engine.coordinator import RoomPresenceCoordinator, _safe_state_getter
from ..engine.room_roles import serialize_room_role_profiles
from ..llm.llm_verifier import LLMVerifier
from ..spatial.spatial_topology import compile_floorplan_topology
from ..store import async_get_store
from .view_serializers import (
    HomeAssistantView,
    async_apply_and_persist_room_config,
    build_combinatorics_preview,
    build_presets_metadata,
    collect_ha_areas_and_entities,
    serialize_room_coordinator,
    serialize_sensor_weights,
)
from .views_analytics import (
    PDDReplayView,
    PDDStatisticsView,
    PDDTimelineReconstructionView,
)
from .views_presets import PDDDevicePresetsView
from .views_spatial import (
    PDDCameraAlignView,
    PDDFloorplanView,
    PDDNotificationTestView,
    PDDStateGraphView,
)

__all__ = [
    "HomeAssistantView",
    "PDDCameraAlignView",
    "PDDDevicePresetsView",
    "PDDFloorplanView",
    "PDDGlobalSettingsView",
    "PDDNotificationTestView",
    "PDDOverviewView",
    "PDDPreviewBayesianView",
    "PDDReplayView",
    "PDDRoomActionView",
    "PDDRoomConfigView",
    "PDDRoomRollbackView",
    "PDDStateGraphView",
    "PDDStatisticsView",
    "PDDTimelineReconstructionView",
    "PDDTranslateView",
    "async_apply_and_persist_room_config",
    "async_register_views",
    "build_combinatorics_preview",
    "build_presets_metadata",
    "collect_ha_areas_and_entities",
    "serialize_room_coordinator",
]

_LOGGER = logging.getLogger(__name__)


class PDDOverviewView(HomeAssistantView):
    """Return all rooms, live Bayesian breakdowns, .storage settings, areas, and candidate entities."""

    url = "/api/presence_detection_designer/overview"
    name = "api:presence_detection_designer:overview"
    requires_auth = True

    async def get(self, request: Any) -> Any:
        """Handle GET /api/presence_detection_designer/overview."""
        hass = request.app["hass"]
        store = await async_get_store(hass)

        rooms_payload: list[dict[str, Any]] = []
        domain_data = hass.data.get(DOMAIN, {})
        for eid, coordinator in list(domain_data.items()):
            if not isinstance(coordinator, RoomPresenceCoordinator):
                continue
            revs = store.get_revisions(eid)
            rooms_payload.append(serialize_room_coordinator(coordinator, revisions=revs))

        rooms_payload.sort(key=lambda r: str(r.get("room_name", "")).lower())
        areas, entities = collect_ha_areas_and_entities(hass)
        floorplan = store.get_floorplan()
        compiled_topology = compile_floorplan_topology(floorplan)
        guest_mode_enabled = bool(store.global_settings.get("guest_mode_enabled", False))
        neg_space_enabled = (
            bool(store.global_settings.get("negative_space_enabled", True))
            and not guest_mode_enabled
        )
        ble_decider_enabled = bool(store.global_settings.get("ble_decider_enabled", False))

        def _live_state_str(eid: str) -> str:
            st = _safe_state_getter(hass, eid)
            return str(st.state) if st is not None else "off"

        now_ts = time.time()
        from ..spatial.resident_presence import HousePresenceContext

        house_context = None
        ble_hub = getattr(store, "ble_hub", None)
        if ble_hub is not None and callable(getattr(ble_hub, "sync_trackers", None)):
            ble_hub.sync_trackers(hass, list(store.global_settings.get("ble_trackers") or []))
        resident_resolver = getattr(store, "resident_resolver", None)
        if resident_resolver is not None and callable(getattr(resident_resolver, "evaluate", None)):
            raw_ctx = resident_resolver.evaluate(
                hass,
                store.global_settings,
                now_ts=now_ts,
                ble_hub=ble_hub,
                update_auto_guest=False,
            )
            if isinstance(raw_ctx, HousePresenceContext):
                house_context = raw_ctx
                guest_mode_enabled = bool(house_context.effective_guest_mode)

        spatial_inference = evaluate_spatial_frame(
            floorplan=floorplan,
            compiled_topology=compiled_topology,
            state_getter=_live_state_str,
            prev_frame=getattr(store, "_last_spatial_frame", None),
            now_ts=now_ts,
            negative_space_enabled=neg_space_enabled,
            guest_mode_enabled=guest_mode_enabled,
            ble_decider_enabled=ble_decider_enabled,
        )
        if house_context is not None:
            spatial_inference["house_context"] = house_context.summary_dict()
        if hasattr(store, "ekf_manager"):
            from ..spatial.ble_kalman_tracker import update_house_ekf_from_hass

            spatial_inference["ekf_tracks"] = update_house_ekf_from_hass(
                store.ekf_manager,
                hass,
                floorplan,
                spatial_inference,
                now_ts,
                list(store.global_settings.get("ble_trackers") or []),
                ble_hub=ble_hub,
                ble_ranges_provider=getattr(store, "_ble_ranges_provider", None),
                house_context=house_context,
            )
        store._last_spatial_frame = spatial_inference

        return self.json(
            {
                "rooms": rooms_payload,
                "global_settings": store.global_settings,
                "areas": areas,
                "entities": entities,
                "presets": build_presets_metadata(),
                "room_role_profiles": serialize_room_role_profiles(),
                "device_presets": store.get_device_presets(),
                "floorplan": floorplan,
                "compiled_topology": compiled_topology,
                "spatial_inference": spatial_inference,
            }
        )


class PDDRoomConfigView(HomeAssistantView):
    """Save and hot-apply configuration updates for a room."""

    url = "/api/presence_detection_designer/room/{entry_id}"
    name = "api:presence_detection_designer:room_config"
    requires_auth = True

    async def post(self, request: Any, entry_id: str) -> Any:
        """Handle POST /api/presence_detection_designer/room/{entry_id}."""
        hass = request.app["hass"]
        try:
            body = await request.json()
        except Exception as err:  # noqa: BLE001
            return self.json({"error": f"Invalid JSON body: {err}"}, status_code=400)

        raw_cfg = body.get("yaml_config") or body.get("config") or body
        note = str(body.get("note") or "Updated via Design Studio")

        try:
            room_payload = await async_apply_and_persist_room_config(
                hass=hass,
                entry_id=entry_id,
                raw_config=raw_cfg,
                note=note,
                record_revision=True,
            )
            return self.json({"status": "ok", "room": room_payload})
        except Exception as err:  # noqa: BLE001
            _LOGGER.error("Failed to update room %s: %s", entry_id, err)
            return self.json({"error": str(err)}, status_code=400)


class PDDRoomRollbackView(HomeAssistantView):
    """Rollback a room's configuration to a previous .storage revision."""

    url = "/api/presence_detection_designer/room/{entry_id}/rollback"
    name = "api:presence_detection_designer:room_rollback"
    requires_auth = True

    async def post(self, request: Any, entry_id: str) -> Any:
        """Handle POST /api/presence_detection_designer/room/{entry_id}/rollback."""
        hass = request.app["hass"]
        store = await async_get_store(hass)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}

        rev_idx = int(body.get("revision_index", 0))
        try:
            restored_cfg = await store.async_rollback_room(entry_id, rev_idx)
            room_payload = await async_apply_and_persist_room_config(
                hass=hass,
                entry_id=entry_id,
                raw_config=restored_cfg,
                note="Restored from revision",
                record_revision=False,
            )
            return self.json({"status": "ok", "room": room_payload})
        except Exception as err:  # noqa: BLE001
            return self.json({"error": str(err)}, status_code=400)


class PDDRoomActionView(HomeAssistantView):
    """Trigger immediate room actions (force_refresh, verify_presence, set_override)."""

    url = "/api/presence_detection_designer/room/{entry_id}/action"
    name = "api:presence_detection_designer:room_action"
    requires_auth = True

    async def post(self, request: Any, entry_id: str) -> Any:
        """Handle POST /api/presence_detection_designer/room/{entry_id}/action."""
        hass = request.app["hass"]
        store = await async_get_store(hass)
        coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
        if not isinstance(coordinator, RoomPresenceCoordinator):
            return self.json({"error": f"Room {entry_id} not found"}, status_code=404)

        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}

        action = str(body.get("action", "force_refresh"))
        if action == "verify_presence":
            cam_override = body.get("camera_entity")
            await coordinator.async_manual_verify(
                camera_entity=str(cam_override).strip() if cam_override else None
            )
        elif action == "set_override":
            enabled = bool(body.get("enabled", not coordinator.state_machine.override))
            coordinator.state_machine.set_override(enabled)
            coordinator.async_update_listeners()
        elif action == "set_lighting_mode":
            coordinator.set_lighting_mode(str(body.get("mode", "Auto")))
            coordinator.async_update_listeners()
        else:
            coordinator.async_refresh_all_states()
            coordinator.async_update_listeners()

        return self.json(
            {
                "status": "ok",
                "room": serialize_room_coordinator(
                    coordinator, revisions=store.get_revisions(entry_id)
                ),
            }
        )


class PDDPreviewBayesianView(HomeAssistantView):
    """Stateless live preview of draft Bayesian parameters and observations."""

    url = "/api/presence_detection_designer/preview_bayesian"
    name = "api:presence_detection_designer:preview_bayesian"
    requires_auth = True

    async def post(self, request: Any) -> Any:
        """Handle POST /api/presence_detection_designer/preview_bayesian."""
        hass = request.app["hass"]
        try:
            body = await request.json()
        except Exception as err:  # noqa: BLE001
            return self.json({"error": f"Invalid JSON: {err}"}, status_code=400)

        raw_cfg = body.get("yaml_config") or body.get("config") or body
        normalized = parse_yaml_or_dict_to_config(raw_cfg)

        prior = float(normalized.get(CONF_BAYESIAN_PRIOR, DEFAULT_BAYESIAN_PRIOR))
        threshold = float(normalized.get(CONF_BAYESIAN_THRESHOLD, DEFAULT_BAYESIAN_THRESHOLD))
        observations = normalized.get(CONF_BAYESIAN_OBSERVATIONS) or build_effective_observations(
            normalized
        )
        store = await async_get_store(hass)
        gs = getattr(store, "global_settings", None)
        ble_active = (
            bool(body["ble_decider_enabled"])
            if "ble_decider_enabled" in body
            else (
                bool(gs.get("ble_decider_enabled", False))
                if isinstance(gs, dict) and "ble_decider_enabled" in gs
                else True
            )
        )
        suppressed_eids: set[str] = set()
        if not ble_active:
            for obs in observations:
                eid_str = str(obs.get("entity_id", "")).strip()
                if eid_str and classify_sensor_reliability(eid_str).category == "ble_tracker":
                    suppressed_eids.add(eid_str)

        evaluation = evaluate_bayesian(
            observations=observations,
            state_getter=lambda eid: (
                None if eid in suppressed_eids else _safe_state_getter(hass, eid)
            ),
            prior=prior,
            threshold=threshold,
        )
        combinatorics = build_combinatorics_preview(
            prior=prior,
            threshold=threshold,
            observations=observations,
        )
        yamls = config_to_yaml_representations(normalized)
        guide = explain_config_in_natural_language(normalized)

        return self.json(
            {
                "probability": evaluation.probability,
                "probability_pct": evaluation.probability_pct,
                "is_occupied": evaluation.is_occupied,
                "prior_pct": round(prior * 100.0, 1),
                "threshold_pct": round(threshold * 100.0, 1),
                "active_observations": evaluation.active_observations,
                "inactive_observations": evaluation.inactive_observations,
                "natural_language_summary": evaluation.natural_language_summary,
                "combinatorics": combinatorics,
                "sensor_weights": serialize_sensor_weights(observations),
                "rule_guide": guide,
                "ha_bayesian_yaml": yamls.get("ha_bayesian_yaml", ""),
                "designer_yaml": yamls.get("designer_yaml", ""),
            }
        )


class PDDGlobalSettingsView(HomeAssistantView):
    """Update shared global settings in .storage/presence_detection_designer."""

    url = "/api/presence_detection_designer/global_settings"
    name = "api:presence_detection_designer:global_settings"
    requires_auth = True

    async def post(self, request: Any) -> Any:
        """Handle POST /api/presence_detection_designer/global_settings."""
        hass = request.app["hass"]
        store = await async_get_store(hass)
        try:
            body = await request.json()
        except Exception as err:  # noqa: BLE001
            return self.json({"error": f"Invalid JSON: {err}"}, status_code=400)

        updated_gs = await store.async_update_global_settings(body)

        for coord in hass.data.get(DOMAIN, {}).values():
            if isinstance(coord, RoomPresenceCoordinator):
                coord._apply_config_fields(coord.config, preserve_state=True)

        from ..spatial.perimeter_helpers import async_apply_global_settings_side_effects

        await async_apply_global_settings_side_effects(hass, body, updated_gs)
        return self.json({"status": "ok", "global_settings": updated_gs})


class PDDTranslateView(HomeAssistantView):
    """Translate between natural language and YAML/Designer configuration."""

    url = "/api/presence_detection_designer/translate"
    name = "api:presence_detection_designer:translate"
    requires_auth = True

    async def post(self, request: Any) -> Any:
        """Handle POST /api/presence_detection_designer/translate."""
        hass = request.app["hass"]
        store = await async_get_store(hass)
        try:
            body = await request.json()
        except Exception as err:  # noqa: BLE001
            return self.json({"error": f"Invalid JSON: {err}"}, status_code=400)

        entry_id = body.get("entry_id")
        room_name = body.get("room_name")
        raw_dir = str(body.get("direction", "auto"))
        if raw_dir in ("yaml_to_nl", "to_natural_language"):
            direction = "to_natural_language"
        elif raw_dir in ("nl_to_yaml", "to_yaml"):
            direction = "to_yaml"
        else:
            direction = "auto"
        description = body.get("description")
        yaml_config = body.get("yaml_config")
        use_llm = bool(body.get("use_llm", True))

        gs = store.global_settings
        verifier = LLMVerifier(
            hass=hass,
            provider_type=gs.get("llm_provider_type", LLMProviderType.VISION_API),
            agent_id=gs.get("llm_agent_id"),
            api_url=gs.get("llm_api_url"),
            api_key=gs.get("llm_api_key"),
            model=gs.get("llm_model"),
        )

        if entry_id and isinstance(
            hass.data.get(DOMAIN, {}).get(entry_id), RoomPresenceCoordinator
        ):
            coord: RoomPresenceCoordinator = hass.data[DOMAIN][entry_id]
            verifier = coord.verifier
            if not room_name:
                room_name = coord.room_name
            if not yaml_config and not description:
                yaml_config = coord.config

        _, all_entities = collect_ha_areas_and_entities(hass)
        room_tokens = (
            [t for t in str(room_name).lower().replace("'", "").split() if len(t) > 2]
            if room_name
            else []
        )
        candidates = [
            {"entity_id": e["entity_id"], "name": e["name"], "state": e["state"]}
            for e in all_entities
            if not room_tokens
            or any(tok in f"{e['entity_id']} {e['name']}".lower() for tok in room_tokens)
            or "ble_area" in e["entity_id"]
        ][:80]

        result = await verifier.async_translate_config(
            direction=direction,
            room_name=room_name,
            description=description,
            yaml_config=yaml_config,
            available_entities=candidates,
            use_llm=use_llm,
        )
        if "natural_language_explanation" in result and "natural_language" not in result:
            result["natural_language"] = result["natural_language_explanation"]
        if "designer_config" in result and "config" not in result:
            result["config"] = result["designer_config"]
        return self.json(result)


def async_register_views(hass: Any) -> None:
    """Register all HTTP API views for Presence Detection Designer once."""
    if not hass or not hasattr(hass, "http") or not hasattr(hass.http, "register_view"):
        return
    from .mcp_view import PDDDiagnosticsView, PDDMCPView

    for view_cls in (
        PDDOverviewView,
        PDDRoomConfigView,
        PDDRoomRollbackView,
        PDDRoomActionView,
        PDDPreviewBayesianView,
        PDDGlobalSettingsView,
        PDDTranslateView,
        PDDStateGraphView,
        PDDStatisticsView,
        PDDReplayView,
        PDDFloorplanView,
        PDDDevicePresetsView,
        PDDCameraAlignView,
        PDDNotificationTestView,
        PDDTimelineReconstructionView,
        PDDDiagnosticsView,
        PDDMCPView,
    ):
        hass.http.register_view(view_cls())
