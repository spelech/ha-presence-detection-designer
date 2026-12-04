"""Usage telemetry for PDD MCP tools (`MCP-04`).

Tracks per-tool call counts, error counts, latency statistics, and a bounded
recent-call ring buffer, persisted inside `PDDStore._data["mcp_telemetry"]`.
"""

from __future__ import annotations

import time
from typing import Any

from ..const import DOMAIN

MAX_RECENT_CALLS = 100
_DATA_KEY = "_mcp_telemetry"


class MCPTelemetryTracker:
    """In-memory + store-backed telemetry for PDD MCP tool usage."""

    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        raw = initial if isinstance(initial, dict) else {}
        self.started_ts: float = float(raw.get("started_ts") or time.time())
        self.tools: dict[str, dict[str, Any]] = {}
        for name, stats in (raw.get("tools") or {}).items():
            if isinstance(stats, dict):
                self.tools[str(name)] = {
                    "calls": int(stats.get("calls", 0)),
                    "errors": int(stats.get("errors", 0)),
                    "total_duration_ms": float(stats.get("total_duration_ms", 0.0)),
                    "last_called_ts": stats.get("last_called_ts"),
                    "last_error": stats.get("last_error"),
                }
        recent = raw.get("recent_calls") or []
        self.recent_calls: list[dict[str, Any]] = [
            dict(item) for item in recent[-MAX_RECENT_CALLS:] if isinstance(item, dict)
        ]

    def record(
        self,
        tool_name: str,
        *,
        ok: bool,
        duration_ms: float,
        source: str = "mcp",
        error: str | None = None,
        now_ts: float | None = None,
    ) -> None:
        """Record one tool invocation."""
        ts = float(now_ts) if now_ts is not None else time.time()
        dur = round(max(0.0, float(duration_ms)), 2)
        entry = self.tools.setdefault(
            str(tool_name),
            {
                "calls": 0,
                "errors": 0,
                "total_duration_ms": 0.0,
                "last_called_ts": None,
                "last_error": None,
            },
        )
        entry["calls"] += 1
        if not ok:
            entry["errors"] += 1
            entry["last_error"] = str(error or "unknown_error")[:200]
        entry["total_duration_ms"] = round(entry["total_duration_ms"] + dur, 2)
        entry["last_called_ts"] = ts

        self.recent_calls.append(
            {
                "tool": str(tool_name),
                "ok": bool(ok),
                "duration_ms": dur,
                "source": str(source),
                "ts": ts,
                **({"error": str(error)[:200]} if error else {}),
            }
        )
        if len(self.recent_calls) > MAX_RECENT_CALLS:
            self.recent_calls = self.recent_calls[-MAX_RECENT_CALLS:]

    def reset(self) -> None:
        """Clear all accumulated telemetry counters."""
        self.started_ts = time.time()
        self.tools.clear()
        self.recent_calls.clear()

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "started_ts": self.started_ts,
            "tools": self.tools,
            "recent_calls": self.recent_calls[-MAX_RECENT_CALLS:],
        }

    def snapshot(self, *, recent_limit: int = 20) -> dict[str, Any]:
        """Return a ranked telemetry summary showing most-used tools first."""
        ranked: list[dict[str, Any]] = []
        total_calls = 0
        total_errors = 0
        for name, st in self.tools.items():
            calls = int(st["calls"])
            errors = int(st["errors"])
            total_calls += calls
            total_errors += errors
            avg_ms = round(st["total_duration_ms"] / calls, 2) if calls > 0 else 0.0
            ranked.append(
                {
                    "tool": name,
                    "calls": calls,
                    "errors": errors,
                    "avg_duration_ms": avg_ms,
                    "last_called_ts": st["last_called_ts"],
                    "last_error": st["last_error"],
                }
            )
        ranked.sort(key=lambda r: (-r["calls"], r["tool"]))
        lim = max(0, min(MAX_RECENT_CALLS, int(recent_limit)))
        return {
            "started_ts": self.started_ts,
            "total_calls": total_calls,
            "total_errors": total_errors,
            "unique_tools_used": len(ranked),
            "tools": ranked,
            "recent_calls": list(reversed(self.recent_calls[-lim:])) if lim else [],
        }


def get_mcp_telemetry(hass: Any, store: Any = None) -> MCPTelemetryTracker:
    """Return or lazily initialize the singleton MCPTelemetryTracker for this HA instance."""
    domain_data = hass.data.setdefault(DOMAIN, {}) if hasattr(hass, "data") else {}
    tracker = domain_data.get(_DATA_KEY)
    if isinstance(tracker, MCPTelemetryTracker):
        return tracker
    initial = None
    if store is not None and isinstance(getattr(store, "_data", None), dict):
        initial = store._data.get("mcp_telemetry")
    tracker = MCPTelemetryTracker(initial)
    if isinstance(domain_data, dict):
        domain_data[_DATA_KEY] = tracker
    return tracker


async def async_persist_mcp_telemetry(store: Any, tracker: MCPTelemetryTracker) -> None:
    """Persist telemetry snapshot into PDDStore without bloating store.py."""
    if store is None or not isinstance(getattr(store, "_data", None), dict):
        return
    store._data["mcp_telemetry"] = tracker.to_storage_dict()
    save_fn = getattr(store, "async_save", None)
    if callable(save_fn):
        try:
            await save_fn()
        except Exception:  # noqa: BLE001
            pass
