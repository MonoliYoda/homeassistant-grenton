"""Smoke test for the Home Assistant suite: the HA test stack finds the integration."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration


async def test_manifest_loads(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    integration = await async_get_integration(hass, "grenton")

    assert integration.domain == "grenton"
    assert not integration.is_built_in
    assert integration.config_flow
