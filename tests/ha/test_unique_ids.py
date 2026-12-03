"""Every entity the pre-rewrite integration made is still made, unchanged.

``EXPECTED`` is what the pre-rewrite code (``grenton.py``'s ``list_modules`` and
the old platforms, last at commit e3abde5) produces for the synthetic
``tests/fixtures/om.lua``, worked out by reading that code, not by running the
new one. Its parser only kept a line containing exactly `` = OBJECT:new(``,
with no ``--`` on it, whose very next line contains ``-- NAME``, so it missed
``THE0002`` (double spaces), ``DOU0002`` (tab before ``(``), ``DOU0004`` (tab
before ``=``), ``DIN0002`` (no name) and ``DOU0005`` (swallowed as
``DIN0002``'s name line). The new code makes those too: additions, not
mismatches. Entity names were ``<name>`` (switch, climate), ``<name>_<channel>``
(light) and ``<name> Temperature|Light`` (sensor), with no device prefix.
"""

from __future__ import annotations

from homeassistant.const import ATTR_FRIENDLY_NAME, ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import DOMAIN

# (platform, unique ID) → (entity_id, friendly name, unit or None)
EXPECTED: dict[tuple[str, str], tuple[str, str, str | None]] = {
    ("climate", "THE0001"): ("climate.thermostat_living", "Thermostat_Living", None),
    ("switch", "DOU0001"): ("switch.relay_hall", "Relay_Hall", None),
    ("switch", "DOU0003"): (
        "switch.x100000001_dout_03",
        "x100000001_DOUT_03",
        None,
    ),
    ("light", "LED0001_r"): (
        "light.x100000003_ledrgb_01_r",
        "x100000003_LEDRGB_01_r",
        None,
    ),
    ("light", "LED0001_g"): (
        "light.x100000003_ledrgb_01_g",
        "x100000003_LEDRGB_01_g",
        None,
    ),
    ("light", "LED0001_b"): (
        "light.x100000003_ledrgb_01_b",
        "x100000003_LEDRGB_01_b",
        None,
    ),
    ("light", "LED0001_w"): (
        "light.x100000003_ledrgb_01_w",
        "x100000003_LEDRGB_01_w",
        None,
    ),
    ("sensor", "PAN0001"): (
        "sensor.temp_air_hall_temperature",
        "TEMP_AIR_Hall Temperature",
        "°C",
    ),
    ("sensor", "PAN0002"): (
        "sensor.touch4b_hall_panelsenslight_01_light",
        "Touch4B_Hall_PANELSENSLIGHT_01 Light",
        "%",
    ),
    ("sensor", "ONE0001"): (
        "sensor.temp_floor_temperature",
        "TEMP_Floor Temperature",
        "°C",
    ),
}


async def test_legacy_entities_unchanged(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    for (platform, unique_id), (entity_id, name, unit) in EXPECTED.items():
        assert registry.async_get_entity_id(platform, DOMAIN, unique_id) == entity_id
        entry = registry.async_get(entity_id)
        assert entry.device_id is None
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.attributes[ATTR_FRIENDLY_NAME] == name
        assert state.attributes.get(ATTR_UNIT_OF_MEASUREMENT) == unit


async def test_legacy_unique_ids_stay_on_their_platform(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """No legacy unique ID is also claimed by another platform's entity."""
    legacy = {unique_id: platform for platform, unique_id in EXPECTED}
    for entry in er.async_entries_for_config_entry(
        er.async_get(hass), loaded_entry.entry_id
    ):
        if entry.unique_id in legacy:
            assert entry.domain == legacy[entry.unique_id]
