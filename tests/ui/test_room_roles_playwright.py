"""Playwright E2E test for Room Role selector and Pet/Shade exclusions in the Room Editor."""

from __future__ import annotations

import functools
import http.server
import os
import pathlib
import socketserver
import threading

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")
sync_playwright = playwright_sync.sync_playwright

STATIC_DIR = (
    pathlib.Path(__file__).resolve().parents[2]
    / "custom_components"
    / "presence_detection_designer"
    / "static"
)

HARNESS_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>PDD Room Role Harness</title>
  <style>
    body { margin: 0; background: #111827; color: #f3f4f6; font-family: Inter, system-ui, sans-serif; }
  </style>
</head>
<body>
  <script>
    window.__SAVED_PAYLOADS__ = [];
    window.__ACTION_PAYLOADS__ = [];
    let lightingMode = "Auto";
    let roomCfg = {
      room_name: "Bedroom One",
      area_id: "bedroom_one",
      room_role: "standard",
      mode: "open",
      inactivity_timeout: 180,
      connected_rooms: ["Hallway One"],
      boundary_entities: [],
      trigger_entities: ["binary_sensor.bedroom_one_motion_occupancy"],
      bayesian_observations: [],
      sustaining_conditions: [],
      pet_entities: [],
      shade_entities: [],
    };

    window.__PDD_MOCK_API__ = async (method, path, body) => {
      if (path.includes("/overview")) {
        return {
          rooms: [
            {
              entry_id: "room_bedroom_one",
              room_name: "Bedroom One",
              room_role: roomCfg.room_role,
              area_id: "bedroom_one",
              mode: "open",
              occupancy_state: "occupied_confirmed",
              is_present: true,
              lighting_mode: lightingMode,
              probability_pct: 94.2,
              verified_by: "hmm",
              config: { ...roomCfg },
              revisions: [],
            },
            {
              entry_id: "room_hallway_one",
              room_name: "Hallway One",
              room_role: "transit",
              area_id: "hallway_one",
              mode: "open",
              occupancy_state: "vacant",
              is_present: false,
              probability_pct: 4.0,
              config: { room_name: "Hallway One", room_role: "transit", bayesian_observations: [] },
              revisions: [],
            },
          ],
          room_role_profiles: {
            standard: { role: "standard", label: "Standard Room", description: "Living areas, offices, kitchens, dining rooms, and general-purpose spaces." },
            sleep: { role: "sleep", label: "Bedroom / Sleep", description: "Bedrooms where occupants sleep under covers; resists clear-camera rapid decay and allows in-bed PIR re-triggers." },
            bath: { role: "bath", label: "Bathroom", description: "Bathrooms with shower/tub blind spots; holds dead-end occupancy up to 45 min until exit." },
            transit: { role: "transit", label: "Transit / Hallway", description: "Hallways, stairs, and pass-through foyers that clear rapidly after brief movement." },
            exterior_entry: { role: "exterior_entry", label: "Exterior Entry", description: "Garages, mudrooms, and entryways where exterior door openings trigger immediate occupancy." },
          },
          global_settings: { advanced_mode: false },
          areas: [
            { area_id: "bedroom_one", name: "Bedroom One" },
            { area_id: "hallway_one", name: "Hallway One" },
          ],
          entities: [
            { entity_id: "binary_sensor.bedroom_one_pet_occupancy", name: "Bedroom One Pet Detector", domain: "binary_sensor" },
            { entity_id: "binary_sensor.bedroom_one_motion_occupancy", name: "Bedroom One Motion", domain: "binary_sensor" },
            { entity_id: "cover.bedroom_one_shade", name: "Bedroom One Shade", domain: "cover" },
            { entity_id: "cover.bedroom_one_blackout_blind", name: "Bedroom One Blackout Blind", domain: "cover" },
          ],
          presets: {},
          device_presets: {},
          floorplan: { version: 5, floors: [{ id: "upstairs", name: "Upstairs" }], rooms: [], cameras: [], sensors: [] },
          compiled_topology: { rooms: {}, camera_coverage: {}, sensor_spillover: {} },
          spatial_inference: { rooms: {}, ekf_tracks: {} },
        };
      }
      if (path.includes("/room/room_bedroom_one/action") && method === "POST") {
        window.__ACTION_PAYLOADS__.push(body || {});
        if (body && body.action === "set_lighting_mode" && body.mode) {
          lightingMode = body.mode;
        }
        return {
          status: "ok",
          room: {
            entry_id: "room_bedroom_one",
            room_name: roomCfg.room_name,
            room_role: roomCfg.room_role,
            area_id: roomCfg.area_id,
            mode: roomCfg.mode,
            occupancy_state: "occupied_confirmed",
            is_present: true,
            lighting_mode: lightingMode,
            probability_pct: 94.2,
            config: { ...roomCfg },
            revisions: [],
          },
        };
      }
      if (path.includes("/room/room_bedroom_one") && method === "POST") {
        const next = (body && body.config) || body || {};
        roomCfg = { ...roomCfg, ...next };
        window.__SAVED_PAYLOADS__.push(roomCfg);
        return {
          status: "ok",
          room: {
            entry_id: "room_bedroom_one",
            room_name: roomCfg.room_name,
            room_role: roomCfg.room_role,
            area_id: roomCfg.area_id,
            mode: roomCfg.mode,
            occupancy_state: "occupied_confirmed",
            is_present: true,
            probability_pct: 94.2,
            config: { ...roomCfg },
            revisions: [],
          },
        };
      }
      return { status: "ok" };
    };
  </script>
  <script type="module">
    import "/panel.js";
    const el = document.createElement("presence-detection-designer-panel");
    el._studioView = "design";
    el._selectedRoomId = "room_bedroom_one";
    el._editorTab = "setup";
    document.body.appendChild(el);
    el.hass = { states: {}, callApi: null };
  </script>
</body>
</html>
"""


class _HarnessHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/harness.html"):
            body = HARNESS_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/presence_detection_designer/static/"):
            self.path = self.path.removeprefix("/presence_detection_designer/static").split("?", 1)[
                0
            ]
        super().do_GET()

    def log_message(self, format, *args):
        return


def _start_server():
    handler = functools.partial(_HarnessHandler, directory=str(STATIC_DIR))
    server = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def test_room_role_and_pet_shade_exclusions_ui() -> None:
    server, port = _start_server()
    page_errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 960})
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.goto(f"http://127.0.0.1:{port}/harness.html", wait_until="networkidle")

            panel = page.locator("presence-detection-designer-panel")
            role_select = panel.locator("#cfg-room-role")
            try:
                role_select.wait_for(state="visible", timeout=5000)
            except Exception as err:
                raise AssertionError(f"Role select not visible; page_errors={page_errors}") from err

            # Verify all 5 declarative roles are available
            options = role_select.locator("option").all_text_contents()
            assert len(options) == 5
            assert any("Bedroom / Sleep" in opt for opt in options)
            assert any("Bathroom" in opt for opt in options)
            assert any("Transit" in opt for opt in options)
            assert any("Exterior Entry" in opt for opt in options)

            # Switch room role to sleep
            role_select.select_option("sleep")
            assert "under covers" in panel.locator("#cfg-room-role-desc").text_content().lower()

            # Add a pet detector chip
            panel.locator("#add-pet-entity-input").fill("binary_sensor.bedroom_one_pet_occupancy")
            panel.locator("#btn-add-pet-entity").click()
            assert panel.locator(".del-pet-entity").count() == 1

            # Add a shade cover chip
            panel.locator("#add-shade-entity-input").fill("cover.bedroom_one_shade")
            panel.locator("#btn-add-shade-entity").click()
            assert panel.locator(".del-shade-entity").count() == 1

            # Switch lighting mode to Stay Off in header bar
            light_mode = panel.locator("#sel-room-lighting-mode")
            light_mode.wait_for(state="visible", timeout=5000)
            light_mode.select_option("Stay Off")
            page.wait_for_function("() => window.__ACTION_PAYLOADS__.length > 0", timeout=5000)
            action_payload = page.evaluate("() => window.__ACTION_PAYLOADS__[0]")
            assert action_payload["action"] == "set_lighting_mode"
            assert action_payload["mode"] == "Stay Off"

            # Optional screenshot capture for PR visual verification
            shot_path = os.environ.get("PDD_SCREENSHOT_PATH", "").strip()
            if shot_path:
                page.set_viewport_size({"width": 1280, "height": 1500})
                page.evaluate(
                    """() => {
                        const p = document.querySelector('presence-detection-designer-panel');
                        if (p && p.shadowRoot) {
                            p.shadowRoot.querySelectorAll('*').forEach((el) => {
                                if (el.scrollTop > 0) el.scrollTop = 0;
                            });
                        }
                    }"""
                )
                page.screenshot(path=shot_path, full_page=True)

            # Save and verify payload includes room_role, pet_entities, and shade_entities
            panel.locator("#btn-save-room").click()
            page.wait_for_function("() => window.__SAVED_PAYLOADS__.length > 0", timeout=5000)
            saved = page.evaluate("() => window.__SAVED_PAYLOADS__[0]")
            assert saved["room_role"] == "sleep"
            assert saved["pet_entities"] == ["binary_sensor.bedroom_one_pet_occupancy"]
            assert saved["shade_entities"] == ["cover.bedroom_one_shade"]
            assert page_errors == []

            browser.close()
    finally:
        server.shutdown()
        server.server_close()
