# Floorplan Studio

![Populated Main Floor with Cameras, PIR Cones, Sub-Zones, BLE Proxies, and Live EKF](/images/floor_main_populated.svg)

The **Floorplan Studio** is PDD's interactive multi-floor spatial canvas. Everything you place here — rooms, doorways, cameras, Frigate sub-zones, single- or dual-lobe PIR cones, door contacts, and BLE proxies — directly drives the **wall-clipped PIR spillover matrix**, **clear-camera negative-space decay**, **cross-room HMM handoffs**, and **2D+Floor EKF room integrals**.

---

## 1. What a Populated Floor Looks Like

Each device type renders with distinct geometry clipped in real time against your drawn walls and doorway openings:

- **Cameras (`C`, cyan cones):** Wall-clipped horizontal FOV wedges plus dashed **Frigate sub-zones** (couch, peninsula, desk) mapped to `binary_sensor.*_person_occupancy` entities.
- **PIR & mmWave Sensors (`P`, amber/orange cones):** Single-lobe or **dual-lobe** Fresnel cones (e.g., 120° peripheral + 60° long-range center beam) that automatically stop at solid walls and highlight **doorway spillover** through open thresholds.
- **Door Contacts (`D`, green badges):** Magnetic reed sensors anchored on exterior doors or interior room thresholds.
- **BLE Proxies (`B`, purple rings + dashed RF links):** ESPHome, Google Home, or host Bluetooth anchors with live proxy-to-proxy RF fingerprinting links and the tracked occupant's **2D EKF dot + $1\sigma$/$2\sigma$ uncertainty ellipse**.

::: tip Multi-Floor Blueprint Underlays
Switch between `Basement`, `Main Floor`, `Upstairs`, or custom floors from the floor selector bar, and toggle the **Blueprint** underlay opacity slider to trace walls and doorways to scale (`px_per_foot`).
:::

---

## 2. Tool Mode Switcher & Hardware Spec Presets

The top toolbar switches between dedicated editing modes so you never accidentally drag a room while aiming a camera cone:

| Mode | What You Can Do |
| :--- | :--- |
| **Sensors & Cameras** | Move and aim any camera, PIR, mmWave, door contact, BLE proxy, or sub-zone while keeping room walls locked. |
| **Cameras Only** | Drag camera pins, LOS heading arrows, FOV handles, and Frigate sub-zones. |
| **PIR & BLE Only** | Drag PIR/mmWave cones, door contact pins, and BLE proxy anchors. |
| **Rooms & Doors** | Reshape room polygons, drag doorway opening tabs along shared walls, and link stairs between floors. |

### Reusable Specs for Any Brand
Use **`📦 Hardware Specs`** in the utility bar — or **`💾 Save as Preset`** inside the Camera or Sensor inspector — to save datasheet specs (FOV, range, pitch, dual-lobe beams, reset cooldown) for any brand and recall them across every room. See the full [Hardware Specs & Custom Presets](/ui/hardware-presets) guide.

---

## 3. Wall-Clipped FOV Cones & Doorway Occlusion

PDD raycasts every camera and PIR cone against your room walls and doorway openings in real time:

- **Doorway Spillover:** When a PIR cone passes through an open doorway into an adjacent hallway or room, PDD computes the exact overlap percentage (`spillover_exposure_pct`) and automatically raises `recommended_lighting_threshold_pct` (`61.4%` → `72%` → `80%`) so hallway walk-bys don't trip bedroom or living room lights.
- **Visual Coverage:** PDD calculates each room's camera coverage percentage (`max_coverage_pct`) to weight clear-camera negative-space decay.

---

## 4. Camera Alignment & Live EKF Overlay

- **Camera Alignment Mode:** Compare live camera snapshots against your drawn floorplan cones to verify heading and field-of-view accuracy.
- **Live EKF Overlay:** While viewing a floor, PDD renders each tracked BLE device's 2D EKF position, $1\sigma$/$2\sigma$ uncertainty ellipse, velocity heading vector, and per-room probability breakdown.
