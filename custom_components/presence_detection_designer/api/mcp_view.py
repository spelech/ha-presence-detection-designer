"""Native Streamable HTTP MCP endpoint and REST diagnostics parity view (`MCP-01`..`MCP-04`)."""

from __future__ import annotations

import inspect
import json
import time
from pathlib import Path
from typing import Any

from homeassistant.components.http import HomeAssistantView

from ..store import async_get_store
from .mcp_schemas import MCP_PROTOCOL_VERSION, MCP_TOOLS
from .mcp_telemetry import async_persist_mcp_telemetry, get_mcp_telemetry
from .pdd_service_control import (
    async_configure_room,
    async_reset_house_state,
    async_room_action,
    async_set_guest_mode,
    async_set_proxy_calibration,
    async_set_sleep_mode,
    async_update_global_settings,
)
from .pdd_service_read import (
    async_replay_timeline,
    explain_room,
    get_ble_and_ekf_state,
    get_config_snapshot,
    get_live_diagnostics,
)


def _read_manifest_version() -> str:
    """Read integration version from manifest.json so MCP serverInfo never drifts."""
    manifest_path = Path(__file__).resolve().parent.parent / "manifest.json"
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        version = str(data.get("version") or "").strip()
        if version:
            return version
    except Exception:  # noqa: BLE001
        pass
    return "0.8.0"


_SERVER_INFO_CACHE: dict[str, str] | None = None


async def _async_get_server_info(hass: Any) -> dict[str, str]:
    """Lazily read manifest version off the event loop and cache MCP serverInfo."""
    global _SERVER_INFO_CACHE
    if _SERVER_INFO_CACHE is None:
        executor = getattr(hass, "async_add_executor_job", None)
        if callable(executor):
            res = executor(_read_manifest_version)
            version = await res if inspect.isawaitable(res) else _read_manifest_version()
        else:
            version = _read_manifest_version()
        _SERVER_INFO_CACHE = {
            "name": "presence-detection-designer",
            "version": version,
        }
    return _SERVER_INFO_CACHE


async def async_dispatch_mcp_tool(
    hass: Any,
    store: Any,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    source: str = "mcp",
) -> dict[str, Any]:
    """Execute a named PDD MCP tool through the shared service layer with usage telemetry."""
    args = arguments if isinstance(arguments, dict) else {}
    telemetry = get_mcp_telemetry(hass, store)
    t0 = time.monotonic()

    try:
        if tool_name == "pdd_get_live_diagnostics":
            result = get_live_diagnostics(
                hass,
                store,
                room_name=args.get("room_name"),
                include_transitions=bool(args.get("include_transitions", True)),
            )
        elif tool_name == "pdd_get_ble_and_ekf_state":
            result = get_ble_and_ekf_state(hass, store, tracker_id=args.get("tracker_id"))
        elif tool_name == "pdd_explain_room":
            result = explain_room(hass, store, room_name=str(args.get("room_name") or ""))
        elif tool_name == "pdd_replay_timeline":
            result = await async_replay_timeline(
                hass,
                store,
                hours_back=float(args.get("hours_back", 4.0)),
                room_name=args.get("room_name"),
            )
        elif tool_name == "pdd_get_config":
            result = get_config_snapshot(
                hass,
                store,
                scope=str(args.get("scope", "all")),
                room_name=args.get("room_name"),
            )
        elif tool_name == "pdd_get_mcp_telemetry":
            if bool(args.get("reset", False)):
                telemetry.reset()
                await async_persist_mcp_telemetry(store, telemetry)
            result = telemetry.snapshot(recent_limit=int(args.get("recent_limit", 20)))
        elif tool_name == "pdd_update_global_settings":
            result = await async_update_global_settings(
                hass, store, updates=args.get("updates") or {}
            )
        elif tool_name == "pdd_set_guest_mode":
            if "enabled" not in args:
                raise ValueError("enabled (boolean) is required")
            result = await async_set_guest_mode(hass, store, enabled=bool(args["enabled"]))
        elif tool_name == "pdd_set_sleep_mode":
            if "enabled" not in args:
                raise ValueError("enabled (boolean) is required")
            result = await async_set_sleep_mode(hass, store, enabled=bool(args["enabled"]))
        elif tool_name == "pdd_room_action":
            result = await async_room_action(
                hass,
                store,
                room_name=str(args.get("room_name") or ""),
                action=str(args.get("action") or ""),
                camera_entity=args.get("camera_entity"),
            )
        elif tool_name == "pdd_configure_room":
            result = await async_configure_room(
                hass,
                store,
                room_name=str(args.get("room_name") or ""),
                config=args.get("config") or {},
            )
        elif tool_name == "pdd_set_proxy_calibration":
            result = await async_set_proxy_calibration(
                hass,
                store,
                proxy_id=str(args.get("proxy_id") or ""),
                ref_power=args.get("ref_power"),
                attenuation=args.get("attenuation"),
                rssi_offset=args.get("rssi_offset"),
                enabled=args.get("enabled"),
            )
        elif tool_name == "pdd_reset_house_state":
            result = await async_reset_house_state(
                hass,
                store,
                action=str(args.get("action") or ""),
                mode=args.get("mode"),
                tracker_id=args.get("tracker_id"),
            )
        else:
            raise KeyError(f"Unknown MCP tool: {tool_name}")

        dur_ms = (time.monotonic() - t0) * 1000.0
        if tool_name != "pdd_get_mcp_telemetry" or not bool(args.get("reset", False)):
            telemetry.record(tool_name, ok=True, duration_ms=dur_ms, source=source)
            await async_persist_mcp_telemetry(store, telemetry)
        return result
    except Exception as err:
        dur_ms = (time.monotonic() - t0) * 1000.0
        telemetry.record(tool_name, ok=False, duration_ms=dur_ms, source=source, error=str(err))
        await async_persist_mcp_telemetry(store, telemetry)
        raise


class PDDDiagnosticsView(HomeAssistantView):
    """REST parity endpoint exposing live PDD diagnostics and MCP telemetry (`MCP-01`, `MCP-03`)."""

    url = "/api/presence_detection_designer/diagnostics"
    name = "api:presence_detection_designer:diagnostics"
    requires_auth = True

    async def get(self, request: Any) -> Any:
        """Handle GET /api/presence_detection_designer/diagnostics."""
        hass = request.app["hass"]
        store = await async_get_store(hass)
        query = getattr(request, "query", {}) or {}
        room_name = query.get("room_name")
        include_transitions = str(query.get("include_transitions", "true")).lower() not in (
            "false",
            "0",
            "no",
        )
        include_ble = str(query.get("include_ble", "true")).lower() not in ("false", "0", "no")

        payload = get_live_diagnostics(
            hass, store, room_name=room_name, include_transitions=include_transitions
        )
        if include_ble:
            payload["ble_and_ekf"] = get_ble_and_ekf_state(hass, store)
        payload["mcp_telemetry"] = get_mcp_telemetry(hass, store).snapshot(recent_limit=20)
        return self.json(payload)


class PDDMCPView(HomeAssistantView):
    """Native Streamable HTTP MCP JSON-RPC 2.0 endpoint (`/api/presence_detection_designer/mcp`)."""

    url = "/api/presence_detection_designer/mcp"
    name = "api:presence_detection_designer:mcp"
    requires_auth = True

    async def post(self, request: Any) -> Any:
        """Handle MCP Streamable HTTP JSON-RPC 2.0 requests."""
        hass = request.app["hass"]
        store = await async_get_store(hass)

        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return self.json(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: invalid JSON"},
                },
                status_code=400,
            )

        if not isinstance(body, dict):
            return self.json(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                },
                status_code=400,
            )

        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        if method == "notifications/initialized":
            return self.json({"status": "accepted"}, status_code=202)
        if method == "ping":
            return self.json({"jsonrpc": "2.0", "id": req_id, "result": {}})
        if method == "initialize":
            server_info = await _async_get_server_info(hass)
            return self.json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": str(
                            params.get("protocolVersion") or MCP_PROTOCOL_VERSION
                        ),
                        "capabilities": {"tools": {}},
                        "serverInfo": server_info,
                    },
                }
            )
        if method == "tools/list":
            return self.json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": MCP_TOOLS},
                }
            )
        if method == "tools/call":
            tool_name = str(params.get("name") or "").strip()
            tool_args = params.get("arguments")
            if not tool_name:
                return self.json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32602, "message": "Missing tool name"},
                    }
                )
            try:
                result = await async_dispatch_mcp_tool(hass, store, tool_name, tool_args)
                return self.json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(result, default=str)}],
                            "structuredContent": result,
                            "isError": False,
                        },
                    }
                )
            except KeyError as err:
                return self.json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": str(err)},
                    }
                )
            except Exception as err:  # noqa: BLE001
                err_payload = {"error": str(err), "tool": tool_name}
                return self.json(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps(err_payload)}],
                            "structuredContent": err_payload,
                            "isError": True,
                        },
                    }
                )

        return self.json(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        )
