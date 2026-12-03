"""Binary sensors: every digital input (DIN), on while closed."""

from __future__ import annotations

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import DOMAIN
from tests.ha.conftest import wait_for
from tests.lib.fake_clu import FakeClu

# unique ID (the object id) → (entity_id, friendly name, state); the fixture's DINs.
EXPECTED = {
    "DIN0001": ("binary_sensor.button_hall", "Button_Hall", STATE_OFF),
    # No NAME comment in om.lua: named by its id.
    "DIN0002": ("binary_sensor.din0002", "DIN0002", STATE_ON),
}
HALL = "binary_sensor.button_hall"


async def test_one_binary_sensor_per_din(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    binary_sensors = [
        e
        for e in er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
        if e.domain == BINARY_SENSOR_DOMAIN
    ]
    assert {e.unique_id for e in binary_sensors} == set(EXPECTED)
    for unique_id, (entity_id, name, value) in EXPECTED.items():
        found = registry.async_get_entity_id(BINARY_SENSOR_DOMAIN, DOMAIN, unique_id)
        assert found == entity_id
        assert registry.async_get(entity_id).disabled_by is None
        state = hass.states.get(entity_id)
        assert state.state == value
        assert state.attributes[ATTR_FRIENDLY_NAME] == name
        assert ATTR_DEVICE_CLASS not in state.attributes


async def test_subscribes_value_only(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    pairs = loaded_entry.runtime_data.coordinator.pairs
    assert {p for p in pairs if p[0] in EXPECTED} == {(uid, 0) for uid in EXPECTED}


async def test_state_follows_push(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.set_value("DIN0001", 0, 1)
    await wait_for(hass, lambda: hass.states.get(HALL).state == STATE_ON)

    fake_clu.set_value("DIN0001", 0, 0)
    await wait_for(hass, lambda: hass.states.get(HALL).state == STATE_OFF)

    fake_clu.set_value("DIN0001", 0, True)
    await wait_for(hass, lambda: hass.states.get(HALL).state == STATE_ON)

    # nil, or anything that is not a number or boolean, is "no value".
    fake_clu.set_value("DIN0001", 0, None)
    await wait_for(hass, lambda: hass.states.get(HALL).state == STATE_UNKNOWN)

    fake_clu.set_value("DIN0001", 0, 1)
    await wait_for(hass, lambda: hass.states.get(HALL).state == STATE_ON)
    fake_clu.set_value("DIN0001", 0, "closed")
    await wait_for(hass, lambda: hass.states.get(HALL).state == STATE_UNKNOWN)
