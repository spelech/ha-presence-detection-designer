# Hardware Specs & Custom Presets

![Hardware Spec Workflow](/images/hardware_spec_workflow.svg)

Every home uses a different mix of cameras, PIR motion sensors, mmWave radars, door contacts, and BLE proxies. Instead of re-typing field-of-view angles, detection distances, and reset cooldowns on every room, PDD provides a persistent **Hardware Spec Library** where you can enter, save, clone, export, and recall specs for **any brand or model**.

---

## 1. Where to Enter, Save & Recall Specs

There are two ways to save and recall custom hardware specs in the **Floorplan Studio**:

### A. Hardware Spec Library Modal (`📦 Hardware Specs`)
1. Open **Floorplan Studio** and click **`📦 Hardware Specs`** in the top utility bar.
2. Browse or search existing models by category (**Cameras**, **PIR / mmWave**, **Door Contacts**, **BLE Proxies**).
3. Click **`+ New Blank`** to enter a brand new model from its datasheet, or click **`Clone`** on any built-in model to tweak its specs (for example, changing a Zigbee PIR's reset cooldown from `60s` to `15s`).
4. Click **`💾 Save Preset`** — it is immediately persisted to Home Assistant `.storage` (`global_settings.custom_device_presets`) and survives integration updates.

### B. One-Click Save From Any Placed Device (`💾 Save as Preset`)
1. Select any camera or sensor on your floorplan and dial in its FOV, range, or dual-lobe geometry.
2. Click **`💾 Save as Preset`** right above the **Hardware Model Preset** dropdown in the inspector.
3. Name the preset and click **`💾 Save Preset & Apply`**.
4. When placing additional sensors of the same model on any floor, pick it from **`★ My Saved Presets`** in the dropdown — FOV, range, and dual-lobe beams apply automatically.

---

## 2. Spec Fields & How PDD Uses Them

| Category | Spec Field | How PDD Uses It |
| :--- | :--- | :--- |
| **Camera** | `fov_deg` / `horizontal_fov_deg` | Width of the 2D wall-clipped visibility cone on the floorplan. |
| **Camera** | `vertical_fov_deg`, `mount_pitch_deg` | Used by Camera Alignment and steep-overhead footprint modeling. |
| **Camera** | `range_ft` / `default_range_px` | Max raycast reach (`15.8 px/ft` default scale) for visual coverage & clear-camera negative space. |
| **PIR / mmWave** | `fov_deg`, `range_ft` (`default_range_px`) | Wall-clipped motion cone used to compute **doorway spillover** into adjacent rooms. |
| **PIR / mmWave** | `inner_fov_deg`, `inner_range_ft` | Optional **dual-lobe** Fresnel beam (e.g., 120° peripheral at 5m + 60° center beam at 10m). |
| **PIR / mmWave** | `cooldown_sec` | Feeds directly into `classify_sensor_reliability()` so slow-reset sensors (`≥ 180s`, e.g., Ecobee) are weighted as supporting hold evidence while fast-reset PIRs (`5–30s`) act as crisp entry triggers. |
| **Door Contact** | `actuation_gap_mm`, `response_ms` | Reference metadata for magnetic reed doorway & perimeter sensors. |
| **BLE Proxy** | `radius_px` | Display ring radius on the floorplan canvas for ESPHome, Google Home, or host Bluetooth anchors. |

---

## 3. Built-in Hardware Catalog

PDD ships with ready-to-use presets across popular ecosystems, and you can clone or override any of them:

- **Cameras:** TP-Link Tapo C110 (Corner & Steep Overhead), Reolink RLC-810A, Reolink Duo 2 PoE (180°), UniFi Protect G4/G5 Instant, UniFi Protect G5 Turret Ultra.
- **PIR & mmWave:** Philips Hue Motion Sensor, Aqara Motion Sensor P1, Aqara FP2 60GHz mmWave, Apollo MSR-2 / LD2410, SONOFF SenseGuard Gen2 (SNZB-03PR2), ThirdReality Zigbee PIR, IKEA VALLHORN (Dual-Lobe), Ring Alarm PIR Gen2, Ring Stick Up Cam, Ring Keypad PIR, Wyze Sense PIR v1, Ecobee SmartSensor, Ecobee4 Thermostat PIR, ratgdo PIR.
- **Door Contacts:** Wyze Sense Contact v1, Ring Alarm Contact Gen2.
- **BLE Proxies:** ESPHome BLE Proxy, Google Home / Nest Speaker BLE Proxy, Host Bluetooth Adapter (`hci0`).

---

## 4. Sharing Brand Packs (Export & Import JSON)

Inside **`📦 Hardware Specs`**:
- Click **`⬇ Export`** to download all of your custom presets as `pdd-device-presets.json`.
- Click **`⬆ Import JSON`** to paste a shared preset pack (either a JSON array or an ID-keyed object):

```json
[
  {
    "name": "Hikvision ColorVu Turret (103°)",
    "manufacturer": "Hikvision",
    "model": "DS-2CD2387G2-LU",
    "category": "camera",
    "horizontal_fov_deg": 103,
    "vertical_fov_deg": 55,
    "mount_pitch_deg": 20,
    "range_ft": 30
  },
  {
    "name": "Lutron Caseta Ceiling PIR (180°)",
    "manufacturer": "Lutron",
    "model": "PD-OSENS",
    "category": "pir_motion",
    "fov_deg": 180,
    "range_ft": 30,
    "cooldown_sec": 15
  }
]
```

You can also automate preset management via the authenticated REST endpoint `GET / POST / DELETE /api/presence_detection_designer/device_presets`.
