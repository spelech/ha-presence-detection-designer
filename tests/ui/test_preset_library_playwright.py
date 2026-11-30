"""Playwright end-to-end browser tests for the Floorplan Studio Hardware Spec Library."""

from __future__ import annotations

import functools
import http.server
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
  <title>PDD Playwright Harness</title>
</head>
<body>
  <script>
    const customPresets = {};
    const builtinPresets = {
      tapo_c110_corner: {
        id: "tapo_c110_corner",
        name: "TP-Link Tapo C110 (Corner / Wall Mount)",
        label: "TP-Link Tapo C110 (Corner / Wall Mount)",
        category: "camera",
        device_type: "camera",
        fov_deg: 110,
        default_range_px: 560,
        range_ft: 35.4,
        builtin: true,
      },
      unifi_g5_turret_ultra: {
        id: "unifi_g5_turret_ultra",
        name: "UniFi Protect G5 Turret Ultra (102° FOV)",
        label: "UniFi G5 Turret Ultra (102° FOV)",
        manufacturer: "Ubiquiti",
        category: "camera",
        device_type: "camera",
        fov_deg: 102,
        default_range_px: 480,
        range_ft: 30.0,
        builtin: true,
      },
      philips_hue_motion: {
        id: "philips_hue_motion",
        name: "Philips Hue Indoor Motion Sensor (100° / 5m Zigbee PIR)",
        label: "Philips Hue Motion Sensor (100° / 5m)",
        manufacturer: "Philips Hue",
        category: "pir_motion",
        device_type: "pir_motion",
        fov_deg: 100,
        default_range_px: 260,
        range_ft: 16.4,
        cooldown_sec: 10,
        builtin: true,
      },
    };

    function mergedPresets() {
      return { ...builtinPresets, ...customPresets };
    }

    function slugify(s) {
      return String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
    }

    let floorplan = {
      version: 5,
      canvas: { width: 1000, height: 580 },
      floor_wall_segments: { main: [] },
      floors: [{ id: "main", name: "Main Floor", order: 0 }],
      rooms: [
        { id: "kitchen", name: "Kitchen", floor: "main", x: 250, y: 80, width: 280, height: 200, entryways: [] },
      ],
      cameras: [
        {
          id: "cam_kitchen",
          camera_entity: "camera.kitchen",
          name: "Kitchen Camera",
          floor: "main",
          host_room: "Kitchen",
          x: 270,
          y: 100,
          heading_deg: 45,
          fov_deg: 110,
          range_px: 400,
          sub_zones: [],
        },
      ],
      sensors: [
        {
          id: "pir_kitchen",
          entity_id: "binary_sensor.kitchen_motion",
          name: "Kitchen PIR",
          sensor_type: "pir_motion",
          floor: "main",
          host_room: "Kitchen",
          x: 300,
          y: 250,
          heading_deg: 315,
          fov_deg: 120,
          range_px: 315,
          cooldown_sec: 15,
        },
      ],
      ble_proxies: [],
      connections: [],
    };

    window.__PDD_MOCK_API__ = async (method, path, body) => {
      if (path.includes("/overview")) {
        return {
          rooms: [
            {
              entry_id: "room_kitchen",
              room_name: "Kitchen",
              occupancy_state: "vacant",
              probability_pct: 5.0,
              config: { room_name: "Kitchen", bayesian_observations: [], trigger_entities: [] },
              revisions: [],
            },
          ],
          global_settings: { custom_device_presets: customPresets },
          areas: [],
          entities: [],
          presets: {},
          device_presets: mergedPresets(),
          floorplan,
          compiled_topology: { rooms: {}, camera_coverage: {}, sensor_spillover: {} },
          spatial_inference: { rooms: {}, ekf_tracks: {} },
        };
      }
      if (path.includes("/floorplan")) {
        if (method === "POST" && body && body.floorplan) {
          floorplan = body.floorplan;
        }
        return {
          status: "ok",
          floorplan,
          device_presets: mergedPresets(),
          compiled_topology: { rooms: {}, camera_coverage: {}, sensor_spillover: {} },
        };
      }
      if (path.includes("/device_presets")) {
        if (method === "GET") {
          return { presets: mergedPresets(), custom_ids: Object.keys(customPresets) };
        }
        if (method === "POST") {
          if (body && body.action === "import") {
            const list = Array.isArray(body.presets) ? body.presets : Object.values(body.presets || {});
            for (const item of list) {
              const id = item.id || slugify(item.name || item.label);
              customPresets[id] = { ...item, id, label: item.label || item.name, builtin: false };
            }
            return { status: "ok", imported: list.length, presets: mergedPresets(), custom_ids: Object.keys(customPresets) };
          }
          const raw = (body && body.preset) || body || {};
          const id = raw.id || slugify(raw.name || raw.label);
          const saved = { ...raw, id, label: raw.label || raw.name, builtin: false };
          customPresets[id] = saved;
          return { status: "ok", preset: saved, presets: mergedPresets(), custom_ids: Object.keys(customPresets) };
        }
        if (method === "DELETE") {
          const url = new URL("http://localhost" + path);
          const id = url.searchParams.get("id") || (body && body.id);
          delete customPresets[id];
          return { status: "ok", deleted: id, presets: mergedPresets(), custom_ids: Object.keys(customPresets) };
        }
      }
      return { status: "ok" };
    };
  </script>
  <script type="module">
    import "/panel.js";
    const el = document.createElement("presence-detection-designer-panel");
    el._studioView = "floorplan";
    el._showFloorplanInspector = true;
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

    def log_message(self, format, *args):  # noqa: A002
        return


@pytest.fixture(scope="module")
def static_server_url():
    handler = functools.partial(_HarnessHandler, directory=str(STATIC_DIR))
    with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}/harness.html"
        finally:
            httpd.shutdown()


def test_hardware_spec_library_end_to_end_flows(static_server_url):
    """Verify Hardware Spec Library modal CRUD, search/filter, inspector save, and JSON import."""
    page_errors: list[str] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        page.goto(static_server_url, wait_until="networkidle")
        panel = page.locator("presence-detection-designer-panel")

        # 1. Open Hardware Spec Library from Floorplan Studio toolbar
        btn_library = panel.locator("#btn-fp-preset-library")
        btn_library.wait_for(state="visible", timeout=10000)
        btn_library.click()

        modal = panel.locator("#preset-library-backdrop")
        modal.wait_for(state="visible", timeout=5000)
        assert "Hardware Spec Library" in modal.inner_text()

        # 2. Filter to Cameras, search "UniFi", and Clone a built-in preset
        modal.locator('.preset-cat-btn[data-cat="camera"]').click()
        modal.locator("#preset-search-input").fill("UniFi")
        clone_btn = modal.locator('.btn-preset-edit[data-preset-id="unifi_g5_turret_ultra"]')
        clone_btn.wait_for(state="visible", timeout=5000)
        clone_btn.click()

        # Edit cloned preset into a custom Hikvision model and verify ft -> px conversion
        modal.locator("#preset-f-manufacturer").fill("Hikvision")
        modal.locator("#preset-f-name").fill("Hikvision ColorVu Turret")
        modal.locator("#preset-f-model").fill("DS-2CD2387G2")
        modal.locator("#preset-f-fov").fill("103")
        modal.locator("#preset-f-range-ft").fill("30")
        assert modal.locator("#preset-f-range-px").input_value() == "474"

        modal.locator("#btn-preset-save").click()
        modal.locator("#preset-search-input").fill("")
        custom_del = modal.locator('.btn-preset-delete[data-preset-id="hikvision_colorvu_turret"]')
        custom_del.wait_for(state="visible", timeout=5000)

        # 3. Bulk Import a JSON brand pack
        modal.locator("#btn-preset-toggle-import").click()
        modal.locator("#preset-import-json").fill(
            '[{"name":"Lutron Caseta PIR","category":"pir_motion","fov_deg":180,"range_ft":30,"cooldown_sec":15}]'
        )
        modal.locator("#btn-preset-import-run").click()
        modal.locator('.preset-cat-btn[data-cat="pir_motion"]').click()
        modal.locator('.btn-preset-delete[data-preset-id="lutron_caseta_pir"]').wait_for(
            state="visible", timeout=5000
        )

        # 4. Close modal and verify saved custom preset appears under My Saved Presets in Camera Inspector
        modal.locator("#btn-preset-close").click()
        modal.wait_for(state="detached", timeout=5000)

        cam_preset_select = panel.locator("#fp-cam-preset-select")
        cam_preset_select.wait_for(state="visible", timeout=5000)
        assert "My Saved Presets" in cam_preset_select.inner_html()
        cam_preset_select.select_option("hikvision_colorvu_turret")
        assert panel.locator('.fp-cam-field[data-key="fov_deg"]').input_value() == "103"

        # 5. One-click "Save as Preset" from Sensor Inspector opens pre-filled modal & applies
        panel.locator("#btn-fp-save-sensor-preset").click()
        modal.wait_for(state="visible", timeout=5000)
        assert "Save Preset & Apply" in modal.locator("#btn-preset-save").inner_text()
        modal.locator("#preset-f-name").fill("Kitchen Custom PIR")
        modal.locator("#btn-preset-save").click()
        modal.wait_for(state="detached", timeout=5000)
        assert panel.locator("#fp-sensor-preset-select").input_value() == "kitchen_custom_pir"

        # 6. Delete a custom preset
        panel.locator("#btn-fp-preset-library").click()
        modal.wait_for(state="visible", timeout=5000)
        modal.locator('.preset-cat-btn[data-cat="all"]').click()
        modal.locator('.btn-preset-delete[data-preset-id="lutron_caseta_pir"]').click()
        modal.locator('.btn-preset-delete[data-preset-id="lutron_caseta_pir"]').wait_for(
            state="detached", timeout=5000
        )

        browser.close()

    assert page_errors == [], f"Unexpected browser page errors: {page_errors}"
