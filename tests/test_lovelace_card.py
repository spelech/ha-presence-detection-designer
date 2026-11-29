"""Tests for the built-in PDD Lovelace presence card and auto-registration."""

from __future__ import annotations

import pathlib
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
