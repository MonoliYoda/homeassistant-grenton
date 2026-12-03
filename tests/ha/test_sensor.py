"""Sensors: legacy names and units, temperature device class, numeric states."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.sensor import (
    ATTR_STATE_CLASS,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from tests.lib.fake_clu import FakeClu

# unique ID → (entity_id, friendly name, unit, device class, state)
EXPECTED = {
    "PAN0001": (
        "sensor.temp_air_hall_temperature",
        "TEMP_AIR_Hall Temperature",
        "°C",
        SensorDeviceClass.TEMPERATURE,
        "21.5",
    ),
    "PAN0002": (
        "sensor.touch4b_hall_panelsenslight_01_light",
        "Touch4B_Hall_PANELSENSLIGHT_01 Light",
        "%",
        None,
        "40",
    ),
    "ONE0001": (
        "sensor.temp_floor_temperature",
        "TEMP_Floor Temperature",
        "°C",
        SensorDeviceClass.TEMPERATURE,
        "19.25",
    ),
}


async def test_sensors(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    registry = er.async_get(hass)
    sensors = [
        e
        for e in er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
        if e.domain == SENSOR_DOMAIN
    ]
    assert {e.unique_id for e in sensors} == set(EXPECTED)
    for unique_id, (entity_id, name, unit, device_class, value) in EXPECTED.items():
        assert registry.async_get_entity_id(SENSOR_DOMAIN, "grenton", unique_id) == (
            entity_id
        )
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == value
        assert state.attributes[ATTR_FRIENDLY_NAME] == name
        assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == unit
        assert state.attributes.get(ATTR_DEVICE_CLASS) == device_class
        assert state.attributes[ATTR_STATE_CLASS] == SensorStateClass.MEASUREMENT


async def test_sensor_reads_only_its_value(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    pairs = loaded_entry.runtime_data.coordinator.pairs
    assert {p for p in pairs if p[0] in EXPECTED} == {(uid, 0) for uid in EXPECTED}


async def test_state_follows_poll(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["PAN0001"][0] = 22
    fake_clu.objects["ONE0001"][0] = None
    fake_clu.objects["PAN0002"][0] = "not a number"
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.temp_air_hall_temperature").state == "22"
    # nil, or anything that is not a number, is "no value".
    assert hass.states.get("sensor.temp_floor_temperature").state == STATE_UNKNOWN
    assert (
        hass.states.get("sensor.touch4b_hall_panelsenslight_01_light").state
        == STATE_UNKNOWN
    )
