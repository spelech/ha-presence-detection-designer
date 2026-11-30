"""HTTP API view for managing built-in and user-defined hardware device model presets."""

from __future__ import annotations

import logging
from typing import Any

from ..spatial.floorplan_presets import DEVICE_MODEL_PRESETS
from ..store import async_get_store
from .view_serializers import HomeAssistantView

_LOGGER = logging.getLogger(__name__)


class PDDDevicePresetsView(HomeAssistantView):
    """List, create/update, import, and delete custom hardware model presets."""

    url = "/api/presence_detection_designer/device_presets"
    name = "api:presence_detection_designer:device_presets"
    requires_auth = True

    async def get(self, request: Any) -> Any:
        """Handle GET /api/presence_detection_designer/device_presets."""
        hass = request.app["hass"]
        store = await async_get_store(hass)
        presets = store.get_device_presets()
        custom_ids = sorted(store.get_custom_device_presets().keys())
        return self.json(
            {
                "presets": presets,
                "custom_ids": custom_ids,
                "builtin_ids": sorted(DEVICE_MODEL_PRESETS.keys()),
            }
        )

    async def post(self, request: Any) -> Any:
        """Handle POST /api/presence_detection_designer/device_presets (save or import)."""
        hass = request.app["hass"]
        store = await async_get_store(hass)
        try:
            body = await request.json()
        except Exception as err:  # noqa: BLE001
            return self.json({"error": f"Invalid JSON: {err}"}, status_code=400)

        if not isinstance(body, dict):
            return self.json({"error": "Request body must be a JSON object"}, status_code=400)

        action = str(body.get("action") or "save").strip().lower()
        if action == "import":
            raw_presets = body.get("presets")
            if not isinstance(raw_presets, (list, dict)):
                return self.json(
                    {"error": "'presets' must be a list or mapping of preset objects"},
                    status_code=400,
                )
            replace = bool(body.get("replace", False))
            try:
                imported = await store.async_import_device_presets(raw_presets, replace=replace)
            except ValueError as err:
                return self.json({"error": str(err)}, status_code=400)
            return self.json(
                {
                    "status": "ok",
                    "imported": len(imported),
                    "presets": store.get_device_presets(),
                    "custom_ids": sorted(store.get_custom_device_presets().keys()),
                }
            )

        raw_preset = body.get("preset") if isinstance(body.get("preset"), dict) else body
        try:
            saved = await store.async_save_device_preset(raw_preset)
        except ValueError as err:
            return self.json({"error": str(err)}, status_code=400)

        return self.json(
            {
                "status": "ok",
                "preset": saved,
                "presets": store.get_device_presets(),
                "custom_ids": sorted(store.get_custom_device_presets().keys()),
            }
        )

    async def delete(self, request: Any) -> Any:
        """Handle DELETE /api/presence_detection_designer/device_presets."""
        hass = request.app["hass"]
        store = await async_get_store(hass)

        preset_id = ""
        if hasattr(request, "query") and request.query:
            preset_id = str(request.query.get("id") or "").strip()
        if not preset_id:
            try:
                body = await request.json()
                if isinstance(body, dict):
                    preset_id = str(body.get("id") or body.get("preset_id") or "").strip()
            except Exception:  # noqa: BLE001
                pass

        if not preset_id:
            return self.json({"error": "Missing required preset 'id'"}, status_code=400)

        deleted = await store.async_delete_device_preset(preset_id)
        if not deleted:
            return self.json(
                {"error": f"Custom preset '{preset_id}' not found"},
                status_code=404,
            )

        return self.json(
            {
                "status": "ok",
                "deleted": preset_id,
                "presets": store.get_device_presets(),
                "custom_ids": sorted(store.get_custom_device_presets().keys()),
            }
        )
