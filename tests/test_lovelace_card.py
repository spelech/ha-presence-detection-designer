"""Tests for the built-in PDD Lovelace presence card and auto-registration."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.presence_detection_designer import (
    DOMAIN,
    PANEL_REGISTERED,
    VIEWS_REGISTERED,
    _async_ensure_panel_and_views_locked,
)


def test_pdd_presence_card_asset_exists_and_registers_element() -> None:
    """Verify the Lovelace card JS asset is bundled and registers custom:pdd-presence-card."""
    card_path = (
        pathlib.Path(__file__).resolve().parent.parent
        / "custom_components"
        / "presence_detection_designer"
        / "static"
        / "pdd-presence-card.js"
    )
    assert card_path.is_file(), "pdd-presence-card.js must be bundled in static/"
    content = card_path.read_text(encoding="utf-8")
    assert 'CARD_TAG = "pdd-presence-card"' in content
    assert "customElements.define(CARD_TAG" in content
    assert "window.customCards" in content
    assert "presence_detection_designer/floorplan" in content


@pytest.mark.asyncio
async def test_panel_setup_registers_lovelace_card_extra_js_url() -> None:
    """Verify sidebar panel setup also registers pdd-presence-card.js via add_extra_js_url."""
    domain_data = {VIEWS_REGISTERED: True}
    hass = SimpleNamespace(data={DOMAIN: domain_data})
    registered_panels: list[dict] = []
    removed_panels: list[tuple] = []
    extra_urls: list[tuple] = []

    def fake_register_panel(**kwargs) -> None:
        registered_panels.append(kwargs)

    def fake_remove_panel(h, url_path, warn_if_unknown=True) -> None:
        removed_panels.append((h, url_path, warn_if_unknown))

    def fake_add_extra_js_url(h, url: str) -> None:
        extra_urls.append((h, url))

    fake_frontend = SimpleNamespace(
        async_register_built_in_panel=fake_register_panel,
        async_remove_panel=fake_remove_panel,
        add_extra_js_url=fake_add_extra_js_url,
    )
    fake_loader = SimpleNamespace(
        async_get_integration=AsyncMock(return_value=SimpleNamespace(version="9.9.9"))
    )

    with patch.dict(
        "sys.modules",
        {
            "homeassistant.components.frontend": fake_frontend,
            "homeassistant.loader": fake_loader,
        },
    ):
        await _async_ensure_panel_and_views_locked(hass, domain_data)

    assert len(registered_panels) == 1
    assert extra_urls == [
        (hass, "/presence_detection_designer/static/pdd-presence-card.js?v=9.9.9")
    ]
    assert domain_data[PANEL_REGISTERED] == "9.9.9"


@pytest.mark.asyncio
async def test_panel_setup_tolerates_add_extra_js_url_failure() -> None:
    """Verify panel registration still succeeds if add_extra_js_url raises."""
    domain_data = {VIEWS_REGISTERED: True}
    hass = SimpleNamespace(data={DOMAIN: domain_data})
    registered_panels: list[dict] = []

    def fake_register_panel(**kwargs) -> None:
        registered_panels.append(kwargs)

    def fake_remove_panel(h, url_path, warn_if_unknown=True) -> None:
        pass

    def failing_add_extra_js_url(h, url: str) -> None:
        raise RuntimeError("frontend unavailable")

    fake_frontend = SimpleNamespace(
        async_register_built_in_panel=fake_register_panel,
        async_remove_panel=fake_remove_panel,
        add_extra_js_url=failing_add_extra_js_url,
    )
    fake_loader = SimpleNamespace(
        async_get_integration=AsyncMock(return_value=SimpleNamespace(version="9.9.9"))
    )

    with patch.dict(
        "sys.modules",
        {
            "homeassistant.components.frontend": fake_frontend,
            "homeassistant.loader": fake_loader,
        },
    ):
        await _async_ensure_panel_and_views_locked(hass, domain_data)

    assert len(registered_panels) == 1
    assert domain_data[PANEL_REGISTERED] == "9.9.9"


def test_pdd_presence_card_conclusion_hmm_and_private_ble_fallback() -> None:
    """Verify conclusion falls back to HMM occupancy when EKF is null/0 and Private BLE drawer fallback."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    card_path = (
        pathlib.Path(__file__).resolve().parent.parent
        / "custom_components"
        / "presence_detection_designer"
        / "static"
        / "pdd-presence-card.js"
    )
    js_harness = f"""
const fs = require("fs");
const assert = require("assert");

class FakeEl {{
  constructor(tag) {{
    this.tagName = tag;
    this.children = [];
    this.textContent = "";
    this.className = "";
    this._innerHTML = "";
    this.classList = {{ toggle: () => {{}} }};
    this._listeners = {{}};
  }}
  setAttribute() {{}}
  appendChild(ch) {{ this.children.push(ch); return ch; }}
  addEventListener(ev, fn) {{ this._listeners[ev] = fn; }}
  querySelector(sel) {{
    if (!this._selectors) this._selectors = {{}};
    if (!this._selectors[sel]) this._selectors[sel] = new FakeEl(sel);
    return this._selectors[sel];
  }}
  set innerHTML(v) {{ this._innerHTML = String(v); }}
  get innerHTML() {{ return this._innerHTML; }}
}}

global.HTMLElement = class {{
  constructor() {{
    this.shadowRoot = new FakeEl("shadow");
  }}
  attachShadow() {{ return this.shadowRoot; }}
  dispatchEvent() {{}}
}};
global.document = {{
  createElement: (tag) => new FakeEl(tag),
  createElementNS: (_ns, tag) => new FakeEl(tag),
}};
global.window = {{ customCards: [] }};
const registry = new Map();
global.customElements = {{
  get: (name) => registry.get(name),
  define: (name, cls) => registry.set(name, cls),
}};

const src = fs.readFileSync({json.dumps(str(card_path))}, "utf8");
eval(src);

const Card = registry.get("pdd-presence-card");
assert(Card, "pdd-presence-card must register");

// 1) EKF null/0.0 with HMM occupied_confirmed room -> shows Master Bedroom + auto-selects upstairs
const card = new Card();
card._floorplan = {{
  floors: [{{ id: "main", name: "Main" }}, {{ id: "upstairs", name: "Upstairs" }}],
  rooms: [{{ id: "master_bedroom", name: "Master Bedroom", floor: "upstairs", x: 0, y: 0, width: 100, height: 100 }}],
}};
card._selectedFloor = "main";
card.setConfig({{
  person_name: "Steve",
  ble_area: "sensor.resident_a_phone_ble_area",
  ble_distance: "sensor.resident_a_phone_ble_distance",
}});
card.hass = {{
  states: {{
    "sensor.house_occupant_count": {{ state: "1", attributes: {{ occupancy_mode: "occupied" }} }},
    "sensor.master_bedroom_occupancy_probability": {{
      state: "96.4",
      attributes: {{
        friendly_name: "Master Bedroom Occupancy Probability",
        occupancy_state: "occupied_confirmed",
        ekf_room_probability_pct: 0.0,
      }},
    }},
    "sensor.kitchen_occupancy_probability": {{
      state: "1.2",
      attributes: {{
        friendly_name: "Kitchen Occupancy Probability",
        occupancy_state: "vacant",
        ekf_room_probability_pct: null,
      }},
    }},
    "device_tracker.private_ble_device_cde674": {{ state: "home", attributes: {{}} }},
    "sensor.private_ble_device_cde674_estimated_distance": {{
      state: "4.2",
      attributes: {{ unit_of_measurement: "m" }},
    }},
  }},
}};
const concHtml1 = card.shadowRoot.querySelector(".conclusion").innerHTML;
assert(concHtml1.includes("Master Bedroom"), "Expected Master Bedroom in conclusion: " + concHtml1);
assert(concHtml1.includes("Occupied 96%"), "Expected Occupied 96% in conclusion: " + concHtml1);
assert(!concHtml1.includes("No Lock"), "Must not show No Lock when HMM is occupied: " + concHtml1);
assert.strictEqual(card._selectedFloor, "upstairs", "Expected floor auto-select to upstairs");

// Private BLE fallback in drawer
const drawerChildren = card.shadowRoot.querySelector(".ble-drawer").children;
assert(drawerChildren.some((d) => d.innerHTML.includes("home")), "Expected Private BLE home state");
assert(drawerChildren.some((d) => d.innerHTML.includes("4.2 m")), "Expected Private BLE distance");

// 2) EKF >= 15% still takes precedence
card.hass = {{
  states: {{
    "sensor.house_occupant_count": {{ state: "1", attributes: {{}} }},
    "sensor.master_bedroom_occupancy_probability": {{
      state: "96.4",
      attributes: {{
        friendly_name: "Master Bedroom Occupancy Probability",
        occupancy_state: "occupied_confirmed",
        ekf_room_probability_pct: 72.3,
      }},
    }},
  }},
}};
const concHtml2 = card.shadowRoot.querySelector(".conclusion").innerHTML;
assert(concHtml2.includes("EKF 72%"), "Expected EKF 72% when EKF is locked: " + concHtml2);

// 3) All rooms vacant -> Vacant / All Clear
card.hass = {{
  states: {{
    "sensor.house_occupant_count": {{ state: "0", attributes: {{}} }},
    "sensor.master_bedroom_occupancy_probability": {{
      state: "0.5",
      attributes: {{
        friendly_name: "Master Bedroom Occupancy Probability",
        occupancy_state: "vacant",
        ekf_room_probability_pct: null,
      }},
    }},
  }},
}};
const concHtml3 = card.shadowRoot.querySelector(".conclusion").innerHTML;
assert(concHtml3.includes("Vacant") && concHtml3.includes("All Clear"), "Expected Vacant/All Clear: " + concHtml3);
"""
    res = subprocess.run([node, "-e", js_harness], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
