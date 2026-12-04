# Software Requirements Specification: Presence Detection Designer

This specification defines the functional requirements, category taxonomy, guardrails, and automated test traceability matrix for the **Presence Detection Designer (`ha-presence-detection-designer`)** state-machine rework.

> **Architectural Scope & Breaking Redesign Decisions**
> - **Wasp-in-a-Box Retired:** Door-bounded indefinite latching (`OCCUPIED_SEALED`, `Mode.BOUNDED` infinite holds) is removed entirely.
> - **No Backwards Compatibility:** Legacy `BoxState` strings, attributes, and old WIB test assumptions are abandoned in favor of a clean `transitions` state machine contract.
> - **Floorplan & Spatial Engine Preserved:** Existing 2D floorplan geometry, doorway occlusion, camera raycasting, and spatial classification remain the evidence foundation.
> - **Coupled Continuous-Time Log-Odds HMM in Production (`HMM-01`..`HMM-05`):** All rooms mapped on the floorplan are governed by `HouseHMMEngine`, synchronized into `RoomPresenceStateMachine` via `apply_hmm_belief_to_machine()`. The standalone per-room Bayesian/timer path serves unmapped rooms and unit fallback; the legacy per-room `PIRValidationStateMachine` candidate gate (`PIR-01`/`PIR-02`) is retired.
> - **Pets Excluded from Occupancy:** Pet-only detections (`pet_present=True`, `human_present=False`) must not mark a room occupied.
> - **Headcount Decoupled:** Whole-house headcount and conservation-law stomping are decoupled from room state machines and deferred to a separate specification.

---

## Requirement Category Taxonomy

Requirement identifiers use `<CATEGORY>-<NN>` format (`SPATIAL-01`, `HMM-01`, `STATE-01`, `GUARD-01`, `PERSON-01`, `ENTITY-01`, `REPLAY-01`, `NOTIFY-01`, `UI-01`, `MCP-01`).

| Category Code | Domain Scope | Proof Types |
| :--- | :--- | :--- |
| **`SPATIAL`** | Floorplan geometry, wall/doorway raycasting, camera cones, human vs. pet localization | `PositiveFeature` / `FailClosedGuardrail` |
| **`HMM`** | Production coupled continuous-time log-odds HMM: sensor tiering, vacant floor, topology-aware spillover, automation-loop guard, tentative fast self-correction | `PositiveFeature` / `FailClosedGuardrail` |
| **`STATE`** | `transitions` (`HierarchicalGraphMachine`) room lifecycle, standalone/fallback event-driven timers, Mermaid export, audit log | `PositiveFeature` / `FailClosedGuardrail` |
| **`GUARD`** | Bounded liveness (no stuck rooms, including EKF/HMM), pet exclusion, override isolation, decoupled headcount | `FailClosedGuardrail` |
| **`PERSON`** | Single-owner resident/location resolver (`person.*`, HA zones, GPS/Wi-Fi, linked BLE, secondary corroborators, auto-Guest Mode) | `PositiveFeature` / `FailClosedGuardrail` |
| **`SIGNAL`** | Person-coupled trigger gating, non-exclusive signal classification, and machine power hold contradiction | `PositiveFeature` / `FailClosedGuardrail` |
| **`BAYESIAN`** | Standalone/fallback per-room Bayesian scorer (`bayesian_engine.py`) | `PositiveFeature` / `FailClosedGuardrail` |
| **`MCP`** | Shared service layer, native Streamable HTTP MCP endpoint (`/api/presence_detection_designer/mcp`), REST parity, and usage telemetry | `PositiveFeature` / `FailClosedGuardrail` |
| **`ENTITY`** | Home Assistant `binary_sensor` occupancy output, automation attributes, switches/buttons/services | `PositiveFeature` / `FailClosedGuardrail` |
| **`REPLAY`** | Deterministic historical/synthetic replay harness and boundary/disturbance sweeps | `PositiveFeature` |
| **`NOTIFY`** | Slack transition cards and transition-driver attribution | `PositiveFeature` / `FailClosedGuardrail` |
| **`UI`** | Live state-flow diagram + fired-transition view, floorplan canvas, reworked automations UI | `PositiveFeature` |

---

## Requirements and Traceability Matrix

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`SPATIAL-01`** | `SPATIAL` | `PositiveFeature` | **Wall & Doorway Occluded Raycasting** | Solid walls block camera/PIR cones; doorway apertures pass sightlines into adjacent rooms. | `tests/test_spatial_topology.py` |
| **`SPATIAL-02`** | `SPATIAL` | `PositiveFeature` | **Spatial Localization & Human/Pet Classification** | Computes per-room `human_present`, `pet_present`, `occupant_type`, `inferred_subregion`, and blind-pocket coverage. | `tests/test_spatial_inference.py` |
| **`HMM-01`** | `HMM` | `FailClosedGuardrail` | **Sensor Tiering & Cooldown Reliability Parity** | `HouseTopologyModel` classifies PIRs via `sensor_reliability.py`; slow/battery camera PIRs (`BATTERY_CAMERA_PIR_ENTITIES`, `cooldown_sec > 60`) are supporting-only, never solo-trigger vacant rooms, and never inflate `room_spillover_exposure` or `recommended_lighting_threshold` when a dedicated fast PIR exists. | `tests/engine/test_hmm_requirements.py`, `tests/test_pir_validation.py` |
| **`HMM-02`** | `HMM` | `PositiveFeature` | **Bounded Vacant Floor & Fast Primary PIR Entry** | Continuous EKF negative drift on a vacant room floors at `_L_PRIOR` (never burying vacant rooms at `_L_MIN = -4.8`), and a fresh primary PIR rise evaluates from at least `_L_PRIOR` so open-plan camera rooms (`Kitchen`, `Family Room`, etc.) trigger promptly on their dedicated PIR without waiting for Frigate/BLE. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-03`** | `HMM` | `FailClosedGuardrail` | **Topology-Aware Spillover (Open-Plan Flow vs. Dead-End Doorway Bleed)** | Open-plan rooms do not chain `TRANSIT_ROOM` neighbor activity into spillover attenuation or inflate lighting thresholds above `theta_enter`; dead-end non-camera rooms with doorway bleed (e.g., `Guest Room` -> `Upstairs Hallway & Stairs`) suppress neighbor/scarcity entry boosts during a recent hallway walk-by and require a second pulse, sustained motion after hallway clear, or EKF entry. | `tests/engine/test_hmm_requirements.py`, `tests/engine/test_limited_sensor_and_dead_end.py` |
| **`HMM-04`** | `HMM` | `FailClosedGuardrail` | **Automation-Actuated Sustaining Loop Guard** | `HouseHMMEngine` ignores actuator `sustaining_conditions` (`light.*`, `switch.*`, `fan.*`) that `RoomActuationTracker` marks as automation-latched (`is_entity_auto_latched`), preventing false entries from self-sustaining via automation-triggered lights. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-05`** | `HMM` | `PositiveFeature` | **Tentative Entry & Fast Self-Correction Contract** | `HouseHMMEngine` tracks `entry_confirmed` per occupied session (True on Tier-1 camera, Tier-2 edge vision, EKF >= 50%, door transit, or sustained/2nd PIR pulse). Unconfirmed single-PIR entries with a clear interior camera or fresh adjacent-room primary activity clear rapidly and expose `entry_confirmed`, `fast_correction_clear`, and `recommended_off_delay_sec` for ~25s lighting self-correction. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-06`** | `HMM` | `PositiveFeature` | **Tier-2 Edge Vision (Tapo/ONVIF) Corroboration & VLM Escalation** | Whole-frame on-camera person/motion triggers (`edge_vision_entities` / `*_person_detection` / `*_cell_motion_detection`) act as Tier-2 vision: they corroborate PIRs and confirm tentative entries, cannot solo-trigger a vacant room if the camera has `spills_into` neighbors, and accelerate Tier-3 VLM escalation (`vlm_escalation_reason="tier2_disagrees_with_frigate"`) when active while Tier-1 Frigate is clear in `[20%, 80%)`. | `tests/engine/test_hmm_requirements.py` |
| **`STATE-01`** | `STATE` | `PositiveFeature` | **Hierarchical `transitions` Room Lifecycle** | Each room uses a fixed `HierarchicalGraphMachine` (`vacant`, `occupied.{confirmed,holding,cooling,verifying}`, `override`); coupled-HMM rooms sync via `apply_hmm_belief_to_machine()` while standalone rooms run full sub-state transitions. | `tests/engine/test_transitions_state_machine.py::test_nominal_occupancy_lifecycle` |
| **`STATE-02`** | `STATE` | `PositiveFeature` | **Event-Driven Entry/Exit Timers (Standalone/Fallback)** | Timed states (`holding`, `cooling`, `verifying`) schedule a single timeout on enter and cancel it on any exit; virtual clock stepping works identically for replay. | `tests/engine/test_transitions_state_machine.py::test_timer_lifecycle_and_retrigger_cancellation` |
| **`STATE-03`** | `STATE` | `PositiveFeature` | **Transition Audit Log & Guard Attribution** | Every attempted trigger appends a structured `TransitionRecord` (`timestamp`, `trigger`, `source`, `dest`, `accepted`, `reason`, `guards`) to a bounded ring buffer. | `tests/engine/test_transitions_state_machine.py::test_audit_log_records_accepted_and_blocked_transitions` |
| **`STATE-04`** | `STATE` | `PositiveFeature` | **Live Mermaid Diagram Generation** | `get_mermaid_diagram()` returns a valid `stateDiagram-v2` string directly from `HierarchicalGraphMachine.get_graph().draw(None)`. | `tests/engine/test_transitions_state_machine.py::test_mermaid_diagram_generation` |
| **`STATE-05`** | `STATE` | `PositiveFeature` | **Normalized Evidence Snapshot Adapter** | State machine evaluates transitions exclusively from a typed `RoomEvidenceSnapshot` (built from either HMM belief or standalone evidence), decoupling scoring from transition logic. | `tests/engine/test_transitions_state_machine.py::test_evidence_snapshot_drives_transitions` |
| **`STATE-06`** | `STATE` | `PositiveFeature` | **Adjacent Room Handoff During Cooling (Standalone/Fallback)** | When an adjacent connected room enters `occupied` and a standalone room is `occupied_cooling` (or has no active evidence), it clears cleanly to `vacant` with handoff attribution. | `tests/engine/test_transitions_state_machine.py::test_adjacent_handoff_clears_cooling_room` |
| **`STATE-07`** | `STATE` | `PositiveFeature` | **Clock-Anchored Timer & Scheduler Parity** | Explicit `now_ts` calls anchor to `time.time()` so subsequent `timer_scheduler` callbacks (`_on_fire`) and 1s ticks observe elapsed clock time instead of stale `_virtual_now`. | `tests/engine/test_transitions_state_machine.py::test_clock_anchored_scheduler_prevents_stale_virtual_now` |
| **`GUARD-01`** | `GUARD` | `FailClosedGuardrail` | **Bounded Liveness (No Stuck Occupied Rooms)** | Every `occupied` sub-state (including EKF/HMM paths) has a finite timeout path toward `vacant`: state-machine timers (`max_hold_timeout`, `inactivity_timeout`, `verify_timeout`), EKF `max_unseen_ble_sec` TTL when `active_proxy_count == 0`, and bounded `ekf_stationary_hold`. | `tests/engine/test_transitions_guardrails.py`, `tests/spatial/test_ble_kalman_tracker.py`, `tests/engine/test_hmm_production_engine.py` |
| **`PERSON-01`** | `PERSON` | `PositiveFeature` | **Single-Owner Resident & Location Resolver** | `spatial/resident_presence.py` is the sole authority resolving `person.*`, HA zones, GPS/Wi-Fi trackers, linked BLE trackers, and optional secondary corroborators into an immutable `HousePresenceContext` consumed by EKF, HMM, and perimeter. | `tests/spatial/test_resident_presence.py` |
| **`PERSON-02`** | `PERSON` | `FailClosedGuardrail` | **Physical Plausibility BLE/EKF Invalidation** | When a resident's primary trackers place them outside `home` (`not_home` or any named non-home zone), linked BLE trackers are marked `ble_eligible=False`, their EKF tracks reset immediately, and unattributed cameras/PIRs cannot snap them; secondary corroborators (e.g. vehicles) never solo-override a `home` resident away. | `tests/spatial/test_resident_presence.py`, `tests/spatial/test_ble_kalman_tracker.py` |
| **`PERSON-03`** | `PERSON` | `PositiveFeature` | **Auto-Guest Mode on Away-House Corroborated Activity** | When all known residents are definitively away and manual Guest Mode is off, sustained corroborated interior human activity activates `auto_guest_active=True` (`house_mode="guest"`) while ignoring brief single-sensor blips, clearing on resident return or house vacancy. | `tests/spatial/test_resident_presence.py` |
| **`GUARD-02`** | `GUARD` | `FailClosedGuardrail` | **Pet-Only Detections Never Mark Occupied** | When evidence indicates only a pet (`pet_present=True`, `human_present=False`), `RoomEvidenceSnapshot` and `HouseHMMEngine` do not activate human occupancy and `is_present` stays `False`. | `tests/engine/test_transitions_guardrails.py::test_pet_only_never_marks_occupied`, `tests/engine/test_hmm_production_engine.py` |
| **`GUARD-03`** | `GUARD` | `FailClosedGuardrail` | **Headcount Decoupled from Room Occupancy** | Whole-house headcount changes (including `count == 0`) never `force_clear` or block room occupancy state machines. | `tests/engine/test_transitions_guardrails.py::test_zero_headcount_does_not_clear_occupied_room` |
| **`GUARD-04`** | `GUARD` | `FailClosedGuardrail` | **Manual Override Isolation & Recovery** | Enabling override forces `override` (`is_present=True`) and ignores sensor events; clearing override re-evaluates the live `RoomEvidenceSnapshot` immediately. | `tests/engine/test_transitions_guardrails.py::test_override_isolation_and_live_recovery`, `tests/engine/test_hmm_production_engine.py` |
| **`GUARD-05`** | `GUARD` | `FailClosedGuardrail` | **LLM Verification Timeout Fail-Safe** | If Vision/LLM verification hangs, errors, or returns malformed data while in `occupied_verifying`, `verify_timeout` fails closed toward `vacant` instead of wedging. | `tests/engine/test_transitions_guardrails.py::test_llm_verify_timeout_fails_to_vacant` |
| **`GUARD-06`** | `GUARD` | `FailClosedGuardrail` | **Sustaining Actuator Boundary** | Actuators outside `trigger_entities` (e.g., `sustaining_conditions` like TVs/switches) never enter `_active_triggers`, discard cleanly on `off`, and never inject manual-entry Bayesian pulses. | `tests/engine/test_transitions_guardrails.py::test_sustaining_actuator_never_latches_triggers_or_injects_manual_entry` |
| **`GUARD-07`** | `GUARD` | `FailClosedGuardrail` | **Hold-Only Spatial Normalization** | `negative_space` / `blind_pocket` spatial holds with no direct `positive_drivers` normalize to `spatial_blind_pocket_hold=True` and `human_present=False`, entering `occupied_holding` with bounded `max_hold_timeout`. | `tests/engine/test_transitions_guardrails.py::test_hold_only_spatial_estimate_maps_to_occupied_holding` |
| **`SIGNAL-01`** | `SIGNAL` | `FailClosedGuardrail` | **Person-Coupled Trigger Gate** | Non-human-exclusive signals (UPS power, left-on lights/switches/fans, media players, humidity derivative `dhumidity`, static contacts) cannot trigger `vacant -> occupied` solo or combined; entry requires Vision, PIR, or BLE proximity. | `tests/engine/test_signal_exclusivity.py` |
| **`SIGNAL-02`** | `SIGNAL` | `PositiveFeature` | **Non-Exclusive Signal Classification & Demotion** | `sensor_reliability.py` classifies machine/device/environmental signals (`is_human_exclusive=False`, `reliability_weight=0.35`), removes UPS spatial location pinning, demotes stored/compiled Bayesian weights idempotently, and exposes `human_exclusive` in `/state_graph`. | `tests/engine/test_signal_exclusivity.py` |
| **`SIGNAL-03`** | `SIGNAL` | `FailClosedGuardrail` | **Contradictory Resident BLE Guard on Machine Power Holds** | When a machine power condition (e.g., `sensor.office_ups_used_watts_filtered > 140`) holds `occupied_holding` while primary triggers are clear and a primary resident BLE tracker places Resident A in a different room or `Away`, the UPS hold is suppressed so remote-control CPU load drops cleanly to `occupied_cooling -> vacant`. | `tests/engine/test_signal_exclusivity.py` & `tests/engine/test_e2e_harness.py` |
| **`BAYES-01`..`04`** | `BAYESIAN` | `FailClosedGuardrail` | **Standalone/Fallback Bayesian Scorer Contract** | For rooms outside the coupled HMM floorplan, `bayesian_occupied` never starts occupancy from `vacant`, evaluates explicit observations without clutter injection, tempers weights in a single pass, and keeps camera/PIR `off` neutral. | `tests/engine/test_bayesian_requirements.py` |
| **`ENTITY-01`** | `ENTITY` | `PositiveFeature` | **Presence Binary Sensor & Attributes Contract** | `binary_sensor.<room>_presence` reports `is_on` (`occupied.*` or `override`) and exposes `occupancy_state`, `state_reason`, `verified_by`, `transition_history`, HMM confidence/spillover/fast-correction attributes (`entry_confirmed`, `fast_correction_clear`, `recommended_off_delay_sec`), and spatial/causal attributes. | `tests/test_presence_designer_entities.py`, `tests/engine/test_hmm_requirements.py` |
| **`REPLAY-01`** | `REPLAY` | `PositiveFeature` | **Deterministic Replay & Scenario Simulation** | Replaying historical or synthetic sensor timelines through the engine produces deterministic state durations and transition counts. | `tests/test_replay_and_statistics.py` |
| **`REPLAY-02`** | `REPLAY` | `PositiveFeature` | **E2E Multi-Room Scenario & HA Playback Harness** | Declarative scenarios, disturbance injections (`unavailable`/`unknown`), and HA Recorder / `.storage` timelines execute real multi-room coordinators with a 6-part diagnostic envelope. | `tests/engine/test_e2e_harness.py` |
| **`NOTIFY-01`** | `NOTIFY` | `PositiveFeature` | **Slack Transition Driver Attribution** | Room transitions dispatch Slack notifications referencing the `transitions` trigger, source/dest state, and primary evidence driver. | `tests/test_presence_designer_coordinator_notifications.py` |
| **`UI-01`** | `UI` | `PositiveFeature` | **Live State Diagram & Fired-Transition View** | PDD panel renders the `transitions` Mermaid state diagram per room, highlights the active state and last transition, and shows the guard audit feed. | `tests/test_views.py` + UI audit |
| **`UI-02`** | `UI` | `PositiveFeature` | **Reworked Automations UI** | Automations UI consumes `binary_sensor.<room>_presence` and state attributes cleanly without legacy `box_state` coupling. | UI / Playwright layout audit |
| **`MCP-01`** | `MCP` | `PositiveFeature` | **Shared Service Layer & REST Parity** | `pdd_service_read.py` and `pdd_service_control.py` back both `/api/presence_detection_designer/mcp` and `/api/presence_detection_designer/diagnostics` with identical payloads. | `tests/api/test_mcp_and_service.py` |
| **`MCP-02`** | `MCP` | `PositiveFeature` | **Native Streamable HTTP MCP Endpoint** | `/api/presence_detection_designer/mcp` (`requires_auth=True`) implements MCP JSON-RPC 2.0 (`initialize`, `ping`, `tools/list`, `tools/call`) with zero external pip dependencies. | `tests/api/test_mcp_and_service.py` |
| **`MCP-03`** | `MCP` | `FailClosedGuardrail` | **Read-Only Diagnostics Safety** | Read-only diagnostic MCP/REST endpoints never mutate `ResidentPresenceResolver` auto-Guest Mode timers (`update_auto_guest=False`) or room state machines. | `tests/api/test_mcp_and_service.py` |
| **`MCP-04`** | `MCP` | `PositiveFeature` | **MCP Tool Usage Telemetry** | Every MCP `tools/call` records call count, error count, duration, and bounded recent-call history persisted in `.storage` and readable via `pdd_get_mcp_telemetry` and `/diagnostics`. | `tests/api/test_mcp_and_service.py` |

---

## Requirement Definitions

### `SPATIAL-01`: Wall & Doorway Occluded Raycasting
- **Category**: `SPATIAL` (`PositiveFeature`)
- **Description**: Compute 2D camera and PIR visibility polygons clipped by solid floorplan wall segments while allowing sightlines through calibrated doorway apertures (`spills_into`).
- **Verification**: Real geometry calculations in `tests/test_spatial_topology.py`.

### `SPATIAL-02`: Spatial Localization & Human/Pet Classification
- **Category**: `SPATIAL` (`PositiveFeature`)
- **Description**: Evaluate live camera zones, PIR cones, BLE telemetry, and blind pockets to determine `human_present`, `pet_present`, `occupant_type`, `inferred_subregion`, and pet/sunlight entity exclusions.
- **Verification**: Real spatial evaluator tests in `tests/test_spatial_inference.py`.

### `STATE-01`: Hierarchical `transitions` Room Lifecycle
- **Category**: `STATE` (`PositiveFeature`)
- **Description**: Replace the ad-hoc `RoomStateMachine` flag bag with a fixed, non-user-modifiable `HierarchicalGraphMachine` per room containing states `vacant`, `occupied` (`confirmed`, `holding`, `cooling`, `verifying`), and `override`.
- **Verification**: Real `transitions` state machine lifecycle tests asserting state names, `is_present`, and valid/invalid transitions.

### `STATE-02`: Event-Driven Entry/Exit Timers
- **Category**: `STATE` (`PositiveFeature`)
- **Description**: Timed states (`occupied_holding`, `occupied_cooling`, `occupied_verifying`) schedule a single timeout deadline upon `on_enter` and cancel any pending callback on `on_exit`, supporting both live `asyncio` timers and deterministic virtual clock advancement (`advance_time`).
- **Verification**: Boundary (`0-1-N`) timer tests verifying cancellation on retrigger and exact expiration behavior.

### `STATE-03`: Transition Audit Log & Guard Attribution
- **Category**: `STATE` (`PositiveFeature`)
- **Description**: Record every attempted transition trigger in a bounded ring buffer (`transition_history`) capturing timestamp, trigger name, source state, destination state, `accepted` boolean, guard results, and human-readable reason.
- **Verification**: Assert exact `transition_history` payloads for both accepted transitions and guard-blocked no-ops.

### `STATE-04`: Live Mermaid Diagram Generation
- **Category**: `STATE` (`PositiveFeature`)
- **Description**: Generate a live Mermaid `stateDiagram-v2` definition directly from the `HierarchicalGraphMachine` (`graph_engine="mermaid"`) so UI diagrams never drift from Python logic.
- **Verification**: Unit test validating generated Mermaid syntax contains all declared states and transitions.

### `STATE-05`: Normalized Evidence Snapshot Adapter
- **Category**: `STATE` (`PositiveFeature`)
- **Description**: Aggregate raw triggers, camera detections, spatial results, optional Bayesian probability, and optional sustaining conditions into an immutable `RoomEvidenceSnapshot` before dispatching events to the `transitions` machine.
- **Verification**: Snapshot-driven tests proving state transitions respond strictly to normalized evidence without reading raw HA state objects inside the state machine.

### `STATE-06`: Adjacent Room Handoff During Cooling
- **Category**: `STATE` (`PositiveFeature`)
- **Description**: When an adjacent connected room transitions to `occupied` while a room has no active evidence (or is in `occupied_cooling`), clear the prior room to `vacant` and record the handoff target in `last_handoff_room`.
- **Verification**: Multi-room coordinator/state-machine handoff tests.

### `STATE-07`: Clock-Anchored Timer & Scheduler Parity
- **Category**: `STATE` (`PositiveFeature`)
- **Description**: Whenever `apply_evidence()` or `advance_time()` receives an explicit `now_ts`, `RoomPresenceStateMachine._now()` must anchor that timestamp to `_virtual_wall_base = time.time()`. Subsequent `timer_scheduler` callbacks (`_on_fire()`) and periodic coordinator ticks advance by `max(0.0, time.time() - _virtual_wall_base)` so a live `verify_timeout` or cooling deadline cannot prematurely expire against a stale cached `_virtual_now`.
- **Verification**: Unit regression test in `tests/test_transitions_state_machine.py::test_clock_anchored_scheduler_prevents_stale_virtual_now` and E2E scenario execution in `tests/test_e2e_harness.py`.

### `GUARD-01`: Bounded Liveness (No Stuck Occupied Rooms)
- **Category**: `GUARD` (`FailClosedGuardrail`)
- **Description**: Eliminate `OCCUPIED_SEALED` and indefinite door holds. Every `occupied` sub-state — across both the `transitions` state machine and the coupled EKF/HMM engine — must enforce a finite maximum duration (`max_hold_timeout`, `inactivity_timeout`, `verify_timeout`, `max_unseen_ble_sec`, `max_ekf_hold_sec`) that returns the room to `vacant` when no fresh human evidence arrives.
- **Verification**: Time-advancement disturbance tests in `tests/test_transitions_guardrails.py`, `tests/spatial/test_ble_kalman_tracker.py`, and `tests/engine/test_hmm_engine.py`.

### `PERSON-01`: Single-Owner Resident & Location Resolver
- **Category**: `PERSON` (`PositiveFeature`)
- **Description**: `spatial/resident_presence.py` (`ResidentPresenceResolver`) is the sole authority resolving HA `person.*` entities, HA zones, GPS/Wi-Fi `device_tracker.*`, linked `private_ble_device` entities, and optional secondary corroborators (e.g., vehicle trackers) into a single immutable `HousePresenceContext` per tick. Downstream engines (EKF, HMM, Perimeter) read `HousePresenceContext` rather than performing ad-hoc cross-domain away checks.
- **Verification**: `tests/spatial/test_resident_presence.py`.

### `PERSON-02`: Physical Plausibility BLE/EKF Invalidation
- **Category**: `PERSON` (`FailClosedGuardrail`)
- **Description**: When a resident's primary trackers (`person.*`, phone GPS/zone, home Wi-Fi) place them outside `home` (`not_home` or any named non-home zone such as `McMaster-Carr`), every BLE tracker linked to that resident is marked `ble_eligible=False`, its EKF track is immediately reset, and unattributed cameras/PIRs cannot snap or re-initialize it. Secondary corroborators (such as vehicle trackers) may corroborate an `unknown`/`unavailable` primary state but can never solo-override a `home` resident to `away`.
- **Verification**: `tests/spatial/test_resident_presence.py` and `tests/spatial/test_ble_kalman_tracker.py`.

### `PERSON-03`: Auto-Guest Mode on Away-House Corroborated Activity
- **Category**: `PERSON` (`PositiveFeature`)
- **Description**: When all known residents are definitively away (`all_residents_away=True`) and manual `guest_mode_enabled` is off, sustained corroborated interior human activity (e.g., a babysitter with a child: ≥2 distinct rooms occupied within 5 min or ≥30s continuous camera-confirmed occupancy) transitions the house into `auto_guest_active=True` (`house_mode="guest"`), ignoring brief single-sensor blips. Clears automatically when any resident returns home or when all rooms remain vacant for the clear window (180s).
- **Verification**: `tests/spatial/test_resident_presence.py`.

### `GUARD-02`: Pet-Only Detections Never Mark Occupied
- **Category**: `GUARD` (`FailClosedGuardrail`)
- **Description**: When active room evidence is attributable solely to pets (`pet_present=True` and `human_present=False`), `RoomEvidenceSnapshot.human_evidence_active` must evaluate `False`, keeping the room `vacant` (`is_present=False`).
- **Verification**: Scenario test injecting pet-only detections and asserting `vacant` state and `is_present is False`.

### `GUARD-03`: Headcount Decoupled from Room Occupancy
- **Category**: `GUARD` (`FailClosedGuardrail`)
- **Description**: Whole-house headcount tracking must not call `force_clear()` on room state machines or block room occupancy transitions when `house_occupant_count == 0`.
- **Verification**: Integration test asserting active room occupancy survives `house_occupant_count == 0` without flapping.

### `GUARD-04`: Manual Override Isolation & Recovery
- **Category**: `GUARD` (`FailClosedGuardrail`)
- **Description**: Entering `override` locks `is_present=True` and ignores sensor/timer events; exiting `override` immediately evaluates the current `RoomEvidenceSnapshot` into `occupied_confirmed` or `vacant`.
- **Verification**: Override toggle tests with both active and empty live evidence on release.

### `GUARD-05`: LLM Verification Timeout Fail-Safe
- **Category**: `GUARD` (`FailClosedGuardrail`)
- **Description**: Entering `occupied_verifying` arms a bounded `verify_timeout`; if the Vision/LLM call fails, times out, or raises an exception, the room transitions cleanly to `vacant`.
- **Verification**: Fault-injection test simulating stalled/errored LLM verification.

### `GUARD-06`: Sustaining Actuator Boundary (No Trigger Latching or Manual Entry Pulse)
- **Category**: `GUARD` (`FailClosedGuardrail`)
- **Description**: Monitored room actuators not listed in `trigger_entities` (including entities in `sustaining_conditions` such as `media_player.*` or `switch.*`) must never be added to `coord._active_triggers`, must cleanly discard on `off`, and must be excluded from `__manual_actuation_context__` entry pulses in `evaluate_coordinator_bayesian`. Sustaining conditions hold occupancy only via `occupied_holding` (bounded by `GUARD-01`) and transition cleanly to `occupied_cooling` when turned off.
- **Verification**: Full-coordinator regression test in `tests/test_transitions_guardrails.py::test_sustaining_actuator_never_latches_triggers_or_injects_manual_entry`.

### `GUARD-07`: Hold-Only Spatial Normalization (`negative_space` / `blind_pocket` -> `occupied_holding`)
- **Category**: `GUARD` (`FailClosedGuardrail`)
- **Description**: When spatial inference classifies a room via `negative_space`, `blind_pocket`, or `should_hold_occupied=True` without direct `positive_drivers`, `build_coordinator_evidence_snapshot()` must normalize `human_present=False` and `spatial_blind_pocket_hold=True`. This keeps the room in `occupied_holding` (subject to `max_hold_timeout`) instead of latching `occupied_confirmed` indefinitely.
- **Verification**: Snapshot-normalization and bounded-hold regression test in `tests/test_transitions_guardrails.py::test_hold_only_spatial_estimate_maps_to_occupied_holding`.

### `HMM-01`: Sensor Tiering & Cooldown Reliability Parity
- **Category**: `HMM` (`FailClosedGuardrail`)
- **Description**: `HouseTopologyModel` must classify PIR sensors via `sensor_reliability.py` (`weight_from_cooldown`, `BATTERY_CAMERA_PIR_ENTITIES`, `ECOBEE_MOTION_ENTITIES`). Slow thermal sensors (Ecobee `300s`/`1800s`) and battery camera PIRs (`binary_sensor.family_room_ring_motion`, `cooldown_sec > 60`, or `battery_powered` camera PIRs) are **supporting-only**: they cannot solo-trigger a vacant room, are excluded from primary `room_fast_pirs`, and never inflate `room_spillover_exposure` or `recommended_lighting_threshold` when a dedicated fast PIR exists.
- **Verification**: `tests/engine/test_hmm_requirements.py` and `tests/test_pir_validation.py`.

### `HMM-02`: Bounded Vacant Floor & Fast Primary PIR Entry
- **Category**: `HMM` (`PositiveFeature`)
- **Description**: Continuous EKF negative drift on a vacant room must floor at `_L_PRIOR` (`logit(0.08) ≈ -2.44`) rather than burying vacant rooms at `_L_MIN = -4.8`. In addition, a fresh corroborated primary PIR rise (`age <= 1.0`) evaluates from at least `_L_PRIOR` regardless of `has_high_value_sensor`, allowing open-plan camera rooms (`Kitchen`, `Family Room`, `Living Room`, `Dining Room`) to cross `theta_enter` promptly on their dedicated fast PIR without waiting for Frigate or BLE.
- **Verification**: `tests/engine/test_hmm_requirements.py`.

### `HMM-03`: Topology-Aware Spillover (Open-Plan Flow vs. Dead-End Doorway Bleed)
- **Category**: `HMM` (`FailClosedGuardrail`)
- **Description**: Separate spillover handling by room topology instead of a single undifferentiated scalar:
  - **Open-plan rooms** (`OPEN_PLAN_MAIN_ROOMS`): Do not chain `TRANSIT_ROOM` neighbor activity into spillover attenuation, and do not inflate `recommended_lighting_threshold` above `theta_enter` for open-plan rooms that rely on fast entry + fast self-correction (`HMM-05`).
  - **Dead-end non-camera rooms with doorway bleed** (e.g., `Guest Room` whose PIR spills into its sole connected room `Upstairs Hallway & Stairs`): When the sole connected room triggered recently (walk-by window `<= 8s`), suppress the neighbor boost (`+0.85`) and sensor-scarcity boost (`1.75x`) so a single hallway walk-by cannot cross `theta_enter`. Entry requires a second PIR pulse, sustained motion after hallway activity clears, or EKF movement into the room.
- **Verification**: `tests/engine/test_hmm_requirements.py` and `tests/engine/test_limited_sensor_and_dead_end.py`.

### `HMM-04`: Automation-Actuated Sustaining Loop Guard
- **Category**: `HMM` (`FailClosedGuardrail`)
- **Description**: When `HouseHMMEngine` evaluates `sustaining_conditions` on actuator entities (`light.*`, `switch.*`, `fan.*`, `cover.*`, `media_player.*`), it must ignore any actuator that the room's `RoomActuationTracker` marks as automation-latched (`is_entity_auto_latched(eid) == True`). Only manually/voice-actuated lights or non-automated media/appliance conditions may sustain occupancy, preventing a false entry from turning on a room light that then holds the room occupied.
- **Verification**: `tests/engine/test_hmm_requirements.py`.

### `HMM-05`: Tentative Entry & Fast Self-Correction Contract
- **Category**: `HMM` (`PositiveFeature`)
- **Description**: Track per-room `entry_confirmed: bool` for the active occupied session (`True` once corroborated by a Tier-1 camera subzone, Tier-2 edge vision, EKF `>= 50%`, door entry, manual sustaining condition, or a second/sustained PIR pulse after `>= 5s`; `False` on an initial single fast-PIR entry). If an unconfirmed entry receives no corroboration and either its dedicated camera remains clear or a connected room receives fresh primary evidence, accelerate drain so the room clears rapidly and expose `entry_confirmed`, `fast_correction_clear`, and `recommended_off_delay_sec` (`25s` on fast-correction clear vs. `None` for normal room timeout) on `binary_sensor.<room>_presence`.
- **Verification**: `tests/engine/test_hmm_requirements.py`.

### `HMM-06`: Tier-2 Edge Vision (Tapo/ONVIF) Corroboration & VLM Escalation
- **Category**: `HMM` (`PositiveFeature`)
- **Description**: Support a 3-tier vision hierarchy alongside normalized semantic probability thresholds (`60%` enter / `50%` clear, EKF bands `20%` weak / `50%` confirmed / `70%` locked, confidence tiers `20%` / `40%` / `60%` / `80%`):
  - **Tier-1 (Interior Subzone)**: Frigate per-room subzones (`*_person_occupancy`).
  - **Tier-2 (Whole-Frame Edge Vision)**: On-camera Tapo/ONVIF person/motion triggers (`edge_vision_entities`, `*_person_detection`, `*_cell_motion_detection`). Corroborates PIRs and confirms tentative entries; if the camera declares `spills_into`, it cannot solo-trigger a vacant room without local corroboration (PIR, EKF `>= 20%`, or already occupied).
  - **Tier-3 (VLM Escalation)**: When Tier-2 edge vision is active while Tier-1 Frigate is clear in `[20%, 80%)`, accelerate `ambiguity_dwell_sec` (`2x`) and expose `edge_vision_active=True` and `vlm_escalation_reason="tier2_disagrees_with_frigate"`.
- **Verification**: `tests/engine/test_hmm_requirements.py`.

### `SIGNAL-01`: Person-Coupled Trigger Gate
- **Category**: `SIGNAL` (`FailClosedGuardrail`)
- **Description**: Transitioning a `vacant` room to `occupied_confirmed` requires at least one active person-coupled initiator passing `is_human_exclusive_initiator(...)`: **Vision/Camera** (`camera.*`, Frigate person/subzone), **Validated PIR** (passed `PIRValidationStateMachine`), **BLE proximity** (`sensor.*_ble_area`, `device_tracker.*`), or `__spatial_negative_space__`. Machine/environmental/device signals (UPS power, left-on `light.*`/`switch.*`/`fan.*`, `media_player.*`, `binary_sensor.basement_media_playing`, `sensor.*_dhumidity`) cannot initiate occupancy from `vacant`, even when multiple non-exclusive signals fire simultaneously.
- **Verification**: `tests/test_signal_exclusivity.py`.

### `SIGNAL-02`: Non-Exclusive Signal Classification, De-Pinning & Bayesian Demotion
- **Category**: `SIGNAL` (`PositiveFeature`)
- **Description**: `sensor_reliability.py` sets `is_human_exclusive=False` and `reliability_weight=0.35` for `power_monitor`, `media_player`, `actuator`, `environmental`, `contact_static`, and generic `sensor.*` entities. `spatial_inference.py` does not pin `resident_a_pinned_rooms` from `sensor.office_ups_used_watts_filtered`. Store migration (`store_migrations.py`) and topology compilation (`topology_rule_applier.py`) idempotently temper non-human-exclusive `bayesian_observations` to `supporting`, and `PDDStateGraphView` + `panel.js` surface `human_exclusive` (`Person` vs `Supporting`) per sensor.
- **Verification**: `tests/test_signal_exclusivity.py`.

### `SIGNAL-03`: Contradictory Resident BLE Guard on Machine Power Holds
- **Category**: `SIGNAL` (`FailClosedGuardrail`)
- **Description**: While a room is already occupied (`occupied_confirmed`/`occupied_holding`), machine power thresholds (e.g., `sensor.office_ups_used_watts_filtered > 140`) may corroborate hold evidence only while no primary resident BLE tracker contradicts the room. If active triggers are clear and a primary resident BLE tracker reports a known room other than the room or `Away`, `is_condition_contradicted_by_ble()` suppresses the power hold condition and transitions the room to `occupied_cooling -> vacant` (preventing remote-control CPU workloads from holding `Office` occupied indefinitely).
- **Verification**: `tests/test_signal_exclusivity.py` and `tests/test_e2e_harness.py`.
### `BAYES-01`: Bayesians Never Start Occupancy (Score & Corroborated Hold Only)
- **Category**: `BAYESIAN` (`FailClosedGuardrail`)
- **Description**: `bayesian_occupied` alone never transitions a `vacant` room to `occupied_confirmed`. Entry from `vacant` requires direct human-coupled evidence (`active_triggers`, `camera_confirmed`, `human_present`) or manual override. Once occupied, `bayesian_occupied` contributes confidence scoring and bounded hold/corroboration (`has_hold_evidence -> occupied_holding`), never triggering adjacent handoffs while `vacant`.
- **Verification**: `tests/test_bayesian_requirements.py` and `tests/test_e2e_harness.py`.

### `BAYES-02`: Explicit-Only Bayesian Observations (No Silent Clutter Injection)
- **Category**: `BAYESIAN` (`PositiveFeature`)
- **Description**: When a room configures explicit `bayesian_observations`, `build_effective_observations()` evaluates only those explicit deduplicated entries without silently appending excluded `trigger_entities` or `sustaining_conditions`. Empty bootstrap configs include only human-exclusive triggers and demoted `supporting` sustaining signals.
- **Verification**: `tests/test_bayesian_requirements.py`.

### `BAYES-03`: Single-Pass Cooldown/Signal Tempering & Supporting Floor Repair
- **Category**: `BAYESIAN` (`PositiveFeature`)
- **Description**: Persisted tempered observations record `cooldown_weighted` / `signal_weighted` markers so `resolve_observation_weights()` never double-tempers `cooldown_sec` entities at runtime. `_PRESET_BASE_WEIGHTS["supporting"]` and topology/migration helpers align on `(0.55, 0.20)`, repair legacy inverted `< 0.50` supporting floors, and drop zero-lift (`pt == pf`) dead entries idempotently.
- **Verification**: `tests/test_bayesian_requirements.py`.

### `BAYES-04`: Asymmetric Negative Evidence (Confirmed BLE Contradiction Only; Camera & PIR Off Neutral)
- **Category**: `BAYESIAN` (`FailClosedGuardrail`)
- **Description**: Camera whole-frame/zone `off` and PIR `off` observations remain strictly neutral (`penalize_when_off=False`, `LR=1.0`). A `ble_tracker` observation pointing elsewhere applies negative evidence `(1-pt)/(1-pf)` only when Guest Mode is disabled, no other resident BLE tracker reports this room, and the destination room has confirmed non-BLE physical human corroboration (preventing cross-floor BLE bleed jumps from falsely penalizing rooms).
- **Verification**: `tests/test_bayesian_requirements.py` and `tests/test_e2e_harness.py`.

### `ENTITY-01`: Presence Binary Sensor & Attributes Contract
- **Category**: `ENTITY` (`PositiveFeature`)
- **Description**: Expose `binary_sensor.<room>_presence` (`is_on` when in `occupied.*` or `override`) with clean automation attributes: `occupancy_state`, `is_cooling_down`, `cooling_remaining_sec`, `state_reason`, `verified_by`, `transition_history`, plus spatial/causal attributes (`human_present`, `pet_present`, `occupant_type`, `inferred_subregion`, `manual_intent`, `manual_off_suppressed`).
- **Verification**: Entity state and attribute contract tests in `tests/test_presence_designer_entities.py`.

### `REPLAY-01`: Deterministic Replay & Scenario Simulation
- **Category**: `REPLAY` (`PositiveFeature`)
- **Description**: Drive historical and synthetic timelines through `RoomPresenceStateMachine` using deterministic virtual clock steps, verifying parity with live execution.
- **Verification**: Replay engine unit and scenario tests in `tests/test_replay_and_statistics.py`.

### `REPLAY-02`: E2E Multi-Room Scenario & HA Recorder Playback Harness
- **Category**: `REPLAY` (`PositiveFeature`)
- **Description**: Provide a zero-sleep deterministic `VirtualHAHarness`, declarative JSON/YAML `scenario_runner`, HA Recorder SQLite / History JSON / PDD `.storage` playback loader (`ha_playback`), CLI runner (`scripts/replay_scenario.py`), and 6-part `ScenarioAssertionError` diagnostic envelope executing real multi-room coordinators and entity classes end-to-end.
- **Verification**: Full E2E scenario, disturbance injection (`unavailable`/`unknown`), parameter sweep, and SQLite/JSON playback tests in `tests/test_e2e_harness.py`.

### `NOTIFY-01`: Slack Transition Driver Attribution
- **Category**: `NOTIFY` (`PositiveFeature`)
- **Description**: Emit Slack transition alerts using the `transitions` audit record (`trigger`, `source -> dest`, `reason`, and active spatial/sensor evidence).
- **Verification**: Notification dispatcher tests in `tests/test_presence_designer_coordinator_notifications.py`.

### `UI-01` & `UI-02`: Live State Diagram & Reworked Automations UI
- **Category**: `UI` (`PositiveFeature`)
- **Description**: Expose `/api/presence_detection_designer/...` state-graph and transition-history endpoints and render a live Mermaid state diagram + fired-transition log in `panel.js`, alongside updated automation templates/UI consuming the new entity attributes.
- **Verification**: View API serialization tests in `tests/test_views.py` and UI layout/E2E verification.
