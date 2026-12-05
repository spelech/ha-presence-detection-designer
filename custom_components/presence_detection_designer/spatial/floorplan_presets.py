"""Hardware model presets, spillover camera catalog, and default floorplan loader."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

VALID_PRESET_CATEGORIES = ("camera", "pir_motion", "door_contact", "ble_proxy")
DEFAULT_PX_PER_FOOT = 15.8

ROOM_TYPE_DEFAULT_TIMEOUTS: dict[str, int] = {
    "entryway": 60,
    "hallway": 60,
    "bathroom": 600,
    "bedroom": 300,
    "office": 240,
    "living": 180,
    "kitchen": 180,
    "dining": 180,
    "garage": 180,
    "utility": 180,
    "theater": 240,
}

OPEN_PLAN_MAIN_ROOMS: frozenset[str] = frozenset(
    {"Dining Room", "Living Room", "Kitchen", "Family Room", "Front Entry"}
)

# Whole-frame camera person entities that span into adjacent rooms/doorways/pathways
SPILLOVER_CAMERA_ENTITIES: dict[str, list[str]] = {
    "Living Room": ["binary_sensor.living_room_person_occupancy"],
    "Family Room": ["binary_sensor.family_room_person_occupancy"],
    "Master Bedroom": [
        "binary_sensor.master_bedroom_person_occupancy",
        "binary_sensor.master_bedroom_entryway_person_occupancy",
    ],
    "Office": [
        "binary_sensor.office_person_occupancy",
        "binary_sensor.office_entryway_person_occupancy",
    ],
    "Kids Room": ["binary_sensor.nursery_person_occupancy"],
    "Basement Theater": [
        "binary_sensor.basement_theater_person_occupancy",
        "binary_sensor.basement_stairwell_person_occupancy",
    ],
    "Basement Play Area": [
        "binary_sensor.basement_play_area_person_occupancy",
        "binary_sensor.basement_stairwell_person_occupancy",
    ],
}

RECOMMENDED_INACTIVITY_TIMEOUTS: dict[str, int] = {
    "Front Entry": 60,
    "Powder Bath": 300,
    "Living Room": 180,
    "Dining Room": 180,
    "Kitchen": 180,
    "Family Room": 180,
    "Laundry Room": 180,
    "Garage": 180,
    "Master Bedroom": 300,
    "Master W.I.C": 300,
    "Master Bathroom": 600,
    "Upstairs Bathroom": 600,
    "Office": 240,
    "Kids Room": 300,
    "Bedroom": 300,
    "Hallway": 60,
    "Guest Room": 300,
    "Basement Theater": 240,
    "Basement Play Area": 180,
    "Basement Bathroom": 600,
    "Storage Room": 180,
}

DEVICE_MODEL_PRESETS: dict[str, dict[str, Any]] = {
    "tapo_c110_corner": {
        "id": "tapo_c110_corner",
        "name": "TP-Link Tapo C110 (Corner / Wall Mount)",
        "label": "TP-Link Tapo C110 (Corner / Wall Mount)",
        "category": "camera",
        "device_type": "camera",
        "fov_deg": 110,
        "horizontal_fov_deg": 110,
        "vertical_fov_deg": 62,
        "mount_pitch_deg": 15,
        "default_range_px": 560,
        "description": "Standard 110° wide-angle corner or upper-wall mount covering both adjacent walls.",
    },
    "tapo_c110_overhead": {
        "id": "tapo_c110_overhead",
        "name": "TP-Link Tapo C110 (High Steep Downward Pitch)",
        "label": "TP-Link Tapo C110 (High Steep Downward Pitch)",
        "category": "camera",
        "device_type": "camera",
        "fov_deg": 164,
        "horizontal_fov_deg": 110,
        "vertical_fov_deg": 62,
        "mount_pitch_deg": 62,
        "default_range_px": 250,
        "description": "Same Tapo C110 110° sensor pitched steeply down (~62°) on a flat wall (e.g., Garage), widening the near-wall 2D floor footprint to 164°.",
    },
    "reolink_rlc_810a": {
        "id": "reolink_rlc_810a",
        "name": "Reolink RLC-810A / PoE Bullet (87° FOV)",
        "label": "Reolink RLC-810A / PoE Bullet (87° FOV)",
        "category": "camera",
        "device_type": "camera",
        "fov_deg": 87,
        "horizontal_fov_deg": 87,
        "vertical_fov_deg": 47,
        "mount_pitch_deg": 15,
        "default_range_px": 500,
        "description": "4K PoE bullet camera with 87° horizontal field of view.",
    },
    "unifi_g4_instant": {
        "id": "unifi_g4_instant",
        "name": "UniFi Protect G4/G5 Instant (102° FOV)",
        "label": "UniFi Protect G4/G5 Instant (102° FOV)",
        "category": "camera",
        "device_type": "camera",
        "fov_deg": 102,
        "horizontal_fov_deg": 102,
        "vertical_fov_deg": 55,
        "mount_pitch_deg": 15,
        "default_range_px": 450,
        "description": "Compact wide-angle Wi-Fi camera with 102° horizontal field of view.",
    },
    "ecobee_smart_sensor": {
        "id": "ecobee_smart_sensor",
        "name": "Ecobee SmartSensor / Room Sensor (110° Table-Height PIR, Slow Reset)",
        "label": "Ecobee SmartSensor (110° Table-Height PIR, Slow Reset)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "ecobee",
        "model": "EBERS41 / EBRSE4 (Table/Shelf Mount)",
        "fov_deg": 110,
        "default_range_px": 190,
        "range_ft": 12.0,
        "range_m": 3.7,
        "mount_height_ft": 3.5,
        "cooldown_sec": 300,
        "occupancy_cooldown_sec": 1800,
        "recommended_weight": "supporting",
        "description": "Table/shelf-height (3-4 ft) 110° thermal PIR with slow ~5 min motion reset and 30 min occupancy tail; use as supporting hold evidence, not primary trigger.",
    },
    "ecobee_thermostat_pir": {
        "id": "ecobee_thermostat_pir",
        "name": "Ecobee4 Wall Thermostat PIR (120° Wall Mount, Slow Reset)",
        "label": "Ecobee4 Wall Thermostat PIR (120° Wall, Slow Reset)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "ecobee",
        "model": "ecobee4 Wall Thermostat",
        "fov_deg": 120,
        "default_range_px": 220,
        "range_ft": 14.0,
        "range_m": 4.3,
        "mount_height_ft": 5.0,
        "cooldown_sec": 300,
        "occupancy_cooldown_sec": 1800,
        "recommended_weight": "supporting",
        "description": "5 ft wall-mounted thermostat 120° thermal PIR with slow ~5 min motion reset and 30 min occupancy tail.",
    },
    "ikea_vallhorn_pir": {
        "id": "ikea_vallhorn_pir",
        "name": "IKEA VALLHORN Wireless Motion Sensor (120°/5m + 60°/10m Dual-Lobe PIR)",
        "label": "IKEA VALLHORN Wireless Motion Sensor (120°/5m + 60°/10m)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "IKEA of Sweden",
        "model": "VALLHORN E2134 (405.043.48)",
        "fov_deg": 120,
        "default_range_px": 260,
        "inner_fov_deg": 60,
        "inner_range_px": 520,
        "range_ft": 16.4,
        "range_m": 5.0,
        "inner_range_ft": 32.8,
        "inner_range_m": 10.0,
        "cooldown_sec": 60,
        "description": "Zigbee 3.0 dual-lobe Fresnel PIR: 120° wide-angle peripheral zone to 5m (16.4 ft / 260px) plus 60° center beam reaching 10m (32.8 ft / 520px).",
    },
    "sonoff_snzb_03pr2": {
        "id": "sonoff_snzb_03pr2",
        "name": "SONOFF SenseGuard Motion Gen2 (SNZB-03PR2, 120° / 6m Zigbee PIR)",
        "label": "SONOFF SenseGuard Motion Gen2 (SNZB-03PR2)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "SONOFF",
        "model": "SNZB-03PR2 (Zigbee 3.0 PIR + Lux)",
        "fov_deg": 120,
        "default_range_px": 315,
        "range_ft": 19.7,
        "range_m": 6.0,
        "mount_height_ft": 7.0,
        "mount_pitch_deg": 15,
        "cooldown_sec": 60,
        "description": "Zigbee 3.0 PIR motion + ambient illuminance sensor with 120° FOV, 6m (19.7 ft / 315px) range, magnetic cup wall/corner mount tilted ~15° downward.",
    },
    "wyze_sense_pir": {
        "id": "wyze_sense_pir",
        "name": "Wyze Sense Motion Sensor v1 (120° Wide PIR, 26 ft / 7.8m)",
        "label": "Wyze Sense Motion Sensor v1 (120° PIR, 26 ft)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Wyze",
        "model": "WYZESENSE-PIR (WYZEMS1)",
        "fov_deg": 120,
        "default_range_px": 405,
        "range_ft": 25.5,
        "range_m": 7.8,
        "mount_pitch_deg": 12,
        "cooldown_sec": 45,
        "description": "915MHz ultra-compact 120° wide-angle PIR motion sensor with downward-slanted Fresnel lens and 25-26 ft (7.8m / 405px) range.",
    },
    "ring_alarm_pir_gen2": {
        "id": "ring_alarm_pir_gen2",
        "name": "Ring Alarm Motion Detector (90° PIR, 30 ft / 9.1m)",
        "label": "Ring Alarm Motion Detector (90° PIR, 30 ft)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Ring",
        "model": "4SP1SZ (Z-Wave Plus PIR)",
        "fov_deg": 90,
        "default_range_px": 475,
        "range_ft": 30.0,
        "range_m": 9.1,
        "mount_height_ft": 7.5,
        "cooldown_sec": 60,
        "description": "90° horizontal FOV corner/wall Z-Wave PIR motion detector with 30 ft (9.1m / 475px) range at 7'6\" mounting height.",
    },
    "ring_stick_up_cam_gen3": {
        "id": "ring_stick_up_cam_gen3",
        "name": "Ring Stick Up Cam (3rd Gen, 110° H-FOV / 130° Diag Motion)",
        "label": "Ring Stick Up Cam (3rd Gen, 110° FOV)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Ring",
        "model": "Stick Up Cam (3rd Gen)",
        "fov_deg": 110,
        "default_range_px": 380,
        "range_ft": 24.0,
        "range_m": 7.3,
        "cooldown_sec": 30,
        "description": "Ring Stick Up Cam (3rd Gen) with 130° diagonal / 110° horizontal FOV and PIR/pixel motion detection.",
    },
    "ring_keypad_pir": {
        "id": "ring_keypad_pir",
        "name": "Ring Alarm Keypad Proximity PIR (100°)",
        "label": "Ring Alarm Keypad Proximity PIR (100°)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Ring",
        "model": "4AK1SZ Keypad",
        "fov_deg": 100,
        "default_range_px": 165,
        "range_ft": 10.5,
        "range_m": 3.2,
        "cooldown_sec": 30,
        "description": "Short-range proximity PIR built into wall keypad.",
    },
    "aqara_fp2_mmwave": {
        "id": "aqara_fp2_mmwave",
        "name": "Aqara FP2 60GHz mmWave Radar (120°)",
        "label": "Aqara FP2 60GHz mmWave Radar (120°)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Aqara",
        "model": "PS-S02D (FP2)",
        "fov_deg": 120,
        "default_range_px": 340,
        "range_ft": 21.5,
        "range_m": 6.5,
        "cooldown_sec": 5,
        "description": "Wide 120° multi-zone 60GHz mmWave radar presence sensor.",
    },
    "apollo_msr_2": {
        "id": "apollo_msr_2",
        "name": "Apollo MSR-2 / LD2410 mmWave (110°)",
        "label": "Apollo MSR-2 / LD2410 mmWave (110°)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Apollo Automation",
        "model": "MSR-2 (HLK-LD2410B)",
        "fov_deg": 110,
        "default_range_px": 300,
        "range_ft": 19.0,
        "range_m": 5.8,
        "cooldown_sec": 5,
        "description": "24GHz mmWave radar presence sensor.",
    },
    "ratgdo_pir": {
        "id": "ratgdo_pir",
        "name": "ratgdo v2.5i Garage Opener PIR (100°)",
        "label": "ratgdo v2.5i Garage Opener PIR (100°)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "ratgdo",
        "model": "v2.5i Security+ Wall Panel",
        "fov_deg": 100,
        "default_range_px": 175,
        "range_ft": 11.0,
        "range_m": 3.4,
        "cooldown_sec": 60,
        "description": "Garage door wall control panel motion sensor.",
    },
    "wyze_sense_contact": {
        "id": "wyze_sense_contact",
        "name": "Wyze Sense Contact Sensor v1 (915MHz Magnetic Reed)",
        "label": "Wyze Sense Contact Sensor v1 (915MHz Reed)",
        "category": "door_contact",
        "device_type": "door_contact",
        "manufacturer": "Wyze",
        "model": "WYZESENSE-CONTACT (WYZEC1)",
        "actuation_gap_mm": 20,
        "response_ms": 150,
        "description": "Ultra-compact 915MHz magnetic door/window reed contact sensor (<=20mm actuation gap) via WyzeSense2MQTT bridge.",
    },
    "ring_contact_sensor": {
        "id": "ring_contact_sensor",
        "name": "Ring Alarm Contact Sensor Gen 2 (Z-Wave Reed)",
        "label": "Ring Alarm Contact Sensor Gen 2 (Z-Wave)",
        "category": "door_contact",
        "device_type": "door_contact",
        "manufacturer": "Ring",
        "model": "5AT2S2 (Gen 2 Z-Wave)",
        "actuation_gap_mm": 25,
        "response_ms": 200,
        "description": "Z-Wave perimeter door and window magnetic reed contact sensor.",
    },
    "google_home_speaker_ble": {
        "id": "google_home_speaker_ble",
        "name": "Google Home / Nest Speaker BLE Proxy",
        "label": "Google Home / Nest Speaker BLE Proxy",
        "category": "ble_proxy",
        "device_type": "ble_proxy",
        "radius_px": 210,
        "description": "Indoor smart speaker Bluetooth Low Energy RSSI anchor.",
    },
    "esphome_ble_proxy": {
        "id": "esphome_ble_proxy",
        "name": "ESPHome Bluetooth Proxy (ESP32 / NFC Reader)",
        "label": "ESPHome BLE Proxy",
        "category": "ble_proxy",
        "device_type": "ble_proxy",
        "radius_px": 210,
        "description": "Dedicated ESP32 / ESPHome Bluetooth Low Energy RSSI proxy.",
    },
    "host_bluetooth_hci": {
        "id": "host_bluetooth_hci",
        "name": "Host Bluetooth Adapter (hci0)",
        "label": "Host Bluetooth (hci0)",
        "category": "ble_proxy",
        "device_type": "ble_proxy",
        "radius_px": 210,
        "description": "Onboard / USB Bluetooth adapter on the Home Assistant host (hci0).",
    },
    "unifi_g5_turret_ultra": {
        "id": "unifi_g5_turret_ultra",
        "name": "UniFi Protect G5 Turret Ultra (102° FOV)",
        "label": "UniFi G5 Turret Ultra (102° FOV)",
        "category": "camera",
        "device_type": "camera",
        "manufacturer": "Ubiquiti",
        "model": "UVC-G5-Turret-Ultra",
        "fov_deg": 102,
        "horizontal_fov_deg": 102,
        "vertical_fov_deg": 55,
        "mount_pitch_deg": 20,
        "default_range_px": 480,
        "range_ft": 30.0,
        "range_m": 9.1,
        "description": "2K PoE turret camera with 102.4° horizontal FOV and 54.9° vertical FOV.",
    },
    "reolink_duo_2_poe": {
        "id": "reolink_duo_2_poe",
        "name": "Reolink Duo 2 PoE (180° Dual-Lens Panorama)",
        "label": "Reolink Duo 2 PoE (180° FOV)",
        "category": "camera",
        "device_type": "camera",
        "manufacturer": "Reolink",
        "model": "Duo 2 PoE",
        "fov_deg": 180,
        "horizontal_fov_deg": 180,
        "vertical_fov_deg": 60,
        "mount_pitch_deg": 15,
        "default_range_px": 460,
        "range_ft": 29.0,
        "range_m": 8.8,
        "description": "Dual-lens stitched 180° horizontal panoramic camera.",
    },
    "philips_hue_motion": {
        "id": "philips_hue_motion",
        "name": "Philips Hue Indoor Motion Sensor (100° / 5m Zigbee PIR)",
        "label": "Philips Hue Motion Sensor (100° / 5m)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Philips Hue",
        "model": "SML003 / 9290030675",
        "fov_deg": 100,
        "default_range_px": 260,
        "range_ft": 16.4,
        "range_m": 5.0,
        "cooldown_sec": 10,
        "description": "Fast-reset Zigbee PIR motion + lux + temperature sensor (100° FOV, 5m range, ~10s reset).",
    },
    "aqara_motion_p1": {
        "id": "aqara_motion_p1",
        "name": "Aqara Motion Sensor P1 (170° / 7m Zigbee PIR)",
        "label": "Aqara Motion Sensor P1 (170° / 7m)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "Aqara",
        "model": "MS-S02 (P1)",
        "fov_deg": 170,
        "default_range_px": 365,
        "range_ft": 23.0,
        "range_m": 7.0,
        "cooldown_sec": 30,
        "description": "Wide 170° Zigbee 3.0 PIR with configurable detection timeout (1–200s) and 7m range.",
    },
    "thirdreality_pir": {
        "id": "thirdreality_pir",
        "name": "ThirdReality Zigbee Motion Sensor (120° / 6m PIR)",
        "label": "ThirdReality Zigbee PIR (120° / 6m)",
        "category": "pir_motion",
        "device_type": "pir_motion",
        "manufacturer": "ThirdReality",
        "model": "3RMS16BZ",
        "fov_deg": 120,
        "default_range_px": 315,
        "range_ft": 20.0,
        "range_m": 6.1,
        "cooldown_sec": 30,
        "description": "AAA-powered Zigbee 3.0 PIR motion sensor with 120° FOV and 20 ft range.",
    },
}


def slugify_preset_id(name: str) -> str:
    """Convert a human-readable preset name into a safe lowercase slug ID."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    return slug[:64] if slug else ""


def _opt_float(val: Any, *, lo: float | None = None, hi: float | None = None) -> float | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if lo is not None:
        num = max(lo, num)
    if hi is not None:
        num = min(hi, num)
    return num


def normalize_device_preset(
    raw: dict[str, Any],
    *,
    preset_id: str | None = None,
    builtin: bool = False,
    px_per_foot: float = DEFAULT_PX_PER_FOOT,
) -> dict[str, Any]:
    """Validate and normalize a hardware model preset dictionary."""
    if not isinstance(raw, dict):
        raise ValueError("Preset must be a dictionary")

    name = str(raw.get("name") or raw.get("label") or "").strip()
    label = str(raw.get("label") or name).strip()
    if not name:
        raise ValueError("Preset 'name' or 'label' is required")

    pid = str(preset_id or raw.get("id") or "").strip()
    pid = slugify_preset_id(pid) if pid else slugify_preset_id(name)
    if not pid:
        raise ValueError("Preset 'id' could not be derived from name")

    category = str(raw.get("category") or raw.get("device_type") or "pir_motion").strip().lower()
    if category not in VALID_PRESET_CATEGORIES:
        raise ValueError(
            f"Invalid preset category '{category}'; expected one of {VALID_PRESET_CATEGORIES}"
        )

    out: dict[str, Any] = {
        "id": pid,
        "name": name,
        "label": label,
        "category": category,
        "device_type": category,
        "builtin": bool(builtin),
    }

    for text_key in ("manufacturer", "model", "description", "recommended_weight"):
        val = str(raw.get(text_key) or "").strip()
        if val:
            out[text_key] = val

    scale = max(1.0, float(px_per_foot or DEFAULT_PX_PER_FOOT))

    if category in ("camera", "pir_motion"):
        fov = _opt_float(raw.get("fov_deg"), lo=10.0, hi=360.0)
        hfov = _opt_float(raw.get("horizontal_fov_deg"), lo=10.0, hi=360.0)
        if fov is None and hfov is not None:
            fov = hfov
        if fov is None:
            fov = 110.0
        out["fov_deg"] = round(fov, 1)
        if hfov is not None:
            out["horizontal_fov_deg"] = round(hfov, 1)
        vfov = _opt_float(raw.get("vertical_fov_deg"), lo=10.0, hi=180.0)
        if vfov is not None:
            out["vertical_fov_deg"] = round(vfov, 1)
        pitch = _opt_float(raw.get("mount_pitch_deg"), lo=0.0, hi=90.0)
        if pitch is not None:
            out["mount_pitch_deg"] = round(pitch, 1)
        height_ft = _opt_float(raw.get("mount_height_ft"), lo=0.5, hi=30.0)
        if height_ft is not None:
            out["mount_height_ft"] = round(height_ft, 2)

        range_ft = _opt_float(raw.get("range_ft"), lo=1.0, hi=200.0)
        range_m = _opt_float(raw.get("range_m"), lo=0.3, hi=60.0)
        range_px = _opt_float(raw.get("default_range_px"), lo=20.0, hi=2000.0)
        if range_ft is None and range_m is not None:
            range_ft = round(range_m * 3.28084, 1)
        if range_m is None and range_ft is not None:
            range_m = round(range_ft / 3.28084, 1)
        if range_px is None and range_ft is not None:
            range_px = round(range_ft * scale)
        if range_px is None:
            range_px = 450.0 if category == "camera" else 280.0
        if range_ft is None:
            range_ft = round(range_px / scale, 1)
            range_m = round(range_ft / 3.28084, 1)

        out["default_range_px"] = int(round(range_px))
        out["range_ft"] = round(range_ft, 1)
        if range_m is not None:
            out["range_m"] = round(range_m, 1)

        inner_fov = _opt_float(raw.get("inner_fov_deg"), lo=5.0, hi=360.0)
        inner_ft = _opt_float(raw.get("inner_range_ft"), lo=1.0, hi=200.0)
        inner_px = _opt_float(raw.get("inner_range_px"), lo=20.0, hi=2000.0)
        if inner_fov is not None and (inner_px is not None or inner_ft is not None):
            if inner_px is None and inner_ft is not None:
                inner_px = round(inner_ft * scale)
            if inner_ft is None and inner_px is not None:
                inner_ft = round(inner_px / scale, 1)
            out["inner_fov_deg"] = round(inner_fov, 1)
            out["inner_range_px"] = int(round(inner_px))  # type: ignore[arg-type]
            if inner_ft is not None:
                out["inner_range_ft"] = round(inner_ft, 1)
                out["inner_range_m"] = round(inner_ft / 3.28084, 1)

        cooldown = _opt_float(raw.get("cooldown_sec"), lo=0.0, hi=3600.0)
        if cooldown is not None:
            out["cooldown_sec"] = int(round(cooldown))
        occ_cooldown = _opt_float(raw.get("occupancy_cooldown_sec"), lo=0.0, hi=7200.0)
        if occ_cooldown is not None:
            out["occupancy_cooldown_sec"] = int(round(occ_cooldown))

    elif category == "door_contact":
        gap = _opt_float(raw.get("actuation_gap_mm"), lo=1.0, hi=200.0)
        if gap is not None:
            out["actuation_gap_mm"] = int(round(gap))
        resp = _opt_float(raw.get("response_ms"), lo=10.0, hi=10000.0)
        if resp is not None:
            out["response_ms"] = int(round(resp))

    elif category == "ble_proxy":
        rad = _opt_float(raw.get("radius_px"), lo=40.0, hi=1000.0)
        out["radius_px"] = int(round(rad if rad is not None else 210.0))

    return out


def merge_device_presets(
    custom_presets: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return merged catalog of built-in presets plus user custom presets."""
    merged: dict[str, dict[str, Any]] = {}
    for pid, spec in DEVICE_MODEL_PRESETS.items():
        item = copy.deepcopy(spec)
        item["builtin"] = True
        merged[pid] = item

    if isinstance(custom_presets, dict):
        for pid, raw in custom_presets.items():
            if not isinstance(raw, dict):
                continue
            try:
                norm = normalize_device_preset(raw, preset_id=pid, builtin=False)
            except ValueError:
                continue
            if norm["id"] in DEVICE_MODEL_PRESETS:
                norm["overrides_builtin"] = True
            merged[norm["id"]] = norm

    return merged


_FLOORPLAN_JSON_PATH = Path(__file__).parent.parent / "default_floorplan.json"
DEFAULT_HOUSE_FLOORPLAN: dict[str, Any] = json.loads(
    _FLOORPLAN_JSON_PATH.read_text(encoding="utf-8")
)


def get_default_floorplan() -> dict[str, Any]:
    """Return a deep copy of the default 3-floor house spatial floorplan."""
    return copy.deepcopy(DEFAULT_HOUSE_FLOORPLAN)
