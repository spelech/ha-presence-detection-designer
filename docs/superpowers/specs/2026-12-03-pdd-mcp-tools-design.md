# Design Spec: PDD Shared Service Layer, Native Streamable HTTP MCP Endpoint & Usage Telemetry

**Date:** 2026-12-03
**Branch:** `feat/pdd-mcp-tools`
**Requirements:** `MCP-01`, `MCP-02`, `MCP-03`, `MCP-04`

---

## 1. Architecture & File-Length Budget (`<= 350 LOC` per module)

Both the Home Assistant REST API and the native Streamable HTTP MCP endpoint delegate to the exact same underlying service modules so REST and MCP never drift:

```text
custom_components/presence_detection_designer/api/
├── pdd_service_read.py      (~220 LOC)  Read-only diagnostics, BLE/EKF, explain, replay, config
├── pdd_service_control.py   (~200 LOC)  Mutations: global_settings, guest_mode, room actions/config, proxy cal, house reset
├── mcp_telemetry.py         (~120 LOC)  Per-tool call counts, error counts, latency, recent ring buffer + .storage persistence
├── mcp_schemas.py           (~180 LOC)  MCP JSON Schema tool catalog (12 tools)
└── mcp_view.py              (~180 LOC)  Streamable HTTP MCP (/api/presence_detection_designer/mcp) + REST parity (/diagnostics)
```

---

## 2. Requirements

- **`MCP-01` (Shared Service Layer & REST Parity)**: `pdd_service_read.py` and `pdd_service_control.py` are the single source of truth shared by `/api/presence_detection_designer/mcp` and `/api/presence_detection_designer/diagnostics` (and existing REST/service flows).
- **`MCP-02` (Native Streamable HTTP MCP Endpoint)**: `/api/presence_detection_designer/mcp` (`requires_auth = True`, standard HA Bearer token) implements JSON-RPC 2.0 `initialize`, `notifications/initialized`, `ping`, `tools/list`, and `tools/call` with zero external pip dependencies.
- **`MCP-03` (Read-Only Diagnostics Safety)**: All read tools (`pdd_get_live_diagnostics`, `pdd_get_ble_and_ekf_state`, `pdd_explain_room`, `pdd_replay_timeline`, `pdd_get_config`, `pdd_get_mcp_telemetry`) are strictly side-effect-free (`update_auto_guest=False`, no state/timer mutations).
- **`MCP-04` (MCP Tool Usage Telemetry)**: Every `tools/call` records tool name, outcome (`ok`/`error`), duration in ms, timestamp, and caller source into `MCPTelemetryTracker` (persisted in `.storage` under `mcp_telemetry` and readable via `pdd_get_mcp_telemetry` and `GET /api/presence_detection_designer/diagnostics`).

---

## 3. Tool Catalog (12 Tools)

### Read-Only Diagnostics (6)
1. `pdd_get_live_diagnostics(room_name?, include_transitions?)`
2. `pdd_get_ble_and_ekf_state(tracker_id?)`
3. `pdd_explain_room(room_name, use_llm?)`
4. `pdd_replay_timeline(hours_back?, start_time?, end_time?, room_name?)`
5. `pdd_get_config(scope?, room_name?)`
6. `pdd_get_mcp_telemetry(reset?)` *(read telemetry summary; `reset=true` clears counters)*

### Controls & Configuration Mutations (6)
7. `pdd_update_global_settings(updates)`
8. `pdd_set_guest_mode(enabled)`
9. `pdd_room_action(room_name, action)`
10. `pdd_configure_room(room_name, config)`
11. `pdd_set_proxy_calibration(proxy_id, ref_power?, attenuation?, rssi_offset?, enabled?)`
12. `pdd_reset_house_state(action, mode?, tracker_id?)`

---

## 4. Verification Plan
- `tests/api/test_mcp_and_service.py`:
  - JSON-RPC 2.0 `initialize`, `ping`, `tools/list`, `tools/call`, invalid method / unknown tool / bad params.
  - Parity between `GET /api/presence_detection_designer/diagnostics` and `pdd_get_live_diagnostics`.
  - Read-only safety (`update_auto_guest=False`, auto-Guest timers untouched).
  - Control tools (`pdd_set_guest_mode`, `pdd_update_global_settings`, `pdd_room_action`, `pdd_set_proxy_calibration`, `pdd_reset_house_state`).
  - Telemetry recording, latency/error counting, ring-buffer bounding, and `pdd_get_mcp_telemetry` (including reset).
