"""Climate: the pre-rewrite mode/preset mapping, read from the coordinator."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    PRESET_AWAY,
    PRESET_HOME,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from tests.lib.fake_clu import Call, FakeClu

LIVING = "climate.thermostat_living"
BEDROOM = "climate.thermostat_bedroom"

# Thermostat features: PointValue, HolidayValue, State, Mode, TargetTemp,
# ControlOut, CurrentTemp.
POINT, HOLIDAY, STATE, MODE, TARGET, OUT, CURRENT = 3, 4, 6, 8, 12, 13, 14


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def _call(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN, service, {ATTR_ENTITY_ID: LIVING, **data}, blocking=True
    )


async def test_unique_ids_and_names(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    assert registry.async_get_entity_id(CLIMATE_DOMAIN, "grenton", "THE0001") == LIVING
    assert registry.async_get_entity_id(CLIMATE_DOMAIN, "grenton", "THE0002") == (
        BEDROOM
    )
    assert hass.states.get(LIVING).attributes[ATTR_FRIENDLY_NAME] == (
        "Thermostat_Living"
    )


async def test_initial_states(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    # THE0001: on, mode 0, calling for heat.
    living = hass.states.get(LIVING)
    assert living.state == HVACMode.HEAT
    assert living.attributes[ATTR_HVAC_ACTION] == HVACAction.HEATING
    assert living.attributes[ATTR_PRESET_MODE] == PRESET_HOME
    assert living.attributes[ATTR_TEMPERATURE] == 21.5
    assert living.attributes[ATTR_CURRENT_TEMPERATURE] == 20.5
    # THE0002: off.
    bedroom = hass.states.get(BEDROOM)
    assert bedroom.state == HVACMode.OFF
    assert bedroom.attributes[ATTR_HVAC_ACTION] == HVACAction.OFF
    assert bedroom.attributes[ATTR_TEMPERATURE] == 20
    assert bedroom.attributes[ATTR_CURRENT_TEMPERATURE] == 19.5


@pytest.mark.parametrize(
    ("mode", "hvac_mode", "preset", "target"),
    [
        (0, HVACMode.HEAT, PRESET_HOME, 21.5),  # PointValue
        (1, HVACMode.AUTO, PRESET_AWAY, 16.0),  # holiday: TargetTemp
        (2, HVACMode.AUTO, PRESET_HOME, 16.0),  # auto: TargetTemp
    ],
)
async def test_mode_mapping(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    mode: int,
    hvac_mode: HVACMode,
    preset: str,
    target: float,
) -> None:
    fake_clu.objects["THE0001"].update({MODE: mode, TARGET: 16.0, OUT: 0})
    await _refresh(hass, loaded_entry)

    state = hass.states.get(LIVING)
    assert state.state == hvac_mode
    assert state.attributes[ATTR_PRESET_MODE] == preset
    assert state.attributes[ATTR_TEMPERATURE] == target
    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.IDLE


async def test_unmapped_mode_keeps_last_mode_and_preset(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["THE0001"].update({MODE: 1, TARGET: 16.0})
    await _refresh(hass, loaded_entry)
    fake_clu.objects["THE0001"][MODE] = 3  # heat-up
    await _refresh(hass, loaded_entry)

    state = hass.states.get(LIVING)
    assert state.state == HVACMode.AUTO
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_AWAY
    # Outside modes 1 and 2 the target shown is the PointValue.
    assert state.attributes[ATTR_TEMPERATURE] == 21.5


async def test_off_keeps_preset(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["THE0001"].update({MODE: 1})
    await _refresh(hass, loaded_entry)
    fake_clu.objects["THE0001"][STATE] = 0
    await _refresh(hass, loaded_entry)

    state = hass.states.get(LIVING)
    assert state.state == HVACMode.OFF
    assert state.attributes[ATTR_HVAC_ACTION] == HVACAction.OFF
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_AWAY


async def test_no_state_is_unknown(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["THE0001"][STATE] = None
    await _refresh(hass, loaded_entry)

    assert hass.states.get(LIVING).state == "unknown"


async def test_set_temperature_in_heat(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 22.5})

    assert fake_clu.calls == [Call("THE0001", "set", [POINT, 22.5])]
    assert hass.states.get(LIVING).attributes[ATTR_TEMPERATURE] == 22.5


async def test_set_temperature_when_away_sets_holiday_value(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["THE0001"].update({MODE: 1, TARGET: 16.0})
    await _refresh(hass, loaded_entry)

    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 15})

    assert fake_clu.calls == [Call("THE0001", "set", [HOLIDAY, 15.0])]


async def test_set_temperature_in_auto_switches_to_heat(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["THE0001"].update({MODE: 2, TARGET: 16.0})
    await _refresh(hass, loaded_entry)

    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 23})

    assert fake_clu.calls == [
        Call("THE0001", "set", [STATE, 1]),
        Call("THE0001", "set", [MODE, 0]),
        Call("THE0001", "execute", [6]),
        Call("THE0001", "set", [POINT, 23.0]),
    ]
    state = hass.states.get(LIVING)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_TEMPERATURE] == 23


@pytest.mark.parametrize(
    ("hvac_mode", "calls"),
    [
        (HVACMode.OFF, [Call("THE0001", "set", [STATE, 0])]),
        (
            HVACMode.HEAT,
            [
                Call("THE0001", "set", [STATE, 1]),
                Call("THE0001", "set", [MODE, 0]),
                Call("THE0001", "execute", [6]),
            ],
        ),
        (
            HVACMode.AUTO,
            [
                Call("THE0001", "set", [STATE, 1]),
                Call("THE0001", "set", [MODE, 2]),
                Call("THE0001", "execute", [6]),
            ],
        ),
    ],
)
async def test_set_hvac_mode(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    hvac_mode: HVACMode,
    calls: list[Call],
) -> None:
    await _call(hass, SERVICE_SET_HVAC_MODE, **{ATTR_HVAC_MODE: hvac_mode})

    assert fake_clu.calls == calls
    assert hass.states.get(LIVING).state == hvac_mode


@pytest.mark.parametrize(("preset", "command"), [(PRESET_AWAY, 5), (PRESET_HOME, 6)])
async def test_set_preset_mode(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    preset: str,
    command: int,
) -> None:
    await _call(hass, SERVICE_SET_PRESET_MODE, **{ATTR_PRESET_MODE: preset})

    assert fake_clu.calls == [Call("THE0001", "execute", [command])]


async def test_turn_on_and_off(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    await _call(hass, SERVICE_TURN_OFF)
    assert fake_clu.calls == [Call("THE0001", "set", [STATE, 0])]
    assert hass.states.get(LIVING).state == HVACMode.OFF

    await _call(hass, SERVICE_TURN_ON)
    assert fake_clu.calls[-1] == Call("THE0001", "set", [STATE, 1])
    assert hass.states.get(LIVING).state == HVACMode.HEAT
