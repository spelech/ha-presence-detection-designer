# Software Requirements Specification: Presence Detection Designer

This specification defines the functional requirements, category taxonomy, guardrails, and automated test traceability matrix for the **Presence Detection Designer (`ha-presence-detection-designer`)**.

> **Architectural Scope & Breaking Redesign Decisions**
> - **Wasp-in-a-Box Retired:** Door-bounded indefinite latching (`OCCUPIED_SEALED`, `Mode.BOUNDED` infinite holds) is removed entirely.
> - **No Backwards Compatibility:** Legacy `BoxState` strings, attributes, and old WIB test assumptions are abandoned in favor of a clean `transitions` state machine contract.
> - **Floorplan & Spatial Engine Preserved:** Existing 2D floorplan geometry, doorway occlusion, camera raycasting, and spatial classification remain the evidence foundation.
> - **Coupled Continuous-Time Log-Odds HMM in Production (`HMM-01`..`HMM-13`):** All rooms mapped on the floorplan are governed by `HouseHMMEngine`, synchronized into `RoomPresenceStateMachine` via `apply_hmm_belief_to_machine()`. The standalone per-room Bayesian/timer path serves unmapped rooms and unit fallback; the legacy per-room `PIRValidationStateMachine` candidate gate (`PIR-01`/`PIR-02`) is retired.
> - **Pets Excluded from Occupancy:** Pet-only detections (`pet_present=True`, `human_present=False`) must not mark a room occupied.
> - **Headcount Decoupled:** Whole-house headcount and conservation-law stomping are decoupled from room state machines (`GUARD-03`) and tracked separately (`PERIM-01`, `PERIM-02`).

---

## Requirement Category Taxonomy

Requirement identifiers use `<CATEGORY>-<NN>` format. Every requirement represents a single cohesive behavior or guardrail and maps to one or more focused `@pytest.mark.requirement(...)` tests.

| Category Code | Domain Scope | Proof Types |
| :--- | :--- | :--- |
| **`SPATIAL`** | Floorplan geometry, wall/doorway raycasting, camera cones, human vs. pet localization | `PositiveFeature` / `FailClosedGuardrail` |
| **`BLE`** | Native BLE scanner hub, RSSI path-loss calibration, IRK/MAC/iBeacon resolution, RF fingerprinting, 2D EKF tracking | `PositiveFeature` / `FailClosedGuardrail` |
| **`HMM`** | Production coupled continuous-time log-odds HMM: sensor tiering, spillover, vacant floor, auto-latch guard, tentative fast correction, Tier-2/3 vision | `PositiveFeature` / `FailClosedGuardrail` |
| **`STATE`** | `transitions` (`HierarchicalGraphMachine`) room lifecycle, timers, audit log, Mermaid export, evidence adapter, handoff, hold lockout | `PositiveFeature` / `FailClosedGuardrail` |
| **`GUARD`** | Bounded liveness (no stuck rooms across SM/EKF/HMM), pet exclusion, headcount decoupling, override isolation, LLM timeout, actuator & spatial hold boundaries | `FailClosedGuardrail` |
| **`PERSON`** | Single-owner resident/location resolver (`person.*`, HA zones, GPS/Wi-Fi, linked BLE, secondary corroborators, auto-Guest Mode) | `PositiveFeature` / `FailClosedGuardrail` |
| **`PERIM`** | House perimeter door vectors, exit corroboration windows, headcount reconciliation | `PositiveFeature` / `FailClosedGuardrail` |
| **`SIGNAL`** | Person-coupled trigger gating, non-exclusive signal classification, de-pinning/demotion, and machine power hold contradiction | `PositiveFeature` / `FailClosedGuardrail` |
| **`CAUSAL`** | Actor attribution, automation-echo suppression, condition operator evaluation, camera rejection cooldown | `PositiveFeature` / `FailClosedGuardrail` |
| **`BAYESIAN`** | Standalone/fallback per-room Bayesian scorer (`bayesian_engine.py`, `bayesian_serializer.py`) | `PositiveFeature` / `FailClosedGuardrail` |
| **`LLM`** | Multimodal LLM verification & JSON parsing (`llm_verifier.py`), NL/heuristic config translation (`config_translator.py`) | `PositiveFeature` / `FailClosedGuardrail` |
| **`ENTITY`** | Home Assistant `binary_sensor`, `button`, `switch`, `sensor`, and integration services | `PositiveFeature` |
| **`STORE`** | Persistent `.storage` room revisions, rollback, global settings, device presets, and config flow | `PositiveFeature` |
| **`DIAG`** | Timeline reconstruction, HA Recorder history collection, analytics views, CV camera alignment | `PositiveFeature` |
| **`MCP`** | Shared service layer, native Streamable HTTP MCP endpoint (`/api/presence_detection_designer/mcp`), REST parity, and usage telemetry | `PositiveFeature` / `FailClosedGuardrail` |
| **`REPLAY`** | Deterministic historical/synthetic replay harness, E2E multi-room coordinator runner, and golden suite | `PositiveFeature` |
| **`NOTIFY`** | Slack/HA transition cards and transition-driver attribution | `PositiveFeature` / `FailClosedGuardrail` |
| **`UI`** | REST state-graph/settings views, device preset library, Lovelace card, blueprints, and live frontend panel | `PositiveFeature` |

---

## Requirements and Traceability Matrix

### Spatial & BLE Tracking (`SPATIAL`, `BLE`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`SPATIAL-01`** | `SPATIAL` | `PositiveFeature` | **Wall & Doorway Occluded Raycasting** | Solid walls block camera/PIR cones; doorway apertures pass sightlines into adjacent rooms. | `tests/spatial/test_spatial_topology.py` |
| **`SPATIAL-02`** | `SPATIAL` | `PositiveFeature` | **Spatial Localization & Human/Pet Classification** | Computes per-room `human_present`, `pet_present`, `occupant_type`, `inferred_subregion`, and blind-pocket/shade exclusions. | `tests/spatial/test_spatial_inference.py`, `tests/engine/test_step1_occupancy_fixes.py` |
| **`BLE-01`** | `BLE` | `PositiveFeature` | **Native BLE Scanner Hub & RSSI Path-Loss Calibration** | Collects active proxy ranges, skips disabled proxies, applies `rssi_offset`/path-loss clamping (`[0.1m, 50.0m]`), and supports `quirk_profile` adapters. | `tests/test_proxy_calibration.py`, `tests/spatial/test_native_ble_hub.py` |
| **`BLE-02`** | `BLE` | `PositiveFeature` | **IRK / Static MAC / iBeacon Resolution & Bounded Cache** | Resolves RPAs via `private_ble_device` IRKs, static MACs, iBeacons, and Bermuda aliases with bounded LRU/TTL cache pruning. | `tests/spatial/test_native_ble_hub.py` |
| **`BLE-03`** | `BLE` | `PositiveFeature` | **Proxy-to-Proxy RF Fingerprinting** | Learns inter-proxy RSSI vectors via rolling median outlier rejection, expires stale pairs, cancels wall attenuation, and selects floor/room fixes. | `tests/spatial/test_ble_fingerprint.py` |
| **`BLE-04`** | `BLE` | `PositiveFeature` | **2D BLE EKF Tracking & Floor Hysteresis** | Converges 2D position/velocity, rejects multipath via Mahalanobis gate, snaps on camera confirmation, and resists single-tick vertical floor bleed. | `tests/spatial/test_ble_kalman_tracker.py` |

### Coupled Production HMM (`HMM`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`HMM-01`** | `HMM` | `FailClosedGuardrail` | **Sensor Tiering & Supporting-Only Slow/Battery PIR Guard** | `HouseTopologyModel` classifies PIRs via `sensor_reliability.py`; slow thermal PIRs and battery camera PIRs (`cooldown_sec > 60`) are supporting-only and never solo-trigger vacant rooms. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-02`** | `HMM` | `PositiveFeature` | **Fast-PIR Spillover & Lighting Threshold Non-Inflation** | Dedicated fast PIRs are never excluded or inflated in `room_spillover_exposure` or `recommended_lighting_threshold` by co-located slow/battery camera PIRs. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-03`** | `HMM` | `PositiveFeature` | **Bounded Vacant Floor** | Continuous EKF negative drift on a vacant room floors at `_L_PRIOR` (`logit(0.08) ≈ -2.44`), never burying vacant rooms at `_L_MIN = -4.8`. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-04`** | `HMM` | `PositiveFeature` | **Fast Primary PIR Entry from Prior** | Fresh primary PIR rise (`age <= 1.0`) evaluates from at least `_L_PRIOR` regardless of `has_high_value_sensor`, enabling prompt open-plan entry without waiting for Frigate/BLE. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-05`** | `HMM` | `PositiveFeature` | **Open-Plan Flow Spillover Isolation** | Open-plan rooms (`OPEN_PLAN_MAIN_ROOMS`) do not chain `TRANSIT_ROOM` neighbor activity into spillover attenuation or inflate `recommended_lighting_threshold` above `theta_enter`. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-06`** | `HMM` | `FailClosedGuardrail` | **Dead-End Doorway Bleed Suppression** | Dead-end non-camera rooms with doorway bleed suppress neighbor/scarcity entry boosts during a recent hallway walk-by (`<= 8s`), requiring a second pulse, sustained motion, or EKF entry. | `tests/engine/test_hmm_requirements.py`, `tests/engine/test_limited_sensor_and_dead_end.py` |
| **`HMM-07`** | `HMM` | `FailClosedGuardrail` | **Automation-Actuated Sustaining Loop Guard** | `HouseHMMEngine` ignores `sustaining_conditions` (`light.*`, `switch.*`, `fan.*`, etc.) marked automation-latched (`is_entity_auto_latched == True`) by `RoomActuationTracker`. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-08`** | `HMM` | `PositiveFeature` | **Tentative Entry Tracking & Fast Self-Correction** | Tracks `entry_confirmed` per session; unconfirmed single-PIR entries with a clear interior camera or fresh adjacent primary activity drain rapidly (`fast_correction_clear=True`, `recommended_off_delay_sec=25`). | `tests/engine/test_hmm_requirements.py` |
| **`HMM-09`** | `HMM` | `PositiveFeature` | **Tier-2 Edge Vision Corroboration & Spillover Guard** | Whole-frame edge vision (`*_person_detection`, `*_cell_motion_detection`) corroborates PIRs and confirms tentative entries, but cannot solo-trigger a vacant room when the camera has `spills_into` neighbors. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-10`** | `HMM` | `PositiveFeature` | **Tier-3 VLM Disagreement Escalation** | When Tier-2 edge vision is active while Tier-1 Frigate is clear in `[20%, 80%)`, accelerates `ambiguity_dwell_sec` (`2x`) and sets `edge_vision_active=True` and `vlm_escalation_reason="tier2_disagrees_with_frigate"`. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-11`** | `HMM` | `PositiveFeature` | **Production HMM Room Calibration, Media Hold & EKF Sleep Lock** | `DEFAULT_GLOBAL_SETTINGS` enables coupled HMM; exposes per-room confidence/spillover attributes, supports `media_player` sustaining holds, and holds stationary EKF sleep until cross-room movement. | `tests/engine/test_hmm_production_engine.py` |
| **`HMM-12`** | `HMM` | `PositiveFeature` | **Confirmed Quiet Hold, Multi-PIR Corroboration & Multi-Person Sleep Hold** | Confirmed rooms bridge brief Frigate motion-gated dropouts (~50–70s standard, ~2–3 min sleep) while preserving ~8–10s connected-room handoff exits and fast unconfirmed PIR clears; 2+ co-firing fast PIRs confirm occupancy without camera sight; `sleep` `quiet_role_hold` is not canceled by unrelated cameras in non-connected rooms. | `tests/engine/test_hmm_requirements.py` |
| **`HMM-13`** | `HMM` | `PositiveFeature` | **Scheduled & Explicit Sleep Mode Gating** | Rooms configured with `room_role="sleep"` behave as `standard` rooms (`RoomRole.STANDARD`) when Sleep Mode is inactive, and activate `RoomRole.SLEEP` behavior (including tolerating unconfirmed single-PIR entries under blankets/darkness) only when `sleep_mode_enabled=True` (via `HouseSleepModeSwitch`, `set_sleep_mode`, or `pdd_set_sleep_mode`) or within the configured `sleep_schedule_start`–`sleep_schedule_end` window when `sleep_schedule_enabled=True`. | `tests/engine/test_hmm_requirements.py` |

### State Machine (`STATE`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`STATE-01`** | `STATE` | `PositiveFeature` | **Hierarchical `transitions` Room Lifecycle** | Each room uses a fixed `HierarchicalGraphMachine` (`vacant`, `occupied.{confirmed,holding,cooling,verifying}`, `override`); coupled-HMM rooms sync via `apply_hmm_belief_to_machine()`. | `tests/engine/test_transitions_state_machine.py`, `tests/engine/test_presence_designer_const.py`, `tests/engine/test_presence_designer_state_machine.py`, `tests/engine/test_presence_designer_scenarios.py` |
| **`STATE-02`** | `STATE` | `PositiveFeature` | **Event-Driven Entry/Exit Timers (Standalone/Fallback)** | Timed states (`holding`, `cooling`, `verifying`) schedule a single timeout on enter and cancel it on any exit; virtual clock stepping works identically for replay. | `tests/engine/test_transitions_state_machine.py`, `tests/engine/test_presence_designer_scenarios.py` |
| **`STATE-03`** | `STATE` | `PositiveFeature` | **Transition Audit Log & Guard Attribution** | Every attempted trigger appends a structured `TransitionRecord` (`timestamp`, `trigger`, `source`, `dest`, `accepted`, `reason`, `guards`) to a bounded ring buffer. | `tests/engine/test_transitions_state_machine.py` |
| **`STATE-04`** | `STATE` | `PositiveFeature` | **Live Mermaid Diagram Generation** | `get_mermaid_diagram()` returns a valid `stateDiagram-v2` string directly from `HierarchicalGraphMachine.get_graph().draw(None)` containing all states and edges. | `tests/engine/test_transitions_state_machine.py` |
| **`STATE-05`** | `STATE` | `PositiveFeature` | **Normalized Evidence Snapshot Adapter** | State machine evaluates transitions exclusively from a typed `RoomEvidenceSnapshot`, decoupling scoring from transition logic. | `tests/engine/test_transitions_state_machine.py` |
| **`STATE-06`** | `STATE` | `PositiveFeature` | **Adjacent Room Handoff During Cooling (Standalone/Fallback)** | When an adjacent connected room enters `occupied` and a standalone room is `occupied_cooling` (or has no active non-PIR evidence), it clears cleanly to `vacant` with handoff attribution. | `tests/engine/test_transitions_state_machine.py`, `tests/engine/test_presence_designer_state_machine.py`, `tests/spatial/test_spatial_topology.py` |
| **`STATE-07`** | `STATE` | `PositiveFeature` | **Clock-Anchored Timer & Scheduler Parity** | Explicit `now_ts` calls anchor to `time.time()` so subsequent `timer_scheduler` callbacks (`_on_fire`) and 1s ticks observe elapsed clock time instead of stale `_virtual_now`. | `tests/engine/test_transitions_state_machine.py` |
| **`STATE-08`** | `STATE` | `FailClosedGuardrail` | **Hold-Resumption Lockout After Hold Expiry or Empty LLM** | After `HOLD_EXPIRED` or `LLM_EMPTY` vacates a room, `occupied_verifying` ignores `hold_snap` and `vacant` blocks re-entering `occupied_holding` on stale sustaining conditions until fresh human entry. | `tests/engine/test_hold_resume_and_camera_vision_gate.py` |

### Fail-Closed Guardrails (`GUARD`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`GUARD-01`** | `GUARD` | `FailClosedGuardrail` | **State-Machine Bounded Liveness (No Stuck Occupied Rooms)** | Every `occupied` sub-state enforces finite timeouts (`max_hold_timeout`, `inactivity_timeout`, `verify_timeout`) returning the room to `vacant` when no fresh human evidence arrives. | `tests/engine/test_transitions_guardrails.py`, `tests/engine/test_presence_designer_state_machine.py`, `tests/engine/test_presence_designer_scenarios.py`, `tests/engine/test_e2e_harness.py` |
| **`GUARD-02`** | `GUARD` | `FailClosedGuardrail` | **Pet-Only Detections Never Mark Occupied** | When evidence indicates only a pet (`pet_present=True`, `human_present=False`), `RoomEvidenceSnapshot` and `HouseHMMEngine` do not activate human occupancy and `is_present` stays `False`. | `tests/engine/test_transitions_guardrails.py`, `tests/engine/test_hmm_production_engine.py`, `tests/engine/test_causal_context_and_people_pet.py` |
| **`GUARD-03`** | `GUARD` | `FailClosedGuardrail` | **Headcount Decoupled from Room Occupancy** | Whole-house headcount changes (including `count == 0`) never `force_clear` or block room occupancy state machines. | `tests/engine/test_transitions_guardrails.py`, `tests/spatial/test_house_perimeter_and_headcount.py` |
| **`GUARD-04`** | `GUARD` | `FailClosedGuardrail` | **Manual Override Isolation & Recovery** | Enabling override forces `override` (`is_present=True`) and ignores sensor events; clearing override re-evaluates the live `RoomEvidenceSnapshot` immediately. | `tests/engine/test_transitions_guardrails.py`, `tests/engine/test_presence_designer_state_machine.py`, `tests/engine/test_hmm_production_engine.py` |
| **`GUARD-05`** | `GUARD` | `FailClosedGuardrail` | **LLM Verification Timeout Fail-Safe** | If Vision/LLM verification hangs, errors, or returns malformed data while in `occupied_verifying`, `verify_timeout` fails closed toward `vacant` instead of wedging. | `tests/engine/test_transitions_guardrails.py`, `tests/engine/test_presence_designer_state_machine.py`, `tests/engine/test_presence_designer_scenarios.py` |
| **`GUARD-06`** | `GUARD` | `FailClosedGuardrail` | **Sustaining Actuator Boundary** | Actuators outside `trigger_entities` (e.g., `sustaining_conditions` like TVs/switches) never enter `_active_triggers`, discard cleanly on `off`, and never inject manual-entry Bayesian pulses. | `tests/engine/test_transitions_guardrails.py` |
| **`GUARD-07`** | `GUARD` | `FailClosedGuardrail` | **Hold-Only Spatial Normalization** | `negative_space` / `blind_pocket` spatial holds with no direct `positive_drivers` normalize to `spatial_blind_pocket_hold=True` and `human_present=False`, entering `occupied_holding` with bounded `max_hold_timeout`. | `tests/engine/test_transitions_guardrails.py`, `tests/engine/test_step1_occupancy_fixes.py` |
| **`GUARD-08`** | `GUARD` | `FailClosedGuardrail` | **EKF & HMM Bounded Unseen BLE Liveness** | EKF resets unseen BLE tracks after `max_unseen_ble_sec` (`120s`), `extract_ekf_room_probs` ignores `active_proxy_count == 0`, and HMM bounds `ekf_stationary_hold` by `max_ekf_hold_sec`. | `tests/spatial/test_resident_presence.py`, `tests/spatial/test_ble_kalman_tracker.py` |

### Resident Presence & House Perimeter (`PERSON`, `PERIM`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`PERSON-01`** | `PERSON` | `PositiveFeature` | **Single-Owner Resident & Location Resolver** | `ResidentPresenceResolver` resolves `person.*`, HA zones, GPS/Wi-Fi trackers, linked BLE trackers, and optional secondary corroborators into an immutable `HousePresenceContext`. | `tests/spatial/test_resident_presence.py` |
| **`PERSON-02`** | `PERSON` | `FailClosedGuardrail` | **Physical Plausibility BLE/EKF Invalidation** | When a resident's primary trackers place them outside `home`, linked BLE trackers are marked `ble_eligible=False`, EKF tracks reset immediately, and unattributed cameras/PIRs cannot snap them. | `tests/spatial/test_resident_presence.py` |
| **`PERSON-03`** | `PERSON` | `FailClosedGuardrail` | **Secondary Corroborator Non-Override Guard** | Secondary corroborators (e.g., vehicle trackers) may corroborate an `unknown`/`unavailable` primary state, but never solo-override a `home` resident to `away`. | `tests/spatial/test_resident_presence.py` |
| **`PERSON-04`** | `PERSON` | `PositiveFeature` | **Auto-Guest Mode on Away-House Corroborated Activity** | When all residents are away and manual Guest Mode is off, sustained corroborated interior human activity activates `auto_guest_active=True` while ignoring brief blips, clearing on resident return or 180s vacancy. | `tests/spatial/test_resident_presence.py` |
| **`PERIM-01`** | `PERIM` | `PositiveFeature` | **Perimeter Door Vectors & Exit Corroboration** | Tracks exterior ingress/egress door cycles, ignores interior doors, suppresses duplicate transits, and holds side-door exits pending exterior motion corroboration within the configured window. | `tests/spatial/test_house_perimeter_and_headcount.py` |
| **`PERIM-02`** | `PERIM` | `PositiveFeature` | **Headcount Reconciliation & House Mode Sensor** | Reconciles `house_occupant_count` and categorical `house_mode` (`vacant`, `occupied`, `guest`, `pet_only`) against active room occupancy and ambiguous exits without overriding manual `guest` mode. | `tests/spatial/test_house_perimeter_and_headcount.py` |

### Signal Exclusivity & Causal Context (`SIGNAL`, `CAUSAL`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`SIGNAL-01`** | `SIGNAL` | `FailClosedGuardrail` | **Person-Coupled Trigger Gate** | Non-human-exclusive signals (UPS power, left-on lights/switches/fans, media players, `dhumidity`, static contacts) cannot trigger `vacant -> occupied` solo or combined; entry requires Vision, PIR, or BLE proximity. | `tests/engine/test_signal_exclusivity.py` |
| **`SIGNAL-02`** | `SIGNAL` | `PositiveFeature` | **Non-Exclusive Signal Classification & Demotion** | `sensor_reliability.py` classifies machine/environmental signals (`is_human_exclusive=False`, `reliability_weight=0.35`), removes UPS spatial pinning, and demotes Bayesian weights idempotently. | `tests/engine/test_signal_exclusivity.py` |
| **`SIGNAL-03`** | `SIGNAL` | `FailClosedGuardrail` | **Contradictory Resident BLE Guard on Machine Power Holds** | When a machine power condition holds `occupied_holding` while primary triggers are clear and a primary resident BLE tracker places Resident A elsewhere or `Away`, the UPS hold is suppressed. | `tests/engine/test_signal_exclusivity.py`, `tests/engine/test_e2e_harness.py` |
| **`CAUSAL-01`** | `CAUSAL` | `PositiveFeature` | **Actor Attribution, Area Actuator Discovery, Light-Change Camera Filter & Exit-Correlated Suppression** | Discovers room actuators from the HA Area/Device/Entity registries (`Mapping`-safe) plus explicit config, classifies state changes (`google_assistant`, `physical_switch`, `automation`, `ui_user`), suppresses automation group-echoes within `3.0s`, supports a toggleable `light_change_camera_filter_enabled` settling gate (default `10s`) to ignore uncorroborated camera exposure/IR glitches on light transitions, and preserves `manual_off_suppressed` across uncorroborated vacant dips until a corroborated exit (connected room activity or boundary door) or bounded vacancy (`inactivity_timeout`) resets it to `auto`. | `tests/engine/test_causal_context_and_people_pet.py` |
| **`CAUSAL-02`** | `CAUSAL` | `PositiveFeature` | **Condition Evaluator Operators & Unknown/Unavailable Safety** | Evaluates `equals`, `not_equals`, `greater_than`, `less_than`, `in`, and attribute conditions safely, returning `False` on `None`, `"unknown"`, or `"unavailable"`. | `tests/engine/test_presence_designer_condition.py` |
| **`CAUSAL-03`** | `CAUSAL` | `FailClosedGuardrail` | **Camera Verification Rejection Cooldown Guard** | `is_camera_verification_rejected()` enforces the rejection cooldown window (`DEFAULT_CAM_REJECT_COOLDOWN_SEC`) so recently rejected camera verifications do not immediately re-trigger. | `tests/engine/test_hold_resume_and_camera_vision_gate.py` |

### Standalone/Fallback Bayesian Engine (`BAYESIAN`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`BAYES-01`** | `BAYESIAN` | `FailClosedGuardrail` | **Bayesians Never Start Occupancy** | `bayesian_occupied` alone never transitions a `vacant` room to `occupied_confirmed`; once occupied, it contributes confidence scoring and bounded `occupied_holding`. | `tests/engine/test_bayesian_requirements.py` |
| **`BAYES-02`** | `BAYESIAN` | `PositiveFeature` | **Explicit-Only Bayesian Observations** | Explicit `bayesian_observations` evaluate only deduplicated explicit entries without silently injecting excluded `trigger_entities` or `sustaining_conditions`. | `tests/engine/test_bayesian_requirements.py` |
| **`BAYES-03`** | `BAYESIAN` | `PositiveFeature` | **Single-Pass Tempering, Supporting Floor & Dead-Entry Pruning** | `cooldown_weighted`/`signal_weighted` markers prevent double-tempering at runtime; `< 0.50` supporting floors repair to `(0.55, 0.20)` and `pt == pf` dead entries are purged idempotently. | `tests/engine/test_bayesian_requirements.py` |
| **`BAYES-04`** | `BAYESIAN` | `FailClosedGuardrail` | **Asymmetric Negative Evidence** | Camera/PIR `off` states remain neutral (`LR=1.0`); `ble_tracker` negative evidence applies only when Guest Mode is off, no local BLE matches, and the destination room has non-BLE physical corroboration. | `tests/engine/test_bayesian_requirements.py`, `tests/engine/test_e2e_harness.py` |

### LLM Verification & Translation (`LLM`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`LLM-01`** | `LLM` | `PositiveFeature` | **Multimodal LLM Vision Verification & JSON Parsing** | `LLMVerifier` acquires snapshots, verifies via Vision API / Conversation / AI Task, parses JSON/markdown/keyword responses, and fails safely on HTTP/network errors. | `tests/integration/test_presence_designer_llm.py`, `tests/integration/test_presence_designer_bayesian_and_translation.py` |
| **`LLM-02`** | `LLM` | `PositiveFeature` | **Natural-Language & Heuristic Room Config Translation** | `config_translator.py` & `bayesian_serializer.py` translate natural language, YAML, and HA area entities into valid room configs and human-readable explanations. | `tests/integration/test_presence_designer_bayesian_and_translation.py` |

### Home Assistant Entities, Store & Config (`ENTITY`, `STORE`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`ENTITY-01`** | `ENTITY` | `PositiveFeature` | **Presence Binary Sensor Core Contract** | `binary_sensor.<room>_presence` reports `is_on` (`occupied.*` or `override`) and exposes `occupancy_state`, `is_cooling_down`, `cooling_remaining_sec`, `state_reason`, `verified_by`, and `transition_history`. | `tests/integration/test_presence_designer_entities.py` |
| **`ENTITY-02`** | `ENTITY` | `PositiveFeature` | **Presence Binary Sensor HMM & Spatial/Causal Attributes** | Exposes HMM fast-correction attributes (`entry_confirmed`, `fast_correction_clear`, `recommended_off_delay_sec`) and spatial/causal attributes (`human_present`, `pet_present`, `occupant_type`, `inferred_subregion`, `manual_intent`, `manual_off_suppressed`). | `tests/integration/test_presence_designer_entities.py`, `tests/engine/test_hmm_requirements.py`, `tests/engine/test_causal_context_and_people_pet.py` |
| **`ENTITY-03`** | `ENTITY` | `PositiveFeature` | **Companion Controls & Diagnostic Sensors** | Exposes `VerifyPresenceButton`, `PresenceOverrideSwitch`, `OccupancyProbabilitySensor`, `RoomOccupantSensor`, and `HouseHeadcountSensor` with accurate state and attributes. | `tests/integration/test_presence_designer_entities.py`, `tests/spatial/test_house_perimeter_and_headcount.py` |
| **`ENTITY-04`** | `ENTITY` | `PositiveFeature` | **Integration Services & Lifecycle** | Registers and executes `verify_presence`, `force_refresh`, `explain_presence`, `translate_config`, `set_house_occupant_count`, and `set_proxy_calibration`, and cleanly unloads entries. | `tests/integration/test_presence_designer_entities.py`, `tests/test_proxy_calibration.py`, `tests/integration/test_presence_designer_bayesian_and_translation.py` |
| **`STORE-01`** | `STORE` | `PositiveFeature` | **Room Config Persistence, Revisions & Rollback** | `PDDStore` persists room configs, tracks bounded revision history (max 18), supports rollback with bounds checking, and normalizes global settings. | `tests/integration/test_store.py` |
| **`STORE-02`** | `STORE` | `PositiveFeature` | **Config Flow & Options Flow Validation** | `PresenceDetectionDesignerConfigFlow` and `PresenceDetectionDesignerOptionsFlow` validate room names, unique IDs, and schema options cleanly. | `tests/integration/test_presence_designer_config_flow.py` |

### Diagnostics, Replay, Notifications, MCP & UI (`DIAG`, `REPLAY`, `NOTIFY`, `MCP`, `UI`)

| Requirement ID | Category | Type | Summary | Acceptance Criteria | Automated Test Proof |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`DIAG-01`** | `DIAG` | `PositiveFeature` | **Timeline Reconstruction & A/B Comparison** | Reconstructs house timelines from HA entity histories and component logs, supporting A/B comparison and conservation pruning. | `tests/spatial/test_spatial_inference.py`, `tests/integration/test_views.py` |
| **`DIAG-02`** | `DIAG` | `PositiveFeature` | **Statistics & Replay Analytics Views** | `PDDStatisticsView` and `PDDReplayView` compute state durations, transition counts, and replay comparisons from timeline buffers with input validation. | `tests/integration/test_replay_and_statistics.py` |
| **`DIAG-03`** | `DIAG` | `PositiveFeature` | **CV Camera Horizon & Entryway Alignment** | `camera_alignment_cv.py` estimates camera horizon/pitch, detects vertical openings, and matches floorplan entryways to recommend heading adjustments. | `tests/spatial/test_camera_alignment_cv.py`, `tests/integration/test_views.py` |
| **`REPLAY-01`** | `REPLAY` | `PositiveFeature` | **Deterministic Replay Engine** | Replaying historical or synthetic sensor timelines through `RoomPresenceStateMachine` produces deterministic state durations and transition counts. | `tests/integration/test_replay_and_statistics.py` |
| **`REPLAY-02`** | `REPLAY` | `PositiveFeature` | **E2E Multi-Room Scenario & HA Playback Harness** | `VirtualHAHarness`, `scenario_runner`, `ha_playback`, and `scripts/replay_scenario.py` execute multi-room coordinators with disturbance injection and 6-part diagnostics. | `tests/engine/test_e2e_harness.py` |
| **`REPLAY-03`** | `REPLAY` | `PositiveFeature` | **Golden Ground-Truth Presence Simulation Suite** | Layered + fuzzed golden scenarios evaluate room presence accuracy against ground-truth timelines via `scorecard.py`. | `tests/golden/test_golden_suite.py` |
| **`NOTIFY-01`** | `NOTIFY` | `PositiveFeature` | **Notification Driver Attribution & Debounce** | Resolves transition drivers (`sensor`, `negative_space`, `sustaining`, `clear`), formats minimal/full messages, debounces repeats, and dispatches HA/Slack notifications. | `tests/integration/test_notifications.py`, `tests/integration/test_presence_designer_coordinator_notifications.py` |
| **`MCP-01`** | `MCP` | `PositiveFeature` | **Shared Service Layer & REST Parity** | `pdd_service_read.py` and `pdd_service_control.py` back both `/api/presence_detection_designer/mcp` and `/api/presence_detection_designer/diagnostics` with identical payloads. | `tests/api/test_mcp_and_service.py` |
| **`MCP-02`** | `MCP` | `PositiveFeature` | **Native Streamable HTTP MCP Endpoint** | `/api/presence_detection_designer/mcp` (`requires_auth=True`) implements MCP JSON-RPC 2.0 (`initialize`, `ping`, `tools/list`, `tools/call`, error codes) with zero external pip dependencies. | `tests/api/test_mcp_and_service.py` |
| **`MCP-03`** | `MCP` | `FailClosedGuardrail` | **Read-Only Diagnostics Safety** | Read-only diagnostic MCP/REST endpoints never mutate `ResidentPresenceResolver` auto-Guest Mode timers (`update_auto_guest=False`) or room state machines. | `tests/api/test_mcp_and_service.py` |
| **`MCP-04`** | `MCP` | `PositiveFeature` | **MCP Tool Usage Telemetry** | Every MCP `tools/call` records call count, error count, duration, and bounded recent-call history persisted in `.storage` and readable via `pdd_get_mcp_telemetry` and `/diagnostics`. | `tests/api/test_mcp_and_service.py` |
| **`UI-01`** | `UI` | `PositiveFeature` | **State Graph & Transition History API** | `/api/presence_detection_designer/state_graph` and transition-history endpoints expose Mermaid diagrams, `human_exclusive` sensor labels, and guard audit feeds. | `tests/integration/test_views.py` |
| **`UI-02`** | `UI` | `PositiveFeature` | **REST Config, Overview & Action Views** | `PDDOverviewView`, `PDDRoomConfigView`, `PDDRoomRollbackView`, `PDDRoomActionView`, `PDDGlobalSettingsView`, and `PDDTranslateView` handle valid and invalid requests safely. | `tests/integration/test_views.py` |
| **`UI-03`** | `UI` | `PositiveFeature` | **Frontend Panel, Blueprints & Lovelace Card** | `panel.js`, `pdd-presence-card.js`, and HA blueprints render floorplans, state charts, and occupancy attributes without legacy `box_state` coupling. | `tests/integration/test_views.py`, `tests/test_lovelace_card.py` |
| **`UI-04`** | `UI` | `PositiveFeature` | **Device Model Presets Library & Floorplan Views** | Normalizes custom/builtin device presets (`floorplan_presets.py`), exposes `/device_presets` & `/floorplan` CRUD endpoints, and supports the Preset Library UI modal. | `tests/spatial/test_device_presets.py`, `tests/ui/test_preset_library_playwright.py` |
