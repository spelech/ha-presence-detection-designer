"""Tests for shared PDD service layer, Streamable HTTP MCP endpoint, REST parity, and telemetry (`MCP-01`..`MCP-04`)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.presence_detection_designer.api.mcp_schemas import MCP_TOOLS
from custom_components.presence_detection_designer.api.mcp_telemetry import (
    MCPTelemetryTracker,
    get_mcp_telemetry,
)
from custom_components.presence_detection_designer.api.mcp_view import (
    PDDDiagnosticsView,
    PDDMCPView,
    async_dispatch_mcp_tool,
)
from custom_components.presence_detection_designer.const import DATA_STORE, DOMAIN
from custom_components.presence_detection_designer.engine.coordinator import RoomPresenceCoordinator
from custom_components.presence_detection_designer.engine.state_machine import (
    RoomPresenceStateMachine,
)
from custom_components.presence_detection_designer.spatial.ble_kalman_tracker import HouseEKFManager
from custom_components.presence_detection_designer.spatial.resident_presence import (
    ResidentPresenceResolver,
)
from custom_components.presence_detection_designer.spatial.spatial_topology import (
    get_default_floorplan,
)

_MANIFEST_VERSION = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "custom_components"
        / "presence_detection_designer"
        / "manifest.json"
    ).read_text(encoding="utf-8")
)["version"]


@dataclass
class _FakeState:
    entity_id: str
    state: str
    attributes: dict[str, Any] = field(default_factory=dict)


class _FakeStates:
    def __init__(self, states: list[_FakeState]) -> None:
        self._states = {s.entity_id: s for s in states}

    def get(self, eid: str) -> _FakeState | None:
        return self._states.get(eid)

    def async_all(self, domain: str | None = None) -> list[_FakeState]:
        if not domain:
            return list(self._states.values())
        return [s for k, s in self._states.items() if k.startswith(f"{domain}.")]


class _FakeStore:
    def __init__(self) -> None:
        self._data: dict[str, Any] = {
            "global_settings": {
                "guest_mode_enabled": False,
                "auto_guest_mode_enabled": True,
                "ble_trackers": ["device_tracker.private_ble_device_cde674"],
                "house_occupancy_mode": "occupied",
            },
            "rooms": {"entry_mb": {"room_name": "Master Bedroom", "mode": "open"}},
            "floorplan": get_default_floorplan(),
        }
        self.ekf_manager = HouseEKFManager()
        self.resident_resolver = ResidentPresenceResolver()
        self.ble_hub = None
        self.saved = 0

    @property
    def global_settings(self) -> dict[str, Any]:
        return self._data["global_settings"]

    @property
    def rooms(self) -> dict[str, Any]:
        return self._data["rooms"]

    def get_floorplan(self) -> dict[str, Any]:
        return self._data["floorplan"]

    def get_timeline_events(self, entry_id: str) -> list[dict[str, Any]]:
        return [{"ts": 9999999999.0, "room": "Master Bedroom", "state": "vacant"}]

    async def async_save(self) -> None:
        self.saved += 1

    async def async_save_floorplan(self, fp: dict[str, Any]) -> None:
        self._data["floorplan"] = fp
        self.saved += 1

    async def async_update_global_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        self._data["global_settings"].update(updates)
        if "guest_mode_enabled" in updates:
            self._data["global_settings"]["house_occupancy_mode"] = (
                "guest" if updates["guest_mode_enabled"] else "occupied"
            )
        self.saved += 1
        return dict(self._data["global_settings"])


def _build_env():
    store = _FakeStore()
    coord = MagicMock(spec=RoomPresenceCoordinator)
    coord.room_name = "Master Bedroom"
    coord.config = {
        "room_name": "Master Bedroom",
        "trigger_entities": ["binary_sensor.master_bed_person_occupancy"],
        "sustaining_conditions": [],
    }
    coord.state_machine = RoomPresenceStateMachine("Master Bedroom")
    coord.last_hmm_snapshot = None
    coord.async_refresh_all_states = MagicMock()
    coord.async_update_listeners = MagicMock()
    coord.async_manual_verify = AsyncMock()
    coord.actuation_tracker = MagicMock()

    hass = MagicMock()
    hass.states = _FakeStates(
        [
            _FakeState(
                "person.steve",
                "McMaster-Carr",
                {
                    "friendly_name": "Steve",
                    "device_trackers": [
                        "device_tracker.steve_s_phone",
                        "device_tracker.private_ble_device_cde674",
                    ],
                },
            ),
            _FakeState("device_tracker.steve_s_phone", "McMaster-Carr", {"source_type": "gps"}),
            _FakeState(
                "device_tracker.private_ble_device_cde674",
                "not_home",
                {"source_type": "bluetooth_le"},
            ),
        ]
    )
    hass.data = {
        DOMAIN: {
            DATA_STORE: store,
            "entry_mb": coord,
        }
    }
    return hass, store, coord


class _FakeRequest:
    def __init__(self, hass: Any, body: Any = None, query: dict[str, str] | None = None) -> None:
        self.app = {"hass": hass}
        self._body = body
        self.query = query or {}

    async def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _decode_response(resp: Any) -> dict[str, Any]:
    return json.loads(resp.text)


@pytest.mark.requirement("MCP-02", category="MCP", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_mcp_02_protocol_initialize_ping_and_list():
    """@requirement MCP-02: JSON-RPC 2.0 initialize, notifications/initialized, ping, tools/list, and auth flag."""
    hass, _store, _coord = _build_env()
    view = PDDMCPView()
    assert view.requires_auth is True
    assert PDDDiagnosticsView.requires_auth is True

    init_resp = await view.post(
        _FakeRequest(hass, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    )
    init_data = _decode_response(init_resp)
    assert init_data["result"]["serverInfo"]["name"] == "presence-detection-designer"
    assert init_data["result"]["serverInfo"]["version"] == _MANIFEST_VERSION
    assert "tools" in init_data["result"]["capabilities"]

    notif_resp = await view.post(
        _FakeRequest(hass, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
    )
    assert notif_resp.status == 202

    ping_resp = await view.post(
        _FakeRequest(hass, {"jsonrpc": "2.0", "id": 99, "method": "ping", "params": {}})
    )
    assert _decode_response(ping_resp)["result"] == {}

    list_resp = await view.post(
        _FakeRequest(hass, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    )
    list_data = _decode_response(list_resp)
    assert len(list_data["result"]["tools"]) == len(MCP_TOOLS)


@pytest.mark.requirement("MCP-02", category="MCP", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_mcp_02_tools_call_and_jsonrpc_error_boundaries():
    """@requirement MCP-02: tools/call success, unknown tool, missing name, tool error, and malformed JSON."""
    hass, _store, _coord = _build_env()
    view = PDDMCPView()

    call_resp = await view.post(
        _FakeRequest(
            hass,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "pdd_get_live_diagnostics",
                    "arguments": {"room_name": "Master Bedroom"},
                },
            },
        )
    )
    call_data = _decode_response(call_resp)
    assert call_data["result"]["isError"] is False
    sc = call_data["result"]["structuredContent"]
    assert sc["house_context"]["all_residents_away"] is True
    assert "Master Bedroom" in sc["rooms"]

    unknown_resp = await view.post(
        _FakeRequest(
            hass,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "nonexistent_tool", "arguments": {}},
            },
        )
    )
    assert _decode_response(unknown_resp)["error"]["code"] == -32601

    missing_name_resp = await view.post(
        _FakeRequest(
            hass,
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"arguments": {}}},
        )
    )
    assert _decode_response(missing_name_resp)["error"]["code"] == -32602

    tool_err_resp = await view.post(
        _FakeRequest(
            hass,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "pdd_explain_room", "arguments": {"room_name": "NoSuchRoom"}},
            },
        )
    )
    assert _decode_response(tool_err_resp)["result"]["isError"] is True

    # Malformed JSON -> -32700, status 400
    class _BadJsonReq(_FakeRequest):
        async def json(self):
            raise ValueError("bad json")

    bad_json_resp = await view.post(_BadJsonReq(hass))
    assert bad_json_resp.status == 400
    assert _decode_response(bad_json_resp)["error"]["code"] == -32700

    # Non-dict JSON body -> -32600, status 400
    non_dict_resp = await view.post(_FakeRequest(hass, ["not", "a", "dict"]))
    assert non_dict_resp.status == 400
    assert _decode_response(non_dict_resp)["error"]["code"] == -32600


@pytest.mark.requirement("MCP-01", category="MCP", req_type="PositiveFeature")
@pytest.mark.requirement("MCP-03", category="MCP", req_type="FailClosedGuardrail")
@pytest.mark.asyncio
async def test_mcp_01_and_03_rest_parity_and_readonly_safety():
    """MCP-01 & MCP-03: REST /diagnostics matches MCP diagnostics and never mutates auto-guest timers."""
    hass, store, _coord = _build_env()

    # Seed an active camera sustain timer on ResidentPresenceResolver
    store.resident_resolver.evaluate(
        hass,
        store.global_settings,
        now_ts=1000.0,
        occupied_rooms=["Family Room"],
        camera_confirmed_rooms=["Family Room"],
    )
    assert "Family Room" in store.resident_resolver._away_cam_sustained_since

    rest_resp = await PDDDiagnosticsView().get(
        _FakeRequest(hass, query={"room_name": "Master Bedroom", "include_ble": "false"})
    )
    rest_data = _decode_response(rest_resp)

    mcp_data = await async_dispatch_mcp_tool(
        hass, store, "pdd_get_live_diagnostics", {"room_name": "Master Bedroom"}
    )

    assert rest_data["house_context"] == mcp_data["house_context"]
    assert set(rest_data["rooms"].keys()) == set(mcp_data["rooms"].keys())
    # Read-only safety: auto-guest camera sustain timer was NOT cleared
    assert "Family Room" in store.resident_resolver._away_cam_sustained_since


@pytest.mark.requirement("MCP-04", category="MCP", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_mcp_04_controls_and_usage_telemetry():
    """MCP-04: Control tools work through shared service and telemetry tracks calls & errors."""
    hass, store, coord = _build_env()

    # Seed an EKF track so reset_ekf has something to clear
    tr = store.ekf_manager.get_tracker("device_tracker.private_ble_device_cde674")
    tr._init_from_xy(300.0, 200.0, "upstairs", sigma_ft=2.0, now_ts=1000.0)

    res_guest = await async_dispatch_mcp_tool(hass, store, "pdd_set_guest_mode", {"enabled": True})
    assert res_guest["guest_mode_enabled"] is True
    assert store.global_settings["guest_mode_enabled"] is True

    res_action = await async_dispatch_mcp_tool(
        hass, store, "pdd_room_action", {"room_name": "Master Bedroom", "action": "enable_override"}
    )
    assert res_action["override"] is True
    assert coord.state_machine.override is True

    res_ekf = await async_dispatch_mcp_tool(
        hass, store, "pdd_reset_house_state", {"action": "reset_ekf"}
    )
    assert tr.initialized is False
    assert "device_tracker.private_ble_device_cde674" in res_ekf["reset_trackers"]

    # Trigger an error call and confirm telemetry records it
    with pytest.raises(ValueError):
        await async_dispatch_mcp_tool(hass, store, "pdd_explain_room", {"room_name": "NoSuchRoom"})

    telemetry_snap = await async_dispatch_mcp_tool(hass, store, "pdd_get_mcp_telemetry", {})
    assert telemetry_snap["total_calls"] == 4
    assert telemetry_snap["total_errors"] == 1
    assert telemetry_snap["unique_tools_used"] == 4
    assert isinstance(get_mcp_telemetry(hass, store), MCPTelemetryTracker)
    assert "mcp_telemetry" in store._data

    # Reset telemetry
    reset_snap = await async_dispatch_mcp_tool(
        hass, store, "pdd_get_mcp_telemetry", {"reset": True}
    )
    assert reset_snap["total_calls"] == 0
    assert reset_snap["tools"] == []


@pytest.mark.requirement("MCP-04", category="MCP", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_mcp_04_configure_room_persists_and_applies():
    """MCP-04: pdd_configure_room persists merged config and hot-applies it in place."""
    hass, store, coord = _build_env()
    store.async_save_room = AsyncMock()
    store.get_revisions = MagicMock(return_value=[])
    coord.async_apply_config_in_place = AsyncMock()

    with (
        patch(
            "custom_components.presence_detection_designer.api.view_serializers.async_get_store",
            AsyncMock(return_value=store),
        ),
        patch(
            "custom_components.presence_detection_designer.api.view_serializers.serialize_room_coordinator",
            return_value={"entry_id": "entry_mb"},
        ),
    ):
        res = await async_dispatch_mcp_tool(
            hass,
            store,
            "pdd_configure_room",
            {"room_name": "Master Bedroom", "config": {"inactivity_timeout": 420}},
        )

    assert res["status"] == "ok"
    assert res["room_name"] == "Master Bedroom"
    assert res["updated_keys"] == ["inactivity_timeout"]
    store.async_save_room.assert_awaited_once()
    save_kwargs = store.async_save_room.await_args.kwargs
    assert save_kwargs["entry_id"] == "entry_mb"
    assert save_kwargs["config"]["inactivity_timeout"] == 420
    assert save_kwargs["note"] == "Updated via MCP pdd_configure_room"
    coord.async_apply_config_in_place.assert_awaited_once()
    applied_cfg = coord.async_apply_config_in_place.await_args.args[0]
    assert applied_cfg["inactivity_timeout"] == 420


@pytest.mark.requirement("MCP-01", category="MCP", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_mcp_01_explain_room_returns_natural_language_explanation():
    """MCP-01: pdd_explain_room returns live natural-language explanation from RoomPresenceStateMachine."""
    hass, store, coord = _build_env()

    res = await async_dispatch_mcp_tool(
        hass, store, "pdd_explain_room", {"room_name": "Master Bedroom"}
    )

    assert res["entry_id"] == "entry_mb"
    assert res["room_name"] == "Master Bedroom"
    assert isinstance(res["explanation"], str)
    assert res["explanation"].strip() != ""
    assert res["explanation"] == coord.state_machine.build_natural_language_explanation()
    assert res["is_present"] is False
    assert res["occupancy_state"] == str(coord.state_machine.state)
    assert res["trigger_entities"] == ["binary_sensor.master_bed_person_occupancy"]
    assert res["sustaining_conditions"] == []

    # Also verify via Streamable HTTP JSON-RPC endpoint
    view = PDDMCPView()
    rpc_resp = await view.post(
        _FakeRequest(
            hass,
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/call",
                "params": {
                    "name": "pdd_explain_room",
                    "arguments": {"room_name": "Master Bedroom"},
                },
            },
        )
    )
    rpc_body = _decode_response(rpc_resp)
    assert rpc_body["result"]["isError"] is False
    parsed = json.loads(rpc_body["result"]["content"][0]["text"])
    assert parsed["explanation"] == res["explanation"]
