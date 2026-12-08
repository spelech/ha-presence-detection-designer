# Architecture: Presence Detection Designer

This document defines the reworked architecture, module boundaries, `transitions` state-flow model, and bounded-liveness guarantees for **Presence Detection Designer (`ha-presence-detection-designer`)**.

---

## High-Level System Architecture

```mermaid
flowchart TD
    subgraph Sensors["Home Assistant Sensor & Topology Inputs"]
        HA["HA State Changes<br/>(Cameras, PIRs, Conditions, BLE)"]
        PERSON["Single-Owner ResidentPresenceResolver<br/>(person.*, Zones, GPS/Wi-Fi, Linked BLE -> HousePresenceContext)"]
        FP["Floorplan Geometry & Wall Raycasting<br/>(spatial_topology / spatial_room_evaluator)"]
    end

    subgraph Evidence["Evidence Normalization Layer"]
        EV["RoomEvidenceSnapshot<br/>(human_evidence, pet_only, hold_evidence, camera_confirmed)"]
    end

    subgraph Core["transitions State Machine Engine (Per Room)"]
        SM["RoomPresenceStateMachine<br/>(HierarchicalGraphMachine)"]
        Timer["Entry/Exit Timer & Virtual Clock"]
        Audit["Transition Audit Ring Buffer"]
        Mermaid["Live Mermaid Diagram Exporter"]
    end

    subgraph Outputs["Home Assistant & Observability Outputs"]
        BS["binary_sensor.<room>_presence<br/>(+ automation attributes)"]
        API["HTTP Views (/state_graph, /overview)"]
        UI["panel.js Live State Diagram & Audit Feed"]
        Slack["Slack Transition Cards"]
    end

    HA --> FP
    HA --> EV
    FP --> EV
    EV --> SM
    SM --> Timer
    SM --> Audit
    SM --> Mermaid
    SM --> BS
    Audit --> API
    Mermaid --> API
    API --> UI
    SM --> Slack
```

---

## Room State Machine Flow (`HierarchicalGraphMachine`)

```mermaid
stateDiagram-v2
    [*] --> vacant

    vacant --> occupied_confirmed : evidence_detected [has_human_evidence]
    vacant --> override : enable_override

    state occupied {
        [*] --> confirmed
        confirmed --> holding : evidence_cleared [has_hold_evidence]
        confirmed --> cooling : evidence_cleared [no_hold_evidence]
        holding --> confirmed : evidence_detected [has_human_evidence]
        holding --> cooling : hold_cleared
        holding --> cooling : hold_timeout
        cooling --> confirmed : evidence_detected [has_human_evidence]
        cooling --> verifying : countdown_expired [llm_enabled]
        verifying --> confirmed : evidence_detected [has_human_evidence]
        verifying --> cooling : llm_person_detected
    }

    occupied_confirmed --> vacant : adjacent_handoff [can_handoff_clear]
    occupied_holding --> vacant : adjacent_handoff [can_handoff_clear]
    occupied_cooling --> vacant : adjacent_handoff [can_handoff_clear]
    occupied_cooling --> vacant : countdown_expired [not llm_enabled]
    occupied_verifying --> vacant : llm_room_empty
    occupied_verifying --> vacant : verify_timeout

    occupied --> override : enable_override
    occupied --> vacant : force_clear

    override --> occupied_confirmed : disable_override [has_human_evidence]
    override --> vacant : disable_override [no_human_evidence]
```

## Coupled Continuous-Time Log-Odds HMM (`HouseHMMEngine` — Production Engine)

All rooms mapped on the floorplan are governed by `engine/hmm_engine.py` (`HouseHMMEngine`) and `engine/hmm_topology.py` (`HouseTopologyModel`), synchronized into each room's `RoomPresenceStateMachine` via `apply_hmm_belief_to_machine()`:

- **Sensor Tiering (`HMM-01`)**: `HouseTopologyModel` filters slow/battery camera PIRs (`BATTERY_CAMERA_PIR_ENTITIES`, `cooldown_sec > 60`) out of primary `room_fast_pirs` so they remain supporting-only and never inflate `room_spillover_exposure` or `recommended_lighting_threshold`.
- **Bounded Vacant Floor & Fast Primary PIR Entry (`HMM-02`)**: EKF negative drift on a vacant room floors at `_L_PRIOR` (`-2.44`), and fresh primary PIR rises evaluate from at least `_L_PRIOR` so open-plan camera rooms (`Kitchen`, `Family Room`, etc.) enter promptly without waiting for Frigate/BLE.
- **Topology-Aware Spillover (`HMM-03`)**: Open-plan rooms skip `TRANSIT_ROOM` spillover chaining and inflated lighting thresholds; dead-end non-camera rooms with doorway bleed (`Guest Room`) suppress neighbor/scarcity boosts during a recent hallway walk-by.
- **Automation-Actuated Sustaining Loop Guard (`HMM-04`)**: Sustaining conditions on automation-latched actuators (`RoomActuationTracker.is_entity_auto_latched`) are ignored in HMM hold evaluation.
- **Tentative Entry & Fast Self-Correction (`HMM-05`)**: Tracks `entry_confirmed` per occupied session; unconfirmed single-PIR entries drain rapidly when contradicted by a clear camera or adjacent-room primary activity, exposing `entry_confirmed`, `fast_correction_clear`, and `recommended_off_delay_sec` for ~25s lighting auto-off.
- **Tier-2 Edge Vision & Normalized Thresholds (`HMM-06`)**: Normalizes probability/EKF thresholds to clean semantic bands (`60%` enter / `50%` clear; EKF `20%` weak / `50%` confirmed / `70%` locked; lighting/confidence `60%` / `70%` / `80%`) and adds Tier-2 whole-frame edge vision (Tapo/ONVIF) for spillover-safe PIR corroboration and accelerated Tier-3 VLM disagreement escalation.

### 1 Hz Coupled HMM Tick & Vision Tiers (`HMM-01`..`HMM-06`)

```mermaid
flowchart TD
    subgraph In["Inputs & Sensor Tiering (HMM-01 / HMM-06)"]
        FP["Floorplan & sensor_reliability.py"]
        FAST["Primary Fast PIRs<br/>(<=60s cooldown)"]
        SUPP["Supporting-Only PIRs<br/>(Ring Cam PIR, Ecobee, >60s)"]
        CAM1["Tier-1 Interior Vision<br/>(Frigate person subzones)"]
        CAM2["Tier-2 Edge Vision<br/>(Tapo on-camera person/motion)"]
        EKF["2D+Floor EKF<br/>(20% weak / 50% conf / 70% lock)"]
        SUST["Sustaining Conditions<br/>(TV, Manual Lights, UPS)"]
        AUTO["RoomActuationTracker<br/>(automated_entities_on)"]
    end

    FP --> FAST
    FP --> SUPP
    SUPP -->|"Excluded from fast_pirs<br/>& spillover_exposure"| S_IGN["Cannot solo-trigger<br/>or inflate thresholds"]

    subgraph Tier2["Tier-2 Edge Vision Gate (HMM-06)"]
        CAM2 --> T2_SP{"Camera spills_into<br/>neighbor?"}
        T2_SP -->|"No spill"| T2_OK["Corroborates PIR &<br/>adds +0.50*cam_llr"]
        T2_SP -->|"Spills"| T2_COR{"Occupied OR PIR<br/>OR EKF >= 20%?"}
        T2_COR -->|"Yes"| T2_OK
        T2_COR -->|"No"| T2_BLK["Block solo cross-room<br/>trigger"]
    end

    subgraph Guard4["Sustaining Loop Guard (HMM-04)"]
        SUST --> G4{"In automated_entities_on?"}
        AUTO --> G4
        G4 -->|"Yes (Automation)"| G4_SKIP["Ignore condition<br/>(breaks light loop)"]
        G4 -->|"No (Manual/Voice)"| G4_OK["sustained_room = True<br/>(0.03x hazard)"]
    end

    subgraph PIR["Fast PIR Gate & Topology Spillover (HMM-02 / HMM-03)"]
        FAST --> P_PET{"Pet active &<br/>not pet-immune?"}
        P_PET -->|"Yes"| P_DROP["Skip PIR"]
        P_PET -->|"No"| P_COR{"Corroborated?<br/>(occ/T1/T2/nb/EKF>=20%/door)"}
        P_COR -->|"No"| P_DROP
        P_COR -->|"Yes"| P_TOP{"Room Topology"}
        P_TOP -->|"Dead-end non-cam +<br/>connected TRANSIT active<br/>+ EKF < 50%"| P_WB["Walk-by Guard<br/>atten = 0.35<br/>(no entry/scarcity boost)"]
        P_TOP -->|"Open-plan main room<br/>(Kitchen/Family/etc.)"| P_OP["Direct spill only<br/>(no TRANSIT chain)<br/>lift >= _L_PRIOR + 1.55"]
        P_TOP -->|"Other limited-sensor<br/>(e.g. Laundry/Bath)"| P_LS["Standard spill<br/>lift >= _L_PRIOR + 1.75x"]
    end

    CAM1 -->|"Fresh person<br/>+cam_llr"| LOG["Per-Room Log-Odds L_r(t)"]
    T2_OK --> LOG
    P_WB --> LOG
    P_OP --> LOG
    P_LS --> LOG
    G4_OK --> LOG

    subgraph Decay["Decay, EKF Floor, Self-Correction & VLM (HMM-02 / 05 / 06)"]
        EKF --> E_CHK{"Vacant &<br/>EKF < 0?"}
        E_CHK -->|"Yes"| E_FLR["Floor at _L_PRIOR (-2.44)"]
        E_CHK -->|"No"| E_DRF["Continuous EKF drift"]
        LOG --> H_DEC["Hazard Decay + Clear-Cam + Handoff"]
        E_FLR --> H_DEC
        E_DRF --> H_DEC
        H_DEC --> U_CHK{"Occupied &<br/>unconfirmed >= 4s?"}
        U_CHK -->|"Cam clear OR<br/>neighbor primary"| U_DRN["Fast Self-Correction<br/>Drain (-0.45/s)"]
        U_CHK -->|"No"| HYST["Schmitt Hysteresis<br/>Enter >= 60% / Clear <= 50%"]
        U_DRN --> HYST
        HYST --> VLM{"T2 active & T1 clear<br/>in [20%, 80%)?"}
        VLM -->|"Yes (2x dwell)"| VLM_ON["Tier-3 VLM Escalation<br/>(tier2_disagrees_with_frigate)"]
    end
```

- Interactive Studio: [LAN](http://preview.lan/m-pdd-hmm-tick/) | [Remote](https://preview.wileyriley.com/m-pdd-hmm-tick/) | [mermaid.live](https://mermaid.live/edit#pako:eNp9V21P20gQ_iurSIeSI05CIPRUARUlCUQEEsWGCjUna2NvkhX2rrW7LqSl__1mdp0XB3p8aM3aM_vMM8-88KsSyZhVPpPKPJEv0ZIqQ4LuVBD40flsoWi2JAPxfVoZiCw3mhwQnwktFQk4U1wsSPXm7s5rHZEmsQ-ntWnlX2ePP_0xmPYTKVWWUAHW2lqHiiWcznjCzaqRrcoml34ARmPFU6pWpE-1IePBRJ_NVPOienZ-2tIkkjKJ5YsoX-Y_jPE6P88yqQyA80YiWe0YTxDwFU3xqE56kZwxVicX4LHs6Ory7ggcYYjeEYRvIFQI-ZFrLoVz1Vd8QQ0jGVNaCuTqpxTsvZ_22k-b9OIFK_kIaCaJFF5EU6Zo4aqZSgNflB31bvvgp909tFTir85Du_UXeWH0GdjvwGMkxRweP8FjIqPnfXYsr36uDeXCMiFFzPGygp7gsU7uqMhpQoZ8sTS6Th7GftnL5UMwAi8TKdPLyOQUzQNFo2emnBOaG5kCM3HIhAHvTIe70TART4V77I-J513YfJcOMI3uAJ_w6G1a6b1GSR6zmMyVTMkcRBFmXDngoKqMJ4n8wVTIXjOpc8WmlTfih4PrewB7RYWQhmiZSM9A3hYFVmCSi3mCaTRLxfQSRKUt0r0CwAR-nEhyjdbVj6SPybfxBO3QH_9CGDbNFqsOuTDSohAMuJ5J9WVa-b21tkZF7PfSGWFMcD66xZikUhKs4HqNciYH1hmNY00OW41O629QVZgkqoRp16tvcRQ-r0YTQDiKojzjQPJogj6tR3gEuZGLcwJie4cR7Ap3T0xv8P3hk3tZfPF1iCF8RY3arJBISa09BaKydxZJ-kg0m5xc51TFJ2VBD6XM3IsiJSfvS8Cm5PrkF3Y08qFYy0Gi4Aub7eH1yTZqUr10XlzVvsHL0L8dYCcaLIRUDMvS1ZmrkJmCitUkwRKDOpVZGeTGN6S96sqx-Sh5xNbObf61ixqQI2vknAQqZ85_q9E6fiVL-hN4qP0vh5BjbM9Fh3VaPiCBzCAnixXx11VVsNleN_nj2ruObSkah-NeAMyOmSE0MvwHK2SJ5Zcx4_E0zQUrE2yNyiIah93JyLbyZ54htNJ1uwZOUuNCvztFEX9xZMgoagZHzaDdFLMmCPniHGTcjKGL1vZQ7OvUgfj4iw3OYISVjd1wQ9ueW_iiMOoyGnuQBiJczyeHFiKoQ7AIEJNgcnnvD4KCOvvy0BbfGXZ3d-G3r0DLN5o8e7OVk7qre2OYABW0GscdF7iQkHKjVk0dURXBnCUzKbWp7VG5hTfKmPDslE5BWGRTjNVbbqIlE80-TXmyajITNWoOjM1RlyuA7zoUTLNktbl_HQ-sFVzU7HHC5wZ7STgMx5MB8HlIjhqdzp9BmSXIL-EpB4I8tzw4_6yxaJAhzUUMMX6lZllgGvqoG0NFjG3AovrzzZ86rx8VCM7_AkAf50Ixml1GNn31jQxH17ipwFCwChhK2DiwAQ9DVd1h2vZEWyBg4I4wkfsnLujdk6FfPrHFvz3aq-Yui-gKE4L_161w7LpQh5UtmXtYHJAoHFoH5HF4t1PUrQ7-c_pu57BX9cKrm1sQ-SONqDBFQTtVtsqVbL8sV0gv7A8n6xWQULOlv-q1Gyd7_XnXgSvCHhRh34476M8il7m2uGIF2SyZAiEW7U3Y7V2BwY1tf44TSPVVwqjycPU7JDegDTmf790MOLcOdl8AgI9e2F_ti4eCoM30dBTlAtcxrlI4Ad2d6DJZDzuxIq4IEcLgLe0EJHNbMFLxAEju1-16L6PWqKuwbqteq3HSae5tog_vmL15cutgtITaMuRmpWHLZZq7laqHOy_CPoVdsunoI2fnrg-V_AIoR8_Teo2z7DwVIwGEBtQE7c08IMGRi9XeA4C_Q0Ouk39af9XKBKFEd4Zs-5XELyxJbJnDu3B0v97Iju23PWh0Cd2OWYNLWxhzTReKwWB_4WYZzt3aXhqLlTqpwGYGXS_GP4QALjSdFDbIz2RagS7yDLDwG1wW_JWI4NzAsIWTPIvBWZfDDTQtjn__Byf5_eQ)

### Tentative Entry & Fast Self-Correction Lifecycle (`HMM-05`)

```mermaid
stateDiagram-v2
    [*] --> Vacant

    state Vacant {
        [*] --> Idle : fast_correction_clear=False<br/>recommended_off_delay_sec=None
        Idle --> FastCleared : Unconfirmed exit
        FastCleared : fast_correction_clear=True<br/>recommended_off_delay_sec=25s
    }

    Vacant --> Occupied_Tentative : Fast PIR >= 61.4%<br/>(entry_confirmed=False)
    Vacant --> Occupied_Confirmed : Camera / Door / EKF>=45%<br/>(entry_confirmed=True)

    Occupied_Tentative --> Occupied_Confirmed : Camera hit OR EKF>=45%<br/>OR 2nd PIR >=5s OR Manual Sustain
    Occupied_Tentative --> FastCleared : Clear <= 50.6%<br/>(accelerated -0.45/s drain<br/>if cam clear or adj primary)
    Occupied_Confirmed --> Idle : Clear <= 50.6%<br/>(normal room timeout)
```

- Interactive Studio: [LAN](http://preview.lan/m-pdd-hmm-life/) | [Remote](https://preview.wileyriley.com/m-pdd-hmm-life/) | [mermaid.live](https://mermaid.live/edit#pako:eNqFU1tPwjAU_isnS0zECChhPhDGC0pijJd4e3FmObZnWl1b0nVGQvjvno4pYFD30vXr6Xc5beeRsJKiAUSlR0_HCp8d6vZ7LzXA38PeI7TbI7hHgcanZonWpQ0G8yW2Xn0qC4IB5Fj6TFjnSHhlTSYKQpdMsChp-OS6I8at1mQkyczmeSapwFlWkkgurKEVbU0XeCdMOA4kJJn-zghrcuU0z-hD-dWGzbrtNm5d9Z-LXlwuORdfwZvIwculENVU8Z5bMtwO9R4SB2G4Or2GUQJHh53-Tq2wyxVuln27Xbag9Tvl-DvXAMaoySF04dhax8PJ2WSU9ONfmEOq1pfbLRb_k3lRHi6vN0V43jOyiRWXYf0cTYUF3FR8E9TfaptnUf_BMIH4oHPUZEAhqGBxzxXtg04_7pYgHfPWyyoHgRrqQwPuAMpXmDql0c1aP4RXedYu4TZFY51m-85aDV5pspVvRfsQcQs0KhlewzyN_AtpSnmSRhLdWxotQg1W3t7MjGDcc7MZqaZy9XIaePEJsakWmA)

---

## Module Boundaries (`<= 500 LOC` per module)

```text
custom_components/presence_detection_designer/
├── state_machine.py          # HierarchicalGraphMachine model, TransitionRecord, Mermaid export
├── pir_validation.py         # Separate GraphMachine PIR candidate gate (10s window, 4 corroborators)
├── sensor_reliability.py     # Cooldown-based Bayesian weighting & hardware reliability catalog
├── evidence_snapshot.py      # RoomEvidenceSnapshot normalization (spatial + triggers + optional Bayesian/conditions)
├── coordinator.py            # HA event subscriptions, timer scheduling, coordinator lifecycle
├── coordinator_dispatch.py   # Transition event bus, Slack attribution, adjacent handoff dispatch
├── binary_sensor.py          # binary_sensor.<room>_presence + automation attributes
├── spatial_topology.py       # Preserved 2D floorplan & doorway-occluded raycasting
├── spatial_room_evaluator.py # Preserved positive/negative-space & human/pet classification
├── coordinator_helpers.py    # Evidence snapshot normalization (direct vs. hold-only spatial boundaries)
├── causal_context.py         # Manual vs. auto actuator tracking strictly bounded from trigger_entities
└── static/panel.js           # Floorplan studio, live state diagram view, timeline & replay UI

tests/harness/ & scripts/
├── virtual_ha.py             # Deterministic VirtualClock + InMemoryHass wiring real coordinators & sensors
├── scenario_runner.py        # Declarative JSON/YAML multi-room scenario executor
├── ha_playback.py            # HA Recorder SQLite, History JSON, and PDD .storage playback engine
├── feedback_envelope.py      # 6-part diagnostic failure envelope & action/log taps
└── replay_scenario.py        # CLI runner for synthetic scenarios and real HA data playback
```

---

## Core Design Guarantees

1. **Bounded Liveness (`GUARD-01`)**: No state can hold occupancy indefinitely; `holding`, `cooling`, and `verifying` each arm an entry timer and cancel it on exit.
2. **Pet Exclusion (`GUARD-02`)**: Pet-only spatial detections (`pet_present=True`, `human_present=False`) set `human_evidence_active=False` and never drive `vacant -> occupied`.
3. **Decoupled Headcount (`GUARD-03`)**: Whole-house headcount tracking cannot mutate or clear room occupancy state machines.
4. **Deterministic Replay & Clock-Anchor Parity (`REPLAY-01`, `REPLAY-02`, `STATE-07`)**: The exact same `RoomPresenceStateMachine` drives live Home Assistant timers, `replay_engine.py`, and `VirtualHAHarness` via clock-anchored timestamps (`_virtual_now` + `_virtual_wall_base`) so scheduled callbacks never observe stale virtual timestamps.
5. **Strict Trigger vs. Sustaining Hold Boundary (`GUARD-06`, `GUARD-07`)**: Non-trigger sustaining actuators (`sustaining_conditions`) and hold-only spatial exclusions (`negative_space` / `blind_pocket` without `positive_drivers`) feed only `has_hold_evidence` (`occupied_holding`, bounded by `max_hold_timeout`) and cannot enter `_active_triggers` or inject manual entry pulses.
6. **Person-Coupled Trigger Gate & Machine Hold Contradiction (`SIGNAL-01`, `SIGNAL-02`, `SIGNAL-03`)**: `build_coordinator_evidence_snapshot()` requires an active `is_human_exclusive_initiator` (Vision, Validated PIR, BLE proximity) before a `vacant` room can enter `occupied_confirmed`. Non-human-exclusive signals (UPS watts, `light`/`switch`/`fan`, `media_player`, `dhumidity`, contacts) are demoted to `supporting` (`weight=0.35`, `is_human_exclusive=False`) and UPS wattage cannot pin `resident_a_pinned_rooms` or override contradictory primary resident BLE telemetry during `occupied_holding`.
7. **Score/Hold-Only Bayesian & Asymmetric Negative Evidence (`BAYES-01`..`BAYES-04`)**: `RoomEvidenceSnapshot.human_evidence_active` excludes `bayesian_occupied`, limiting Bayesian fusion to confidence scoring and bounded `occupied_holding`. `build_effective_observations()` respects explicit observation lists without silent clutter injection, `temper_observation_dict_reliability()` + `resolve_observation_weights()` prevent double-tempering and repair `< 0.50` supporting floors, and `apply_contextual_bayesian_penalties()` keeps camera/PIR `off` neutral while allowing negative BLE likelihood only when the destination room is physically corroborated.
8. **Single-Owner Resident & Location Resolution (`PERSON-01`..`PERSON-03`, `GUARD-01`)**: `spatial/resident_presence.py` (`ResidentPresenceResolver`) is the sole owner of cross-domain person/zone/tracker resolution, emitting an immutable `HousePresenceContext` per tick. Away residents immediately invalidate linked BLE/EKF tracks (`ble_eligible=False`), secondary vehicle trackers only corroborate and never solo-override a `home` resident away, corroborated away-house activity can automatically enter `guest` mode (`auto_guest_active`), and EKF/HMM tracks enforce bounded liveness (`max_unseen_ble_sec`, `active_proxy_count > 0`, `max_ekf_hold_sec`).
9. **Shared Service Layer, Native MCP & Usage Telemetry (`MCP-01`..`MCP-04`)**: `api/pdd_service_read.py` and `api/pdd_service_control.py` provide a single shared service layer backing both `/api/presence_detection_designer/diagnostics` (REST) and `/api/presence_detection_designer/mcp` (authenticated Streamable HTTP MCP JSON-RPC 2.0), with read-only safety (`update_auto_guest=False`) and persisted per-tool usage telemetry in `api/mcp_telemetry.py`.

---

## Debugging & Architecture Rule (PDD & Automations)

When investigating inconsistent presence or lighting behavior:

1. **Root-Cause at Implementation, Fix at Architecture**: Trace every room-level symptom down to the underlying sensor physics, HMM/EKF code path, or blueprint logic. Never stop at a per-room band-aid.
2. **Challenge Existing Assumptions & Requirements**: Before patching, ask *why* the software or automation architecture allowed the failure (e.g., trusting a noisy edge sensor over Frigate, hardcoded room roles, uncalibrated illuminance floors, silent automation drift). Establish new requirements and update `REQUIREMENTS.md` / `ARCHITECTURE.md` when assumptions prove false.
3. **Systemic Fix First, Room Tuning Second**: Fix the PDD engine or shared blueprint behavior first with regression tests, then apply minimal room-specific tuning (Frigate zone masks, physical sensor placement, room role/thresholds).
4. **Verify Against Live Telemetry**: Validate both the diagnosis and the fix using Home Assistant history, PDD live diagnostics, and timeline transitions—never guesswork.

