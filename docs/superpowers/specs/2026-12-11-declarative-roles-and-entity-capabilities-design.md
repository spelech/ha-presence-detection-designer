# Design Spec: Declarative Room Role Profiles & Entity Capability Definitions

**Date:** 2026-12-11
**Requirements:** `ROLE-01`, `ROLE-02`, `ROLE-03`, `ROLE-04`, `HMM-04`, `HMM-11`

---

## 1. Problem Statement & Root Cause

On 2026-12-09, two real-world occupancy failures occurred in `v0.9.0`:
1. **Kitchen slow to trigger (`14–23s` delay) & premature prep-counter clear:** When BLE EKF had `active_proxy_count == 0` and adjacent rooms were vacant, both fast Kitchen PIRs were dropped by `pir_corroborated` because `cameraless_self_corrob` required `not topo.room_camera_subzones[r]`. Once occupied, standing at the uncovered prep counter/sink triggered `_is_camera_clear` from `camera.family_room` (an adjacent room's spillover camera), disabling `pir_latched_hold` and draining occupancy in `7–21s` while both PIRs remained `on`.
2. **Margot's Room shut off while occupied in bed (`9s` clear) and refused to re-trigger:** After getting under covers (`nursery_bed_person_occupancy -> off`), `Margot's Room` cleared in `9s` and ignored three consecutive in-bed PIR triggers (`margot_s_room_motion_occupancy -> on`). Because `"Margot's Room"` was not in the hardcoded `SLEEP_ROOMS` set (which still listed `"Kids Room"`) and `room_role` was not exposed in the Room Editor UI, it silently fell back to `"standard"` with full `clear_camera_decay` and no in-bed PIR self-corroboration.

Auditing `custom_components/presence_detection_designer/` revealed the deeper architectural issue:
- **House-specific room names and entity IDs are hardcoded across core modules:**
  - `engine/hmm_topology.py`: `TRANSIT_ROOMS`, `SLEEP_ROOMS`, `BATH_ROOMS`, `EXTERIOR_ENTRY_ROOMS`.
  - `spatial/floorplan_presets.py` & `engine/hmm_engine.py`: `OPEN_PLAN_MAIN_ROOMS` and hardcoded `("Dining Room", "Living Room", "Kitchen", "Family Room")`.
  - `spatial/ble_kalman_tracker.py`: `if host_r == "Kitchen" and pir_spill.get(eid): continue`.
  - `spatial/spatial_catalog.py`: hardcoded `ROOM_DOG_OCCUPANCY_ENTITIES`, `ROOM_SHADE_ENTITIES`, `SUNLIT_STATIC_SUBZONES`, `BLIND_POCKET_DEFINITIONS`, `CAMERA_WHOLE_FRAME_ENTITY`, `ROOM_ACTUATOR_ENTITIES`, `UNCOVERED_SUBREGION_LABELS`.
  - `const.py`: `DEFAULT_INTERIOR_DOORS`, `DEFAULT_PERIMETER_DOORS`, `DEFAULT_EXIT_CORROBORATORS`.
- **Behavioral rules are encoded as tangled conditional branches in `HouseHMMEngine.step()`** (`pir_corroborated`, `dead_end_hold`, `pir_latched_hold`, `neg_mult`, `HMM-05` drain) rather than declarative properties attached to room roles and entity definitions.

---

## 2. Requirements

- **`ROLE-01` (Zero House-Specific Hardcoding):** Runtime inference, EKF fusion, perimeter tracking, and topology analysis MUST NOT branch on hardcoded room names or personal entity IDs. All house-specific room roles, pet detectors, shade covers, and door contacts live exclusively in user configuration / floorplan data (with empty generic defaults in `const.py` / `store_defaults.py`).
- **`ROLE-02` (Declarative `RoomRoleProfile` Table):** Every room has an explicit `room_role` (`standard`, `sleep`, `bath`, `transit`, `exterior_entry`) exposed in `const.py`, `config_flow.py`, REST/MCP APIs, and the Room Editor UI. `HouseHMMEngine` reads all role-dependent parameters from a single immutable `RoomRoleProfile` table (with optional per-room overrides).
- **`ROLE-03` (Graph-Derived Open-Plan Groups):** Open-plan room membership and shared open-plan pet suppression are derived from floorplan connections with `type == "open_passage"` (connected components of open-passage rooms), replacing `OPEN_PLAN_MAIN_ROOMS` and hardcoded room tuples.
- **`ROLE-04` (Declarative Entity Capability Definitions):** Every sensor, camera, and auxiliary entity bound to a room is represented by a typed capability record (`entity_role`, `coverage_scope`, `entry_policy`, `pet_immune`, `suppresses_fast_clear`) derived from its device preset and floorplan geometry, and overridable per entity in config.

---

## 3. Architecture & Data Model

### 3.1 Room Role Profiles (`engine/room_roles.py`)

```python
class RoomRole(StrEnum):
    STANDARD = "standard"
    SLEEP = "sleep"
    BATH = "bath"
    TRANSIT = "transit"
    EXTERIOR_ENTRY = "exterior_entry"


@dataclass(frozen=True)
class RoomRoleProfile:
    role: RoomRole
    hazard_mult: float  # Baseline exit-hazard multiplier
    quiet_hazard_mult: float  # Hazard mult when occupied & no connected-room exit / other-room cam
    clear_camera_decay_mult: (
        float  # Multiplier on cam_clear_decay when quiet (covers/shower blind spots)
    )
    allow_pir_latched_hold: bool  # Whether an actively-on fast PIR slows hazard decay
    pir_latched_hold_ignores_clear_cam: (
        bool  # Keep pir_latched_hold active even when camera is clear
    )
    pir_self_entry_when_quiet: bool  # Allow clean fast PIR to re-enter without neighbor/BLE
    pir_retrigger_window_sec: (
        float  # Window after last physical activity allowing clean PIR re-trigger
    )
    dead_end_hold_sec: float  # Finite blind-spot hold for single-doorway rooms (0 = disabled)
    max_ekf_hold_sec: float  # Bounded liveness cap for EKF stationary/confirming hold
    exterior_entry_door_boost: bool  # Whether door-contact rises get immediate entry boost
```

**Canonical Profile Table:**

| Role | `hazard_mult` | `quiet_hazard_mult` | `clear_camera_decay_mult` | `allow_pir_latched_hold` | `pir_latched_hold_ignores_clear_cam` | `pir_self_entry_when_quiet` | `pir_retrigger_window_sec` | `dead_end_hold_sec` | `max_ekf_hold_sec` | `exterior_entry_door_boost` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `standard` | `1.00` | `1.00` | `1.00` | `True` | `False` | `False` | `600.0` | `0.0` | `1800.0` | `False` |
| `sleep` | `0.65` | `0.30` | `0.08` | `True` | `True` | `True` | `600.0` | `0.0` | `28800.0` | `False` |
| `bath` | `0.65` | `0.65` | `0.08` | `True` | `True` | `False` | `600.0` | `2700.0` | `1800.0` | `False` |
| `transit` | `3.53` | `3.53` | `1.00` | `False` | `False` | `False` | `0.0` | `0.0` | `0.0` | `False` |
| `exterior_entry` | `0.90` | `0.90` | `1.00` | `True` | `False` | `False` | `600.0` | `0.0` | `1800.0` | `True` |

*Notes:*
- A room can also carry orthogonal flags derived from topology or config — e.g. `is_exterior_entry` (true if `role == exterior_entry` OR any perimeter door is attached to the room), `is_open_plan` (derived from `open_passage` connections), and `is_dead_end` (`num_doorways == 1`). That way a room like a foyer can be `role="transit"` AND `is_exterior_entry=True` without colliding roles.
- Per-room optional `role_overrides: dict[str, Any]` allows power users to tweak individual profile properties without inventing new roles.

### 3.2 Entity Capability Definitions (`engine/entity_capabilities.py`)

Every entity attached to a room (from floorplan `cameras`/`sensors` or room config) resolves to a typed capability record:

```python
class EntityRole(StrEnum):
    CAMERA_SUBZONE = "camera_subzone"
    EDGE_PERSON = "edge_person"
    FAST_PIR = "fast_pir"
    SLOW_PIR = "slow_pir"
    DOOR_CONTACT = "door_contact"
    PET_DETECTOR = "pet_detector"
    SHADE_COVER = "shade_cover"
    SUSTAINING = "sustaining"


class CameraCoverageScope(StrEnum):
    NONE = "none"
    ADJACENT_SPILLOVER = "adjacent_spillover"  # Camera hosted in another room looking in
    PARTIAL = "partial"  # Dedicated camera with <60% room coverage
    FULL_ROOM = "full_room"  # Dedicated interior camera >=60% coverage


class PIREntryPolicy(StrEnum):
    SOLO_ALLOWED = "solo_allowed"  # Can enter on clean rising edge (no pet, no walkby)
    CORROBORATION_REQUIRED = (
        "corroboration_required"  # Needs neighbor, EKF, camera, door, or 2nd PIR
    )
```

**Default Capability Derivation (Zero Room-Name Checks):**
1. **`room_camera_scope[r]`** is computed strictly from floorplan geometry:
   - No camera subzones -> `NONE`
   - Subzones exist, but no camera has `host_room == r` -> `ADJACENT_SPILLOVER` (e.g. a kitchen viewed from an adjacent living/family room camera)
   - Dedicated camera (`host_room == r`) with `max_coverage_pct < 60%` -> `PARTIAL`
   - Dedicated camera (`host_room == r`) with `max_coverage_pct >= 60%` -> `FULL_ROOM`
2. **Per-PIR `entry_policy`:**
   - Default to `SOLO_ALLOWED` when `room_camera_scope[r] in (NONE, ADJACENT_SPILLOVER, PARTIAL)` (provided `not pet_here` and not a `dead_end_walkby`), OR when `role_profile.pir_self_entry_when_quiet` is `True`, OR when `>= 2` clean fast PIRs are active in the same room.
   - Default to `CORROBORATION_REQUIRED` for `FULL_ROOM` camera rooms on cold single-PIR entry (preserving `HMM-06` / anti-circular-unlock guarantees).
   - Overridable per sensor via `entry_policy` on the floorplan sensor or room trigger metadata.
3. **Per-PIR `can_hold_when_camera_clear`:**
   - `True` when `role_profile.pir_latched_hold_ignores_clear_cam` OR `room_camera_scope[r] != FULL_ROOM`.
   - Suppresses `HMM-05` accelerated drain (`-0.45/s`) while the clean PIR is actively `on`.
4. **Per-room auxiliary entity lists (replacing `spatial_catalog.py` dicts):**
   - `pet_entities: list[str]` (replaces `ROOM_DOG_OCCUPANCY_ENTITIES`)
   - `shade_entities: list[str]` (replaces `ROOM_SHADE_ENTITIES`)
   - `sunlit_subzones: list[str]` (replaces `SUNLIT_STATIC_SUBZONES`)
   - `ble_kalman_tracker.py`: replace `if host_r == "Kitchen" and pir_spill.get(eid):` with generic `if pir_spill.get(eid) and is_open_plan_room(host_r):`.

### 3.3 Simplified `HouseHMMEngine.step()` Consumption

With `RoomRoleProfile` and `EntityCapabilities` resolved once in `HouseTopologyModel`:
- **PIR entry gate:** reads `pir.entry_policy` + `profile.pir_retrigger_window_sec` + `multi_pir_corrob` (no `if r in OPEN_PLAN_MAIN_ROOMS` / `not topo.room_camera_subzones[r]` ad-hoc checks).
- **Primary rise gain:** rooms with `room_camera_scope != FULL_ROOM` receive primary PIR rise boost (`1.75x` when `NONE`/`PARTIAL`, `1.55x` when `ADJACENT_SPILLOVER` and `atten >= 0.65`) so clean PIR rises cross `theta_enter` on tick 1.
- **Hazard & clear-camera decay:** reads `profile.hazard_mult`, `profile.quiet_hazard_mult`, `profile.clear_camera_decay_mult`, `profile.dead_end_hold_sec`, `profile.max_ekf_hold_sec`, and `pir.can_hold_when_camera_clear` directly.
- **Open-plan pet guard:** iterates over `topo.open_plan_group[r]` (rooms linked by `open_passage` edges) rather than a hardcoded 4-room tuple.

---

## 4. Configuration, UI & Migration Path

1. **Constants & Config Schema (`const.py`, `config_flow.py`, `store.py`):**
   - Add `CONF_ROOM_ROLE = "room_role"`, `CONF_PET_ENTITIES = "pet_entities"`, `CONF_SHADE_ENTITIES = "shade_entities"`, `CONF_ROLE_OVERRIDES = "role_overrides"`.
   - Change `DEFAULT_PERIMETER_DOORS`, `DEFAULT_INTERIOR_DOORS`, and `DEFAULT_EXIT_CORROBORATORS` in `const.py` to empty `{}` / `[]` (existing user `.storage` values are untouched).
2. **Room Editor UI (`static/room/room-editor-setup.js`, `events-room.js`, `api/views.py`):**
   - Add a **Room Role** dropdown (`Standard`, `Sleep / Bedroom`, `Bathroom`, `Transit / Hallway`, `Exterior Entry`) with a live summary of the active profile behavior.
   - Add optional **Pet Detection Entities** and **Motorized Shade Entities** selectors in Room Setup / Advanced Drawer.
   - Expose resolved `room_role`, `room_camera_scope`, `is_open_plan`, and active `role_profile` summary in `pdd_get_live_diagnostics` and `binary_sensor.<room>_presence` attributes for transparent debugging.
3. **Backwards Compatibility & Test Isolation:**
   - Existing rooms without `room_role` default to `RoomRole.STANDARD` (never guessing from personal names).
   - Move all synthetic house-specific room configs, dog/shade mappings, and floorplan fixtures used by the golden suite into `tests/golden/floorplan_snapshot.py` so `custom_components/` has zero house-specific references while all existing golden/unit tests remain green.

---

## 5. Phased Implementation & Verification Plan

1. **Phase 1 — Core Role & Capability Models (`engine/room_roles.py`, `engine/hmm_topology.py`, `engine/hmm_engine.py`):**
   - Implement `RoomRole`, `RoomRoleProfile`, `CameraCoverageScope`, `PIREntryPolicy`, and graph-derived `open_plan_group`.
   - Refactor `HouseHMMEngine.step()` to consume profile/capability properties instead of hardcoded room sets.
   - Add unit tests for every role profile, `ADJACENT_SPILLOVER` cold PIR entry & hold (Kitchen pattern), `sleep` quiet hold & in-bed PIR re-trigger (Margot's Room pattern), and `open_passage` pet guard.
2. **Phase 2 — De-Hardcode Personal House Catalogs (`spatial_catalog.py`, `ble_kalman_tracker.py`, `const.py`, `floorplan_presets.py`, `spatial_topology_analysis.py`):**
   - Replace hardcoded room/entity maps with room-config/floorplan fields and generic defaults; migrate test fixtures into `tests/golden/`.
3. **Phase 3 — Config Flow, API, MCP & Room Editor UI (`config_flow.py`, `api/`, `static/room/`):**
   - Expose `room_role`, `pet_entities`, and `shade_entities` in the UI & API, plus Playwright UI tests and screenshots.
4. **Verification:**
   - `ruff check .`, `ruff format --check .`, `scripts/verify_release.py --ci`, full `pytest --cov=custom_components/presence_detection_designer --cov-fail-under=80`, and Playwright UI tests.
   - Audit grep confirming zero house-specific room/entity names remain in `custom_components/presence_detection_designer/`.
