"""Sensors: legacy names and units, temperature device class, numeric states.

Plus voltages (class 12): analog inputs by default, supply voltages as
disabled diagnostics.
"""

from __future__ import annotations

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
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import DOMAIN
from tests.ha.conftest import wait_for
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
    # Class 12 on the analog module: analog inputs, named by the object alone.
    "ANA0003": (
        "sensor.x100000004_analogin_01",
        "x100000004_AnalogIN_01",
        "V",
        SensorDeviceClass.VOLTAGE,
        "4.25",
    ),
    "ANA0004": (
        "sensor.x100000004_analogin_02",
        "x100000004_AnalogIN_02",
        "V",
        SensorDeviceClass.VOLTAGE,
        "0",
    ),
}

# Class 12 on any other module: supply voltages, unique ID → entity_id.
SUPPLY_VOLTAGES = {
    "POW0001": "sensor.x100000001_powersupplyvoltage_01",
    "POW0002": "sensor.x100000002_powersupplyvoltage_01",
    "POW0003": "sensor.x100000003_powersupplyvoltage_01",
    "POW0005": "sensor.touch4b_hall_powersupplyvoltage_01",
    "POW0006": "sensor.x100000006_powersupplyvoltage_01",
}


async def test_sensors(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    registry = er.async_get(hass)
    sensors = [
        e
        for e in er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
        if e.domain == SENSOR_DOMAIN
    ]
    assert {e.unique_id for e in sensors} == set(EXPECTED) | set(SUPPLY_VOLTAGES)
    for unique_id, (entity_id, name, unit, device_class, value) in EXPECTED.items():
        assert registry.async_get_entity_id(SENSOR_DOMAIN, "grenton", unique_id) == (
            entity_id
        )
        assert registry.async_get(entity_id).entity_category is None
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


async def test_supply_voltages_are_disabled_diagnostics(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    for unique_id, entity_id in SUPPLY_VOLTAGES.items():
        assert registry.async_get_entity_id(SENSOR_DOMAIN, DOMAIN, unique_id) == (
            entity_id
        )
        entry = registry.async_get(entity_id)
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert entry.entity_category is EntityCategory.DIAGNOSTIC
        assert entry.original_device_class == SensorDeviceClass.VOLTAGE
        assert entry.unit_of_measurement == "V"
        assert hass.states.get(entity_id) is None
    # Disabled entities are never added, so nothing subscribes to them.
    pairs = loaded_entry.runtime_data.coordinator.pairs
    assert not {p for p in pairs if p[0] in SUPPLY_VOLTAGES}


async def test_enabled_supply_voltage_reads_its_value(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    entity_id = SUPPLY_VOLTAGES["POW0002"]
    fake_clu.objects["POW0002"] = {0: 23.9}
    er.async_get(hass).async_update_entity(entity_id, disabled_by=None)
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "23.9"
    assert state.attributes[ATTR_FRIENDLY_NAME] == "x100000002_PowerSupplyVoltage_01"
    assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == "V"
    assert ("POW0002", 0) in loaded_entry.runtime_data.coordinator.pairs

    fake_clu.set_value("POW0002", 0, 22.5)
    await wait_for(hass, lambda: hass.states.get(entity_id).state == "22.5")


async def test_state_follows_push(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["PAN0001"][0] = 22
    fake_clu.objects["ONE0001"][0] = None
    fake_clu.objects["ANA0003"][0] = 7.5
    fake_clu.set_value("PAN0002", 0, "not a number")
    await wait_for(
        hass,
        lambda: hass.states.get("sensor.temp_air_hall_temperature").state == "22",
    )

    assert hass.states.get("sensor.x100000004_analogin_01").state == "7.5"

    assert hass.states.get("sensor.temp_air_hall_temperature").state == "22"
    # nil, or anything that is not a number, is "no value".
    assert hass.states.get("sensor.temp_floor_temperature").state == STATE_UNKNOWN
    assert (
        hass.states.get("sensor.touch4b_hall_panelsenslight_01_light").state
        == STATE_UNKNOWN
    )
