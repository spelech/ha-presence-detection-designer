"""MCP JSON Schema tool definitions for Presence Detection Designer (`MCP-02`)."""

from __future__ import annotations

from typing import Any

MCP_PROTOCOL_VERSION = "2025-03-26"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "pdd_get_live_diagnostics",
        "description": (
            "Read-only snapshot of live PDD state: ResidentPresenceResolver house context "
            "(residents, zones, ble_eligible, auto_guest_active, house_mode), per-room HMM "
            "probability/log-odds/drivers/transition history, perimeter tracker state, and "
            "read-only automation completeness audit."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "room_name": {
                    "type": "string",
                    "description": "Optional room name or entry_id filter.",
                },
                "include_transitions": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include last 10 state-machine transitions per room.",
                },
            },
        },
    },
    {
        "name": "pdd_get_ble_and_ekf_state",
        "description": (
            "Read-only live BLE scanner ranges, per-proxy RSSI/distance/age, BLE eligibility "
            "verdicts, 2D+Floor EKF track state (sigma, active_proxy_count, last_ble_age_sec), "
            "and floorplan BLE proxy calibration settings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tracker_id": {"type": "string", "description": "Optional BLE tracker ID filter."},
            },
        },
    },
    {
        "name": "pdd_explain_room",
        "description": "Explain why a room is currently occupied or vacant with active drivers and rules.",
        "inputSchema": {
            "type": "object",
            "required": ["room_name"],
            "properties": {
                "room_name": {"type": "string", "description": "Room name or entry_id."},
            },
        },
    },
    {
        "name": "pdd_replay_timeline",
        "description": "Read recorded PDD timeline transition events over the last N hours.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hours_back": {
                    "type": "number",
                    "default": 4.0,
                    "description": "Lookback window in hours (0.1..72).",
                },
                "room_name": {
                    "type": "string",
                    "description": "Optional room name or entry_id filter.",
                },
            },
        },
    },
    {
        "name": "pdd_get_config",
        "description": "Read PDD global_settings (residents, guest mode, BLE trackers, HMM params), room configs, or floorplan summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": ["all", "global", "rooms", "floorplan"],
                    "default": "all",
                },
                "room_name": {
                    "type": "string",
                    "description": "Optional room filter when scope includes rooms.",
                },
            },
        },
    },
    {
        "name": "pdd_get_mcp_telemetry",
        "description": "Read MCP tool usage telemetry (ranked call counts, error counts, avg latency, recent calls). Set reset=true to clear counters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "recent_limit": {"type": "integer", "default": 20},
                "reset": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "pdd_update_global_settings",
        "description": "Update and persist PDD global_settings (resident_persons, resident_profiles, auto_guest_mode_enabled, guest_mode_enabled, sleep_mode_enabled, sleep_schedule_enabled, sleep_schedule_start, sleep_schedule_end, ble_trackers, etc.).",
        "inputSchema": {
            "type": "object",
            "required": ["updates"],
            "properties": {
                "updates": {
                    "type": "object",
                    "description": "Partial global_settings dictionary to apply.",
                },
            },
        },
    },
    {
        "name": "pdd_set_guest_mode",
        "description": "Enable or disable manual Guest Mode across PDDStore and HousePerimeterTracker.",
        "inputSchema": {
            "type": "object",
            "required": ["enabled"],
            "properties": {
                "enabled": {"type": "boolean"},
            },
        },
    },
    {
        "name": "pdd_set_sleep_mode",
        "description": "Enable or disable manual Sleep Mode in PDDStore (activates sleep-role behavior on bedrooms).",
        "inputSchema": {
            "type": "object",
            "required": ["enabled"],
            "properties": {
                "enabled": {"type": "boolean"},
            },
        },
    },
    {
        "name": "pdd_room_action",
        "description": "Run a live control action on a room coordinator.",
        "inputSchema": {
            "type": "object",
            "required": ["room_name", "action"],
            "properties": {
                "room_name": {"type": "string"},
                "action": {
                    "type": "string",
                    "enum": [
                        "force_refresh",
                        "verify_presence",
                        "enable_override",
                        "disable_override",
                        "force_clear",
                        "clear_manual_intent",
                    ],
                },
                "camera_entity": {"type": "string"},
            },
        },
    },
    {
        "name": "pdd_configure_room",
        "description": "Merge and persist configuration keys for a room with revision history.",
        "inputSchema": {
            "type": "object",
            "required": ["room_name", "config"],
            "properties": {
                "room_name": {"type": "string"},
                "config": {"type": "object"},
            },
        },
    },
    {
        "name": "pdd_set_proxy_calibration",
        "description": "Update calibration parameters or enabled state for a floorplan BLE proxy.",
        "inputSchema": {
            "type": "object",
            "required": ["proxy_id"],
            "properties": {
                "proxy_id": {"type": "string"},
                "ref_power": {"type": "number"},
                "attenuation": {"type": "number"},
                "rssi_offset": {"type": "number"},
                "enabled": {"type": "boolean"},
            },
        },
    },
    {
        "name": "pdd_reset_house_state",
        "description": "Reset house vacancy, reset one/all EKF tracks, or set house occupancy mode.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["reset_vacancy", "reset_ekf", "set_house_mode"],
                },
                "mode": {"type": "string", "enum": ["vacant", "occupied", "guest", "pet_only"]},
                "tracker_id": {"type": "string"},
            },
        },
    },
]
