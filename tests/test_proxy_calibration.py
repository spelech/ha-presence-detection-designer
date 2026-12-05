"""Tests for BLE proxy calibration fields, enabled toggle, and set_proxy_calibration service."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.presence_detection_designer import DOMAIN, async_setup
from custom_components.presence_detection_designer.spatial.ble_scanner_hub import (
    NativeBLEScannerHub,
)
from custom_components.presence_detection_designer.store import async_get_store


def _make_scanner(source: str, name: str, ble_mac: str, rssi: float, now_mono: float) -> MagicMock:
    scanner = MagicMock()
    scanner.source = source
    scanner.name = name
    scanner.area = ""
    ble_dev = SimpleNamespace(address=ble_mac, name="TestPhone")
    adv_data = SimpleNamespace(rssi=rssi, manufacturer_data={}, tx_power=None)
    scanner.discovered_devices_and_advertisement_data = {ble_mac: (ble_dev, adv_data)}
    scanner.discovered_device_timestamps = {ble_mac: now_mono - 0.5}
    return scanner


@pytest.mark.requirement("BLE-01", category="BLE", req_type="PositiveFeature")
def test_ble_scanner_hub_skips_disabled_proxies_and_applies_rssi_offset() -> None:
    """Disabled proxies are excluded from EKF range collection while enabled proxies apply rssi_offset."""
    now_mono = 5000.0
    phone_mac = "AA:BB:CC:DD:EE:FF"
    hub = NativeBLEScannerHub()
    hass = MagicMock()
    hass.states.get.return_value = None

    floorplan = {
        "ble_proxies": [
            {
                "id": "kitchen_bt_proxy",
                "scanner_source": "08:3A:F2:6F:A9:8A",
                "floor": "main",
                "host_room": "Kitchen",
                "x": 265,
                "y": 102,
                "rssi_offset": 2.0,
                "enabled": True,
            },
            {
                "id": "family_room_speaker",
                "scanner_source": "D4:F5:47:1D:DD:B4",
                "floor": "main",
                "host_room": "Family Room",
                "x": 812,
                "y": 217,
                "rssi_offset": -6.0,
                "enabled": False,
            },
        ]
    }
    scanners = [
        _make_scanner("08:3A:F2:6F:A9:8A", "kitchen-bt-proxy", phone_mac, -65.0, now_mono),
        _make_scanner("D4:F5:47:1D:DD:B4", "Family Room Speaker", phone_mac, -58.0, now_mono),
    ]

    trackers, ranges = hub.collect_proxy_ranges(
        hass,
        floorplan,
        now_mono,
        [phone_mac],
        scanners_override=scanners,
        now_mono_override=now_mono,
    )
    assert trackers == ["ble_aabbccddeeff"]
    meas = ranges["ble_aabbccddeeff"]
    assert len(meas) == 1
    assert meas[0].proxy_id == "kitchen_bt_proxy"
    # With rssi_offset=+2.0 on -65.0 (adj -63.0 vs ref -55.0, n=3.0): 10^(8/30) m * 3.28084 ft/m ~= 6.06 ft
    assert 5.5 < meas[0].distance_ft < 6.6


@pytest.mark.requirement("ENTITY-04", category="ENTITY", req_type="PositiveFeature")
@pytest.mark.asyncio
async def test_set_proxy_calibration_service_single_and_bulk() -> None:
    """set_proxy_calibration updates single and bulk proxy fields and persists them to the floorplan."""
    registered: dict[str, object] = {}

    class _FakeServices:
        def has_service(self, domain: str, service: str) -> bool:
            return (domain, service) in registered

        def async_register(self, domain: str, service: str, handler, **_kwargs) -> None:
            registered[(domain, service)] = handler

    hass = MagicMock()
    hass.data = {}
    hass.services = _FakeServices()
    hass.http = None

    assert await async_setup(hass, {}) is True
    from tests.golden.floorplan_snapshot import load_golden_floorplan

    store = await async_get_store(hass)
    await store.async_save_floorplan(load_golden_floorplan())
    handler = registered[(DOMAIN, "set_proxy_calibration")]

    # Bulk update
    res = await handler(
        SimpleNamespace(
            data={
                "proxies": {
                    "office_ble_proxy": {
                        "rssi_offset": 2.0,
                        "ref_power": -80.0,
                        "attenuation": 2.5,
                    },
                    "family_room_ble_proxy": {"rssi_offset": -6.0, "enabled": False},
                    "missing_proxy": {"rssi_offset": 1.0},
                }
            }
        )
    )
    assert set(res["updated"]) == {"office_ble_proxy", "family_room_ble_proxy"}
    assert res["not_found"] == ["missing_proxy"]

    by_id = {p["id"]: p for p in store.get_floorplan()["ble_proxies"]}
    assert by_id["office_ble_proxy"]["rssi_offset"] == 2.0
    assert by_id["office_ble_proxy"]["ref_power"] == -80.0
    assert by_id["office_ble_proxy"]["attenuation"] == 2.5
    assert by_id["family_room_ble_proxy"]["rssi_offset"] == -6.0
    assert by_id["family_room_ble_proxy"]["enabled"] is False

    # Single update clearing ref_power back to default
    res2 = await handler(
        SimpleNamespace(
            data={
                "proxy_id": "office_ble_proxy",
                "rssi_offset": 3.0,
                "ref_power": "",
                "enabled": True,
            }
        )
    )
    assert res2["updated"] == ["office_ble_proxy"]
    by_id2 = {p["id"]: p for p in store.get_floorplan()["ble_proxies"]}
    assert by_id2["office_ble_proxy"]["rssi_offset"] == 3.0
    assert "ref_power" not in by_id2["office_ble_proxy"]
    assert by_id2["office_ble_proxy"]["enabled"] is True
