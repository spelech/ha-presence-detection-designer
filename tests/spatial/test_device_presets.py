"""Tests for configurable hardware device model presets, store persistence, and HTTP API."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.presence_detection_designer.api.views_presets import (
    PDDDevicePresetsView,
)
from custom_components.presence_detection_designer.const import DATA_STORE, DOMAIN
from custom_components.presence_detection_designer.engine.sensor_reliability import (
    classify_sensor_reliability,
)
from custom_components.presence_detection_designer.spatial.floorplan_presets import (
    DEVICE_MODEL_PRESETS,
    merge_device_presets,
    normalize_device_preset,
)
from custom_components.presence_detection_designer.store import PDDStore

pytestmark = pytest.mark.requirement("UI-04", category="UI", req_type="PositiveFeature")


def _resp_json(resp):
    if isinstance(resp, dict):
        return resp, int(resp.get("status_code", 200))
    return json.loads(resp.body.decode("utf-8")), int(resp.status)


def _make_request(hass, *, method: str = "GET", body=None, query=None):
    async def _json():
        if isinstance(body, Exception):
            raise body
        return body

    return SimpleNamespace(
        app={"hass": hass},
        method=method,
        json=_json,
        query=query or {},
    )


def _make_hass_with_store():
    hass = MagicMock()
    hass.data = {DOMAIN: {}}
    store = PDDStore(hass)
    hass.data[DOMAIN][DATA_STORE] = store
    return hass, store


def test_normalize_camera_preset_converts_range_ft_to_px():
    preset = normalize_device_preset(
        {
            "name": "Hikvision DS-2CD2387G2 (103°)",
            "category": "camera",
            "manufacturer": "Hikvision",
            "model": "DS-2CD2387G2",
            "horizontal_fov_deg": 103,
            "vertical_fov_deg": 55,
            "mount_pitch_deg": 20,
            "range_ft": 30,
        }
    )
    assert preset["id"] == "hikvision_ds_2cd2387g2_103"
    assert preset["fov_deg"] == 103.0
    assert preset["vertical_fov_deg"] == 55.0
    assert preset["default_range_px"] == 474
    assert preset["range_ft"] == 30.0
    assert preset["range_m"] == 9.1
    assert preset["builtin"] is False


def test_normalize_dual_lobe_pir_preset():
    preset = normalize_device_preset(
        {
            "name": "Custom Dual-Lobe PIR",
            "category": "pir_motion",
            "fov_deg": 120,
            "range_m": 5.0,
            "inner_fov_deg": 55,
            "inner_range_ft": 30.0,
            "cooldown_sec": 15,
        }
    )
    assert preset["fov_deg"] == 120.0
    assert preset["range_ft"] == 16.4
    assert preset["inner_fov_deg"] == 55.0
    assert preset["inner_range_px"] == 474
    assert preset["cooldown_sec"] == 15


def test_normalize_rejects_missing_name_or_bad_category():
    with pytest.raises(ValueError, match="name"):
        normalize_device_preset({"category": "camera", "fov_deg": 90})
    with pytest.raises(ValueError, match="Invalid preset category"):
        normalize_device_preset({"name": "Bad Cat", "category": "radar_laser"})


def test_merge_device_presets_tags_builtin_and_overrides():
    merged = merge_device_presets(
        {
            "hikvision_custom": {
                "name": "Hikvision Custom",
                "category": "camera",
                "fov_deg": 105,
                "default_range_px": 500,
            },
            "sonoff_snzb_03pr2": {
                "name": "SONOFF SenseGuard (15s Fast Reset)",
                "category": "pir_motion",
                "fov_deg": 120,
                "default_range_px": 315,
                "cooldown_sec": 15,
            },
        }
    )
    assert merged["tapo_c110_corner"]["builtin"] is True
    assert merged["hikvision_custom"]["builtin"] is False
    assert merged["sonoff_snzb_03pr2"]["builtin"] is False
    assert merged["sonoff_snzb_03pr2"]["overrides_builtin"] is True
    assert merged["sonoff_snzb_03pr2"]["cooldown_sec"] == 15


def test_sensor_reliability_uses_custom_preset_cooldown():
    custom = {
        "slow_custom_pir": {
            "name": "Slow Brand PIR",
            "category": "pir_motion",
            "fov_deg": 110,
            "range_ft": 15,
            "cooldown_sec": 300,
        },
        "fast_custom_pir": {
            "name": "Fast Brand PIR",
            "category": "pir_motion",
            "fov_deg": 120,
            "range_ft": 20,
            "cooldown_sec": 10,
        },
    }
    slow_prof = classify_sensor_reliability(
        "binary_sensor.hall_motion",
        model_preset="slow_custom_pir",
        custom_presets=custom,
    )
    fast_prof = classify_sensor_reliability(
        "binary_sensor.hall_motion",
        model_preset="fast_custom_pir",
        custom_presets=custom,
    )
    assert slow_prof.cooldown_sec == 300.0
    assert slow_prof.is_slow is True
    assert fast_prof.cooldown_sec == 10.0
    assert fast_prof.is_slow is False


@pytest.mark.asyncio
async def test_store_and_api_crud_and_import_export():
    hass, store = _make_hass_with_store()
    view = PDDDevicePresetsView()

    # Initial GET returns built-ins and empty custom_ids
    resp, code = _resp_json(await view.get(_make_request(hass)))
    assert code == 200
    assert resp["custom_ids"] == []
    assert "philips_hue_motion" in resp["presets"]
    assert len(resp["builtin_ids"]) == len(DEVICE_MODEL_PRESETS)

    # Save a custom preset via POST
    resp_save, code = _resp_json(
        await view.post(
            _make_request(
                hass,
                method="POST",
                body={
                    "action": "save",
                    "preset": {
                        "name": "Lutron Caseta PIR",
                        "manufacturer": "Lutron",
                        "model": "PD-OSENS",
                        "category": "pir_motion",
                        "fov_deg": 180,
                        "range_ft": 30,
                        "cooldown_sec": 60,
                    },
                },
            )
        )
    )
    assert code == 200
    assert resp_save["status"] == "ok"
    assert resp_save["preset"]["id"] == "lutron_caseta_pir"
    assert "lutron_caseta_pir" in resp_save["custom_ids"]
    assert "lutron_caseta_pir" in store.get_custom_device_presets()

    # Bulk import a brand pack
    resp_imp, code = _resp_json(
        await view.post(
            _make_request(
                hass,
                method="POST",
                body={
                    "action": "import",
                    "presets": [
                        {
                            "name": "Bosch Blue Line PIR",
                            "category": "pir_motion",
                            "fov_deg": 85,
                            "range_ft": 40,
                            "cooldown_sec": 5,
                        },
                        {
                            "name": "Shelly BLU Proxy",
                            "category": "ble_proxy",
                            "radius_px": 240,
                        },
                    ],
                },
            )
        )
    )
    assert code == 200
    assert resp_imp["status"] == "ok"
    assert resp_imp["imported"] == 2
    assert set(resp_imp["custom_ids"]) == {
        "lutron_caseta_pir",
        "bosch_blue_line_pir",
        "shelly_blu_proxy",
    }

    # Delete one custom preset
    resp_del, code = _resp_json(
        await view.delete(_make_request(hass, method="DELETE", query={"id": "bosch_blue_line_pir"}))
    )
    assert code == 200
    assert resp_del["status"] == "ok"
    assert resp_del["deleted"] == "bosch_blue_line_pir"
    assert "bosch_blue_line_pir" not in resp_del["custom_ids"]

    # Deleting nonexistent preset returns 404
    resp_404, code = _resp_json(
        await view.delete(_make_request(hass, method="DELETE", query={"id": "does_not_exist"}))
    )
    assert code == 404
    assert resp_404.get("error")
