"""Tests for single-owner ResidentPresenceResolver (`PERSON-01`..`PERSON-03`) & EKF/HMM liveness (`GUARD-01`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from custom_components.presence_detection_designer.engine.hmm_engine import HouseHMMEngine
from custom_components.presence_detection_designer.engine.hmm_topology import (
    HouseTopologyModel,
    extract_ekf_room_probs,
)
from custom_components.presence_detection_designer.spatial.ble_ekf_core import BLEKalmanTracker
from custom_components.presence_detection_designer.spatial.ble_ekf_models import (
    BLERangeMeasurement,
    KalmanConfig,
)
from custom_components.presence_detection_designer.spatial.ble_kalman_tracker import (
    HouseEKFManager,
    update_house_ekf_from_hass,
)
from custom_components.presence_detection_designer.spatial.resident_presence import (
    ResidentPresenceResolver,
)
from custom_components.presence_detection_designer.spatial.spatial_topology import (
    get_default_floorplan,
)


@dataclass
class _FakeState:
    entity_id: str
    state: str
    attributes: dict[str, Any] = field(default_factory=dict)


class _FakeStates:
    def __init__(self, states: list[_FakeState]) -> None:
        self._states = {s.entity_id: s for s in states}

    def get(self, entity_id: str) -> _FakeState | None:
        return self._states.get(entity_id)

    def async_all(self, domain: str | None = None) -> list[_FakeState]:
        if not domain:
            return list(self._states.values())
        prefix = f"{domain}."
        return [s for eid, s in self._states.items() if eid.startswith(prefix)]


class _FakeHass:
    def __init__(self, states: list[_FakeState]) -> None:
        self.states = _FakeStates(states)


@pytest.mark.requirement("PERSON-01", category="PERSON", req_type="PositiveFeature")
def test_person_01_auto_discovery_skips_trackerless_accounts():
    """PERSON-01: Auto-discover person.* with device_trackers; skip service/trackerless accounts."""
    hass = _FakeHass(
        [
            _FakeState("person.automations", "unknown", {}),
            _FakeState("person.google_assistant", "unknown", {}),
            _FakeState("person.guest", "unknown", {}),
            _FakeState("person.laura", "unknown", {}),
            _FakeState(
                "person.steve",
                "home",
                {
                    "friendly_name": "Steve",
                    "device_trackers": [
                        "device_tracker.steve_s_phone",
                        "device_tracker.private_ble_device_cde674",
                    ],
                },
            ),
            _FakeState("device_tracker.steve_s_phone", "home", {"source_type": "gps"}),
            _FakeState(
                "device_tracker.private_ble_device_cde674",
                "home",
                {"source_type": "bluetooth_le"},
            ),
        ]
    )
    resolver = ResidentPresenceResolver()
    ctx = resolver.evaluate(hass, {}, now_ts=1000.0)

    assert list(ctx.residents.keys()) == ["person.steve"]
    steve = ctx.residents["person.steve"]
    assert steve.status == "home"
    assert steve.ble_eligible is True
    assert steve.linked_ble_trackers == ("device_tracker.private_ble_device_cde674",)
    assert ctx.any_resident_home is True
    assert ctx.all_residents_away is False
    assert ctx.house_mode == "resident_home"


@pytest.mark.requirement("PERSON-02", category="PERSON", req_type="FailClosedGuardrail")
def test_person_02_named_zone_invalidates_ble_and_resets_ekf():
    """PERSON-02: Named zone ('McMaster-Carr') sets ble_eligible=False and resets EKF track."""
    fp = get_default_floorplan()
    hass = _FakeHass(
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
            _FakeState("binary_sensor.master_bed_person_occupancy", "on", {}),
        ]
    )
    resolver = ResidentPresenceResolver()
    ctx = resolver.evaluate(hass, {}, now_ts=2000.0)

    assert ctx.all_residents_away is True
    assert ctx.residents["person.steve"].status == "away_zone"
    assert ctx.residents["person.steve"].zone == "McMaster-Carr"
    eligible, _ = ctx.is_ble_tracker_eligible("device_tracker.private_ble_device_cde674")
    assert eligible is False

    # Seed an initialized EKF track in Master Bedroom, then update with away house_context
    mgr = HouseEKFManager()
    tr = mgr.get_tracker("device_tracker.private_ble_device_cde674")
    tr._init_from_xy(300.0, 200.0, "upstairs", sigma_ft=2.0, now_ts=1990.0)
    assert tr.initialized is True

    tracks = update_house_ekf_from_hass(
        mgr,
        hass,
        fp,
        None,
        now_ts=2000.0,
        tracker_entities=["device_tracker.private_ble_device_cde674"],
        ble_ranges_provider=lambda _eid, _fp, _ts: [],
        house_context=ctx,
    )
    # Track is immediately reset and camera on master bed cannot re-initialize it
    assert tr.initialized is False
    assert tracks == {}


@pytest.mark.requirement("PERSON-03", category="PERSON", req_type="FailClosedGuardrail")
def test_person_02_car_in_for_service_never_overrides_home_resident():
    """PERSON-02: Secondary car tracker away while phone is home keeps resident home & eligible."""
    hass = _FakeHass(
        [
            _FakeState(
                "person.steve",
                "home",
                {
                    "friendly_name": "Steve",
                    "device_trackers": [
                        "device_tracker.steve_s_phone",
                        "device_tracker.private_ble_device_cde674",
                    ],
                },
            ),
            _FakeState("device_tracker.steve_s_phone", "home", {"source_type": "gps"}),
            _FakeState(
                "device_tracker.current_location_es300h",
                "Lexus Service",
                {"source_type": "gps"},
            ),
        ]
    )
    gs = {
        "resident_profiles": {
            "person.steve": {
                "secondary_trackers": ["device_tracker.current_location_es300h"],
            }
        }
    }
    resolver = ResidentPresenceResolver()
    ctx = resolver.evaluate(hass, gs, now_ts=1000.0)

    steve = ctx.residents["person.steve"]
    assert steve.status == "home"
    assert steve.ble_eligible is True
    assert ctx.any_resident_home is True
    assert ctx.all_residents_away is False


def test_person_02_secondary_car_corroborates_when_phone_unknown():
    """PERSON-02: When person & phone are unknown, secondary car at work corroborates away."""
    hass = _FakeHass(
        [
            _FakeState(
                "person.steve",
                "unknown",
                {
                    "friendly_name": "Steve",
                    "device_trackers": [
                        "device_tracker.steve_s_phone",
                        "device_tracker.private_ble_device_cde674",
                    ],
                },
            ),
            _FakeState("device_tracker.steve_s_phone", "unknown", {"source_type": "gps"}),
            _FakeState(
                "device_tracker.current_location_es300h",
                "McMaster-Carr",
                {"source_type": "gps"},
            ),
        ]
    )
    gs = {
        "resident_profiles": {
            "person.steve": {
                "secondary_trackers": ["device_tracker.current_location_es300h"],
            }
        }
    }
    resolver = ResidentPresenceResolver()
    ctx = resolver.evaluate(hass, gs, now_ts=1000.0)

    steve = ctx.residents["person.steve"]
    assert steve.status == "away_corroborated"
    assert steve.zone == "McMaster-Carr"
    assert steve.ble_eligible is False


@pytest.mark.requirement("PERSON-04", category="PERSON", req_type="PositiveFeature")
def test_person_03_auto_guest_mode_babysitter_vs_brief_blip():
    """PERSON-03: Ignores 15s single-camera blip, activates on babysitter activity, clears cleanly."""
    hass = _FakeHass(
        [
            _FakeState(
                "person.steve",
                "McMaster-Carr",
                {"device_trackers": ["device_tracker.steve_s_phone"]},
            ),
        ]
    )
    resolver = ResidentPresenceResolver(
        camera_sustain_sec=30.0,
        multi_room_window_sec=300.0,
        vacant_clear_sec=180.0,
    )

    # 1) Brief 15s bed camera false positive -> does NOT enter auto-Guest Mode
    ctx = resolver.evaluate(
        hass,
        {},
        now_ts=1000.0,
        occupied_rooms=["Master Bedroom"],
        camera_confirmed_rooms=["Master Bedroom"],
    )
    assert ctx.auto_guest_active is False
    assert ctx.house_mode == "vacant"

    ctx = resolver.evaluate(
        hass,
        {},
        now_ts=1015.0,
        occupied_rooms=["Master Bedroom"],
        camera_confirmed_rooms=["Master Bedroom"],
    )
    assert ctx.auto_guest_active is False

    # Camera clears
    ctx = resolver.evaluate(hass, {}, now_ts=1020.0, occupied_rooms=[], camera_confirmed_rooms=[])
    assert ctx.auto_guest_active is False

    # 2) Babysitter arrives and moves across Family Room + Kitchen -> auto-Guest Mode activates
    ctx = resolver.evaluate(
        hass,
        {},
        now_ts=2000.0,
        occupied_rooms=["Family Room"],
        camera_confirmed_rooms=["Family Room"],
    )
    assert ctx.auto_guest_active is False
    ctx = resolver.evaluate(
        hass,
        {},
        now_ts=2035.0,
        occupied_rooms=["Family Room"],
        camera_confirmed_rooms=["Family Room"],
    )
    assert ctx.auto_guest_active is True
    assert ctx.effective_guest_mode is True
    assert ctx.house_mode == "guest"

    # 3) Babysitter leaves -> stays guest briefly, clears after 180s of vacancy
    ctx = resolver.evaluate(hass, {}, now_ts=2100.0, occupied_rooms=[], camera_confirmed_rooms=[])
    assert ctx.auto_guest_active is True
    ctx = resolver.evaluate(hass, {}, now_ts=2285.0, occupied_rooms=[], camera_confirmed_rooms=[])
    assert ctx.auto_guest_active is False
    assert ctx.house_mode == "vacant"


@pytest.mark.requirement("GUARD-08", category="GUARD", req_type="FailClosedGuardrail")
def test_guard_01_ekf_grows_sigma_and_resets_when_ble_unseen():
    """GUARD-01: 0-proxy EKF propagates covariance and auto-resets after max_unseen_ble_sec."""
    cfg = KalmanConfig(max_ble_age_sec=75.0, max_unseen_ble_sec=120.0)
    ekf = BLEKalmanTracker(cfg)

    meas = [
        BLERangeMeasurement(
            proxy_id="upstairs_proxy",
            floor="upstairs",
            x_px=250.0,
            y_px=200.0,
            distance_ft=4.0,
            age_sec=1.0,
        )
    ]
    ekf.update_ble_ranges(meas, now_ts=1000.0)
    assert ekf.initialized is True
    assert ekf.last_active_proxies == 1
    sigma0 = ekf.get_estimate().sigma_x_ft

    # No live BLE for 30s -> predict() grows sigma instead of freezing
    ekf.update_ble_ranges([], now_ts=1030.0)
    assert ekf.initialized is True
    assert ekf.last_active_proxies == 0
    assert ekf.get_estimate().sigma_x_ft > sigma0

    # Past max_unseen_ble_sec (120s) -> auto-resets cleanly
    ekf.update_ble_ranges([], now_ts=1125.0)
    assert ekf.initialized is False


def test_guard_01_hmm_ignores_zero_proxy_ekf_and_bounds_ekf_hold():
    """GUARD-01: extract_ekf_room_probs ignores active_proxy_count=0; ekf_stationary_hold expires."""
    fp = get_default_floorplan()
    topo = HouseTopologyModel(fp)

    # 0-proxy frozen track must be treated as uninitialized
    ekf_init, probs = extract_ekf_room_probs(
        topo,
        {
            "steve": {
                "floor": "upstairs",
                "sigma_x_ft": 1.9,
                "sigma_y_ft": 1.9,
                "active_proxy_count": 0,
                "room_probabilities": {"Master Bedroom": 0.958},
            }
        },
    )
    assert ekf_init is False
    assert probs["Master Bedroom"] == (0.0, 0.0)

    # Bounded ekf_stationary_hold in non-sleep room (Office) expires after max_ekf_hold_sec
    engine = HouseHMMEngine(topology=topo)
    engine.params["max_ekf_hold_sec"] = 60.0
    live_ekf_office = {
        "steve": {
            "floor": "main",
            "sigma_x_ft": 2.0,
            "sigma_y_ft": 2.0,
            "active_proxy_count": 2,
            "room_probabilities": {"Office": 0.96},
        }
    }
    office_cam = topo.room_camera_subzones["Office"][0].entity_id
    t = 1000.0
    for _ in range(3):
        t += 1.0
        engine.step(
            now_ts=t,
            state_getter=lambda eid: "on" if eid == office_cam else "off",
            ekf_tracks=live_ekf_office,
        )
    assert engine.occupied["Office"] is True

    # Advance 180s with all physical sensors off -> exceeds 60s max_ekf_hold_sec and clears
    for _ in range(180):
        t += 1.0
        engine.step(now_ts=t, state_getter=lambda _eid: "off", ekf_tracks=live_ekf_office)
    assert engine.occupied["Office"] is False


def test_regression_2026_12_03_master_bedroom_does_not_latch_while_at_work():
    """Regression: Steve at McMaster-Carr + 15s master bed camera blip clears cleanly to vacant."""
    fp = get_default_floorplan()
    topo = HouseTopologyModel(fp)
    engine = HouseHMMEngine(topology=topo)
    mgr = HouseEKFManager()
    resolver = ResidentPresenceResolver()

    # Seed EKF in Master Bedroom from earlier in the morning before Steve left
    tr = mgr.get_tracker("device_tracker.private_ble_device_cde674")
    tr._init_from_xy(300.0, 200.0, "upstairs", sigma_ft=1.9, now_ts=1000.0)

    # Steve is now at McMaster-Carr; master bed camera fires a 15s false positive
    bed_on = True
    t = 1100.0
    for sec in range(200):
        t += 1.0
        bed_on = sec < 15
        hass = _FakeHass(
            [
                _FakeState(
                    "person.steve",
                    "McMaster-Carr",
                    {
                        "device_trackers": [
                            "device_tracker.steve_s_phone",
                            "device_tracker.private_ble_device_cde674",
                        ]
                    },
                ),
                _FakeState("device_tracker.steve_s_phone", "McMaster-Carr", {"source_type": "gps"}),
                _FakeState(
                    "device_tracker.private_ble_device_cde674",
                    "not_home",
                    {"source_type": "bluetooth_le"},
                ),
                _FakeState(
                    "binary_sensor.master_bed_person_occupancy",
                    "on" if bed_on else "off",
                    {},
                ),
            ]
        )
        ctx = resolver.evaluate(
            hass,
            {},
            now_ts=t,
            occupied_rooms=[r for r, occ in engine.occupied.items() if occ],
            camera_confirmed_rooms=["Master Bedroom"] if bed_on else [],
        )
        ekf_tracks = update_house_ekf_from_hass(
            mgr,
            hass,
            fp,
            None,
            now_ts=t,
            tracker_entities=["device_tracker.private_ble_device_cde674"],
            ble_ranges_provider=lambda _eid, _fp, _ts: [],
            house_context=ctx,
        )
        engine.step(
            now_ts=t,
            state_getter=lambda eid, on=bed_on: (
                "on" if (eid == "binary_sensor.master_bed_person_occupancy" and on) else "off"
            ),
            ekf_tracks=ekf_tracks,
            guest_mode_enabled=ctx.effective_guest_mode,
        )

    assert tr.initialized is False
    assert engine.occupied["Master Bedroom"] is False
    assert resolver.last_context is not None
    assert resolver.last_context.auto_guest_active is False
    assert resolver.last_context.house_mode == "vacant"


def test_review_fixes_readonly_poll_multi_room_and_resident_return():
    """Verify read-only UI polls do not clobber auto-guest timers, multi-room triggers, and return clears."""
    away_hass = _FakeHass(
        [
            _FakeState(
                "person.steve",
                "McMaster-Carr",
                {"device_trackers": ["device_tracker.steve_s_phone"]},
            ),
        ]
    )
    resolver = ResidentPresenceResolver(
        camera_sustain_sec=30.0,
        multi_room_window_sec=300.0,
        vacant_clear_sec=180.0,
    )

    # Start camera sustain at t=1000
    ctx = resolver.evaluate(
        away_hass,
        {},
        now_ts=1000.0,
        occupied_rooms=["Family Room"],
        camera_confirmed_rooms=["Family Room"],
    )
    assert ctx.auto_guest_active is False

    # Read-only UI poll (update_auto_guest=False) with empty rooms must NOT wipe sustain timer
    poll_ctx = resolver.evaluate(away_hass, {}, now_ts=1015.0, update_auto_guest=False)
    assert poll_ctx.auto_guest_active is False

    # At t=1035, camera sustain reaches 35s -> auto-Guest Mode activates
    ctx = resolver.evaluate(
        away_hass,
        {},
        now_ts=1035.0,
        occupied_rooms=["Family Room"],
        camera_confirmed_rooms=["Family Room"],
    )
    assert ctx.auto_guest_active is True

    # Resident returns home -> auto-Guest Mode clears immediately
    home_hass = _FakeHass(
        [
            _FakeState(
                "person.steve",
                "home",
                {"device_trackers": ["device_tracker.steve_s_phone"]},
            ),
        ]
    )
    ctx = resolver.evaluate(
        home_hass,
        {},
        now_ts=1040.0,
        occupied_rooms=["Family Room"],
        camera_confirmed_rooms=["Family Room"],
    )
    assert ctx.auto_guest_active is False
    assert ctx.house_mode == "resident_home"

    # Multi-room activity (2 distinct rooms within 300s) triggers auto-Guest Mode without 30s camera sustain
    ctx = resolver.evaluate(away_hass, {}, now_ts=2000.0, occupied_rooms=["Family Room"])
    assert ctx.auto_guest_active is False
    ctx = resolver.evaluate(away_hass, {}, now_ts=2010.0, occupied_rooms=["Kitchen"])
    assert ctx.auto_guest_active is True
    assert ctx.house_mode == "guest"


def test_review_fix_ble_hub_keeps_fresh_rpa_when_stale_mac_seen_first():
    """Critical #3: Stale rotated RPA MAC (>75s) must not block a fresh MAC on the same proxy."""
    from types import SimpleNamespace

    from custom_components.presence_detection_designer.spatial.ble_scanner_hub import (
        NativeBLEScannerHub,
    )

    fp = {
        "ble_proxies": [
            {
                "id": "upstairs_proxy",
                "name": "Upstairs Proxy",
                "scanner_source": "AA:BB:CC:DD:EE:01",
                "floor": "upstairs",
                "x": 200.0,
                "y": 150.0,
            }
        ]
    }
    hub = NativeBLEScannerHub()
    # Register two static MACs mapped to the same tracker ID to simulate rotated RPA order
    hub.resolver.register_static_mac("tracker_steve", "11:22:33:44:55:01")
    hub.resolver.register_static_mac("tracker_steve", "11:22:33:44:55:02")

    scanner = SimpleNamespace(
        source="AA:BB:CC:DD:EE:01",
        name="Upstairs Proxy",
        discovered_devices_and_advertisement_data={
            # Stale MAC iterated FIRST (120s old > 75s)
            "11:22:33:44:55:01": (
                SimpleNamespace(address="11:22:33:44:55:01"),
                SimpleNamespace(rssi=-65, manufacturer_data={}),
            ),
            # Fresh MAC iterated SECOND (2s old <= 75s)
            "11:22:33:44:55:02": (
                SimpleNamespace(address="11:22:33:44:55:02"),
                SimpleNamespace(rssi=-60, manufacturer_data={}),
            ),
        },
        discovered_device_timestamps={
            "11:22:33:44:55:01": 880.0,
            "11:22:33:44:55:02": 998.0,
        },
    )

    _active, ranges_by_tracker = hub.collect_proxy_ranges(
        None,
        fp,
        now_ts=1000.0,
        tracker_specs=["tracker_steve"],
        scanners_override=[scanner],
        now_mono_override=1000.0,
        max_ble_age_sec=75.0,
    )
    assert len(ranges_by_tracker["tracker_steve"]) == 1
    assert ranges_by_tracker["tracker_steve"][0].age_sec == 2.0


def test_review_fix_perimeter_reconciliation_exits_auto_guest_on_resident_return():
    """Critical #2: Perimeter mode transitions guest -> occupied when resident returns home."""
    from unittest.mock import MagicMock

    from custom_components.presence_detection_designer.const import DATA_STORE, DOMAIN
    from custom_components.presence_detection_designer.spatial.house_perimeter import (
        HousePerimeterTracker,
    )

    resolver = ResidentPresenceResolver()
    store = MagicMock()
    store.global_settings = {"guest_mode_enabled": False, "stale_count_timeout": 900}
    store.resident_resolver = resolver
    store.ekf_manager = HouseEKFManager()

    away_hass = MagicMock()
    away_hass.data = {DOMAIN: {DATA_STORE: store}}
    away_hass.states = _FakeStates(
        [
            _FakeState(
                "person.steve",
                "McMaster-Carr",
                {"device_trackers": ["device_tracker.steve_s_phone"]},
            )
        ]
    )
    # Trigger auto-Guest Mode via 2 rooms
    resolver.evaluate(
        away_hass, store.global_settings, now_ts=1000.0, occupied_rooms=["Family Room"]
    )
    resolver.evaluate(away_hass, store.global_settings, now_ts=1005.0, occupied_rooms=["Kitchen"])
    assert resolver.last_context is not None and resolver.last_context.auto_guest_active is True

    tracker = HousePerimeterTracker(away_hass)
    tracker.reconcile_headcount(now_ts=1006.0, occupied_room_names=["Kitchen"], force=True)
    assert tracker.state.mode == "guest"

    # Now Steve returns home -> auto_guest_active clears -> perimeter mode must return to "occupied"
    away_hass.states = _FakeStates(
        [
            _FakeState(
                "person.steve",
                "home",
                {"device_trackers": ["device_tracker.steve_s_phone"]},
            )
        ]
    )
    resolver.evaluate(away_hass, store.global_settings, now_ts=1100.0, occupied_rooms=["Kitchen"])
    assert resolver.last_context.auto_guest_active is False

    tracker.reconcile_headcount(now_ts=1101.0, occupied_room_names=["Kitchen"], force=True)
    assert tracker.state.mode == "occupied"
    assert tracker.state.count == 1
