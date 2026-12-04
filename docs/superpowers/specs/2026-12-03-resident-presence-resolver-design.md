# Design Spec: Single-Owner Resident Presence Resolver & EKF/HMM Bounded Liveness

**Date:** 2026-12-03
**Branch:** `feat/resident-presence-resolver`
**Requirements:** `PERSON-01`, `PERSON-02`, `PERSON-03`, `GUARD-01` (extended)

---

## 1. Problem Statement & Root Cause

On 2026-12-03, `binary_sensor.master_bedroom_presence` remained latched `on` at `99.0%` (`hmm_log_odds=4.6`) for over 3 hours while `person.steve` was at `McMaster-Carr`, both `private_ble_device` trackers were `not_home`, and every physical sensor in Master Bedroom was `off`.

Tracing the failure back to system requirements exposed two structural issues:
1. **Violation of `GUARD-01` (Bounded Liveness) and bypass of `STATE-05`:**
   - `apply_hmm_belief_to_machine()` drives `RoomPresenceStateMachine` directly between `vacant` and `occupied_confirmed` without `occupied_holding -> occupied_cooling -> vacant` timers.
   - `BLEKalmanTracker.update_ble_ranges()` returned before `predict()` when `active_proxy_count == 0`, freezing covariance (`sigma = 1.9 ft`) indefinitely.
   - `NativeBLEScannerHub.collect_proxy_ranges()` did not filter stale advertisements (`age_sec > max_ble_age_sec`) before returning `ranges`, bypassing `ble_kalman_tracker.py`'s `not ranges` reset check.
   - `extract_ekf_room_probs()` ignored `active_proxy_count == 0`, and `ekf_stationary_hold` in `HouseHMMEngine` had no finite max-hold timeout.
2. **Fragmented cross-domain ownership:**
   - Four modules (`ble_scanner_hub.py`, `ble_kalman_tracker.py`, `hmm_topology.py`/`hmm_engine.py`, and `perimeter_helpers.py`) each performed partial, inconsistent tracker/away checks without inspecting HA `person.*` entities, named zones (e.g. `McMaster-Carr`), or corroborating location trackers.

---

## 2. Requirements

- **`PERSON-01` (Single-Owner Resident & Location Resolver):** `spatial/resident_presence.py` is the sole authority resolving HA `person.*` entities, zones, GPS/Wi-Fi `device_tracker.*`, `private_ble_device` links, and optional secondary corroborators into an immutable `HousePresenceContext` snapshot each tick.
- **`PERSON-02` (Physical Plausibility BLE/EKF Invalidation):** If a resident's primary trackers place them outside `home` (`not_home` or any named non-home zone), all BLE trackers linked to that resident are marked `ble_eligible=False`, their EKF tracks are immediately reset, and unattributed cameras/PIRs cannot snap or re-initialize them. Secondary corroborators (e.g. vehicle trackers) may corroborate an `unknown`/`unavailable` phone state but can **never** solo-override a `home` resident to `away`.
- **`PERSON-03` (Auto-Guest Mode on Away-House Corroborated Activity):** When `all_residents_away=True` and manual `guest_mode_enabled=False`, sustained corroborated human activity (≥2 distinct occupied rooms within 5 min OR continuous camera-confirmed occupancy ≥30s) activates `auto_guest_active=True` (`house_mode="guest"`), allowing automations to branch on Guest Mode (e.g. babysitter scenario) while ignoring brief single-sensor blips. Clears automatically when a resident returns home or all rooms remain vacant for the clear window (180s).
- **`GUARD-01` (Extended to EKF/HMM):**
  - `NativeBLEScannerHub` drops stale BLE measurements (`age_sec > max_ble_age_sec`) at collection time.
  - `BLEKalmanTracker` tracks `last_ble_ts`, runs `predict(now_ts)` even when `active_proxy_count == 0`, and auto-resets after `max_unseen_ble_sec` (default `300s`).
  - `extract_ekf_room_probs()` ignores tracks with `active_proxy_count <= 0`.
  - `ekf_stationary_hold` in `HouseHMMEngine` is capped at `max_ekf_hold_sec` (default `1800s`) without fresh physical sensor activity.

---

## 3. Architecture & Data Model

### 3.1 `spatial/resident_presence.py`

```python
@dataclass(frozen=True)
class ResidentStatus:
    person_entity_id: str
    name: str
    status: str  # "home" | "away_zone" | "away" | "away_corroborated" | "unknown"
    zone: str | None
    ble_eligible: bool
    reason: str
    primary_trackers: tuple[str, ...] = ()
    linked_ble_trackers: tuple[str, ...] = ()
    secondary_trackers: tuple[str, ...] = ()


@dataclass(frozen=True)
class HousePresenceContext:
    ts: float
    residents: dict[str, ResidentStatus]
    ble_tracker_eligibility: dict[str, tuple[bool, str]]
    any_resident_home: bool
    all_residents_away: bool
    manual_guest_mode: bool
    auto_guest_active: bool
    effective_guest_mode: bool
    house_mode: str  # "resident_home" | "guest" | "vacant"
```

**Discovery & Linking:**
1. If `global_settings["resident_persons"]` is non-empty, use that explicit list; otherwise auto-discover all `person.*` entities whose `attributes.device_trackers` is non-empty (naturally excluding trackerless/service accounts).
2. For each resident `person.*`:
   - Partition `attributes.device_trackers` into BLE trackers (`private_ble_device`, `source_type == "bluetooth_le"`, or `*_ble_*`) and primary location trackers (GPS/router/Wi-Fi).
   - Merge any extra `ble_trackers` and `secondary_trackers` configured in `global_settings["resident_profiles"][person_eid]`.
3. Resolution precedence per resident:
   - Evaluate `person.<id>` state + primary non-BLE trackers:
     - Any primary tracker or `person.<id>` is `"home"` (and not contradicted by `person.<id>` being in a named non-home zone) → `status="home"`, `ble_eligible=True`.
     - `person.<id>` is a named non-home zone (e.g. `"McMaster-Carr"`) → `status="away_zone"`, `zone=state`, `ble_eligible=False`.
     - `person.<id>` is `"not_home"` (or all primary non-BLE trackers are `"not_home"`/non-home zone) → `status="away"`, `ble_eligible=False`.
     - `person.<id>` is `"unknown"`/`"unavailable"` and no primary non-BLE tracker has a known state:
       - If `secondary_trackers` are configured and **all** are definitively in a non-home zone / `"not_home"` → `status="away_corroborated"`, `ble_eligible=False`.
       - Otherwise → `status="unknown"`, `ble_eligible=True` (fall back to live BLE proxy freshness).
   - Note: Secondary trackers are **never** consulted when primary state is `"home"`, guaranteeing a car in for service never marks a home resident away.

**Auto-Guest Mode (`ResidentPresenceResolver.evaluate(...)`):**
- Maintains lightweight internal timestamps:
  - `_away_cam_sustained_since: dict[str, float]` — tracks continuous camera-confirmed occupancy per room while `all_residents_away`.
  - `_away_recent_rooms: dict[str, float]` — tracks distinct rooms occupied within the last 300s while `all_residents_away`.
  - `_all_rooms_clear_since: float | None` — tracks continuous full-house vacancy to exit `auto_guest_active`.
- Enters `auto_guest_active = True` when `auto_guest_mode_enabled=True`, `all_residents_away=True`, and either:
  - ≥2 distinct rooms occupied within 300s, OR
  - Any room has continuous camera-confirmed occupancy for ≥30s.
- Exits `auto_guest_active = False` immediately when `any_resident_home=True` or after 180s of all rooms vacant.

### 3.2 Consumer Integration

| Consumer | Change |
| :--- | :--- |
| `ble_scanner_hub.py` | Filter out `age_sec > max_ble_age_sec` (default `75.0s`) before appending to `ranges_by_tracker`. |
| `ble_ekf_core.py` | Add `last_ble_ts: float \| None`. In `update_ble_ranges()`, if `on_floor` is empty: call `self.predict(now_ts)` so uncertainty grows; if `last_ble_ts` is older than `max_unseen_ble_sec` (`300.0s`), call `self.reset()`. |
| `ble_kalman_tracker.py` | Accept optional `house_context: HousePresenceContext \| None`. For each tracker: if `house_context` marks it `ble_eligible=False`, call `tr_obj.reset()` and `continue`. Also keep fallback reset when `house_context is None` and `not ranges and raw_area_norm not in ("", "home")`. |
| `hmm_topology.py` | In `extract_ekf_room_probs()`, skip tracks where `int(tr.get("active_proxy_count") or 0) <= 0`. |
| `hmm_engine.py` | Cap `ekf_stationary_hold` by `(now_ts - self.last_human_phys_ts[r]) <= max_ekf_hold_sec` (default `1800.0s`). |
| `coordinator_dispatch.py` | Evaluate `store.resident_resolver.evaluate(...)` once per tick, pass `house_context` to `update_house_ekf_from_hass()` and `effective_guest_mode` to `hmm.step()`, and attach `house_context` summary to `frame_meta`. |
| `perimeter_helpers.py` / `perimeter_reconciliation.py` | Read `HousePresenceContext` when available for `active_ble_resident_count()` and sync `auto_guest_active` into `occupancy_mode` (`"guest"`), respecting `GUARD-03`. |
| `binary_sensor.py` / `sensor.py` | Expose `house_presence_mode`, `auto_guest_active`, and resident summary attributes for automation visibility. |

---

## 4. Verification Plan

1. `tests/spatial/test_resident_presence.py`:
   - Auto-discovery of `person.*` with trackers vs ignoring trackerless accounts.
   - `McMaster-Carr` named zone and `not_home` invalidate linked BLE tracker (`ble_eligible=False`).
   - Secondary car tracker away while phone is `home` does NOT invalidate resident.
   - Auto-Guest Mode ignores 15s single-camera blip, activates on sustained 30s camera or 2-room activity, clears on resident return or 180s vacancy.
2. `tests/spatial/test_ble_kalman_tracker.py`:
   - Stale BLE (>75s) filtered out at scanner hub; 0-proxy EKF grows `sigma` and resets after `max_unseen_ble_sec`; ineligible tracker resets immediately and ignores unattributed camera hits.
3. `tests/engine/test_hmm_engine.py`:
   - `extract_ekf_room_probs()` ignores `active_proxy_count == 0` tracks.
   - `ekf_stationary_hold` expires after `max_ekf_hold_sec` without physical sensor activity.
   - Full regression test reproducing the 2026-12-03 `08:00–11:36` Master Bedroom incident.
