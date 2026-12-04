"""Unit tests for self-calibrating proxy-to-proxy RF fingerprinting."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.presence_detection_designer.spatial.ble_ekf_models import (
    BLERangeMeasurement,
)
from custom_components.presence_detection_designer.spatial.ble_fingerprint import (
    ProxyAnchor,
    ProxyRFFingerprinter,
)
from custom_components.presence_detection_designer.spatial.ble_kalman_tracker import (
    HouseEKFManager,
)
from custom_components.presence_detection_designer.spatial.ble_scanner_hub import (
    NativeBLEScannerHub,
)
from custom_components.presence_detection_designer.spatial.spatial_topology import (
    get_default_floorplan,
)

pytestmark = pytest.mark.requirement("BLE-03", category="BLE", req_type="PositiveFeature")


def test_rf_fingerprint_cancels_wall_attenuation_and_selects_correct_floor():
    """Mutual proxy RSSI cancels heavy wall/slab attenuation without a path-loss model."""
    fp = ProxyRFFingerprinter()
    anchors = {
        "px_living": ProxyAnchor("px_living", "main", 180.0, 380.0),
        "px_kitchen": ProxyAnchor("px_kitchen", "main", 520.0, 180.0),
        "px_master": ProxyAnchor("px_master", "upstairs", 180.0, 220.0),
    }

    # Learn mutual proxy RSSI: living <-> kitchen has a wall (-74 dBm),
    # living <-> master has a floor slab (-86 dBm), kitchen <-> master (-90 dBm)
    for t in range(100, 105):
        fp.observe_proxy_pair("px_living", "px_kitchen", -74.0, float(t))
        fp.observe_proxy_pair("px_kitchen", "px_living", -74.0, float(t))
        fp.observe_proxy_pair("px_living", "px_master", -86.0, float(t))
        fp.observe_proxy_pair("px_master", "px_living", -86.0, float(t))
        fp.observe_proxy_pair("px_kitchen", "px_master", -90.0, float(t))
        fp.observe_proxy_pair("px_master", "px_kitchen", -90.0, float(t))

    # Phone standing at an intermediate point between px_living and px_kitchen:
    # attenuated at both main-floor proxies (-67, -68), heavily attenuated at upstairs (-88)
    meas = [
        BLERangeMeasurement("px_kitchen", "main", 520.0, 180.0, 10.0, age_sec=1.0, rssi=-67.0),
        BLERangeMeasurement("px_living", "main", 180.0, 380.0, 12.0, age_sec=1.0, rssi=-68.0),
        BLERangeMeasurement("px_master", "upstairs", 180.0, 220.0, 32.0, age_sec=1.0, rssi=-88.0),
    ]
    fix = fp.estimate(meas, anchors, now_mono=105.0)
    assert fix is not None
    assert fix.floor == "main"
    assert fix.floor_scores["main"] > fix.floor_scores["upstairs"]
    # Intermediate fix should lie between px_living (180, 380) and px_kitchen (520, 180)
    assert 180.0 <= fix.x_px <= 520.0
    assert 180.0 <= fix.y_px <= 380.0

    # Stale BLE measurement boundary: age_sec == 45.0 accepted, 45.1 rejected
    meas_at_limit = [
        BLERangeMeasurement("px_kitchen", "main", 520.0, 180.0, 10.0, age_sec=45.0, rssi=-67.0),
    ]
    assert fp.estimate(meas_at_limit, anchors, now_mono=105.0) is not None
    meas_expired = [
        BLERangeMeasurement("px_kitchen", "main", 520.0, 180.0, 10.0, age_sec=45.1, rssi=-67.0),
    ]
    assert fp.estimate(meas_expired, anchors, now_mono=105.0) is None


def test_rf_fingerprint_median_rejects_single_spike_and_expires_stale_pairs():
    """Rolling median ignores isolated RSSI spikes and drops expired proxy pairs at max_age_sec boundary."""
    fp = ProxyRFFingerprinter(max_age_sec=60.0)
    anchors = {
        "px_a": ProxyAnchor("px_a", "main", 100.0, 100.0),
        "px_b": ProxyAnchor("px_b", "main", 400.0, 100.0),
    }
    for rssi in (-70.0, -71.0, -69.0, -70.0, -30.0):  # single -30 dBm outlier spike
        fp.observe_proxy_pair("px_a", "px_b", rssi, 200.0)

    refs = fp.build_reference_vectors(anchors, now_mono=210.0)
    assert abs(refs["px_b"]["px_a"] - (-70.0)) <= 1.0

    # Exact max_age_sec boundary: 260.0 (delta == 60.0) kept; 260.1 (delta > 60.0) expired
    assert fp.build_reference_vectors(anchors, now_mono=260.0) != {}
    assert fp.build_reference_vectors(anchors, now_mono=260.1) == {}


def test_native_ble_hub_learns_proxy_pairs_and_fuses_fingerprint_into_ekf():
    """NativeBLEScannerHub learns mutual proxy RSSI in one pass and fuses fix into EKF."""
    fp = get_default_floorplan()
    hub = NativeBLEScannerHub()
    mgr = HouseEKFManager()

    # Two real floorplan proxies on main floor: nfc_livingroom & nfc_familyroom
    mac_lr = "08:3A:F2:4A:30:76"
    mac_fr = "E8:3D:C1:8B:98:5A"
    phone_mac = "11:22:33:44:55:66"

    sc_lr = SimpleNamespace(
        source=mac_lr,
        name="nfc-livingroom",
        area_name="Living Room",
        discovered_devices_and_advertisement_data={
            mac_fr: (
                SimpleNamespace(address=mac_fr),
                SimpleNamespace(rssi=-76, tx_power=None, manufacturer_data={}),
            ),
            phone_mac: (
                SimpleNamespace(address=phone_mac),
                SimpleNamespace(rssi=-50, tx_power=None, manufacturer_data={}),
            ),
        },
        discovered_device_timestamps={mac_fr: 499.0, phone_mac: 499.0},
    )
    sc_fr = SimpleNamespace(
        source=mac_fr,
        name="nfc-familyroom",
        area_name="Family Room",
        discovered_devices_and_advertisement_data={
            mac_lr: (
                SimpleNamespace(address=mac_lr),
                SimpleNamespace(rssi=-76, tx_power=None, manufacturer_data={}),
            ),
            phone_mac: (
                SimpleNamespace(address=phone_mac),
                SimpleNamespace(rssi=-77, tx_power=None, manufacturer_data={}),
            ),
        },
        discovered_device_timestamps={mac_lr: 499.0, phone_mac: 499.0},
    )

    tids, ranges_map = hub.collect_proxy_ranges(
        None,
        fp,
        now_ts=1000.0,
        tracker_specs=[f"phone=mac:{phone_mac}"],
        scanners_override=[sc_lr, sc_fr],
        now_mono_override=500.0,
    )
    assert tids == ["phone"]
    assert hub.fingerprinter.pair_count == 2
    fix = hub.get_fingerprint_fix("phone")
    assert fix is not None
    assert fix.floor == "main"
    assert fix.matched_proxies[0] == "nfc_livingroom"

    # Fuse into HouseEKFManager end-to-end
    est = mgr.update_from_observations(
        tracker_entity_id="phone",
        ble_ranges=ranges_map["phone"],
        floorplan=fp,
        now_ts=1000.0,
        fingerprint_fix=fix,
    )
    assert est.floor == "main"
    assert est.top_room == "Living Room"
    assert est.active_proxy_count == 2
