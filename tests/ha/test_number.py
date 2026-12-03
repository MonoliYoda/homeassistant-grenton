"""Numbers: every AnalogOUT not chosen as a fan, 0-10 V, ``set(0, v)``."""

from __future__ import annotations

from homeassistant.components.number import (
    ATTR_MAX,
    ATTR_MIN,
    ATTR_STEP,
    ATTR_VALUE,
    SERVICE_SET_VALUE,
)
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import DOMAIN
from tests.ha.conftest import wait_for
from tests.lib.fake_clu import Call, FakeClu

# unique ID (the object id) → (entity_id, friendly name); the fixture's AnalogOUTs.
EXPECTED = {
    "ANA0001": ("number.ventilation", "Ventilation"),
    "ANA0002": ("number.x100000004_analogout_02", "x100000004_AnalogOUT_02"),
}


async def test_one_number_per_analog_output(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    numbers = [
        e
        for e in er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
        if e.domain == NUMBER_DOMAIN
    ]
    assert {e.unique_id for e in numbers} == set(EXPECTED)
    for unique_id, (entity_id, name) in EXPECTED.items():
        assert registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, unique_id) == (
            entity_id
        )
        state = hass.states.get(entity_id)
        assert state.attributes[ATTR_FRIENDLY_NAME] == name
        assert state.attributes[ATTR_UNIT_OF_MEASUREMENT] == "V"
        assert state.attributes[ATTR_DEVICE_CLASS] == "voltage"
        assert state.attributes[ATTR_MIN] == 0
        assert state.attributes[ATTR_MAX] == 10
        assert state.attributes[ATTR_STEP] == 0.1
    assert hass.states.get("number.ventilation").state == "0.0"
    assert hass.states.get("number.x100000004_analogout_02").state == "2.5"


async def test_subscribes_only_the_value(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    pairs = loaded_entry.runtime_data.coordinator.pairs
    assert sorted(p for p in pairs if p[0] in EXPECTED) == [
        ("ANA0001", 0),
        ("ANA0002", 0),
    ]


async def test_state_follows_push(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.set_value("ANA0002", 0, 7.3)
    await wait_for(
        hass, lambda: hass.states.get("number.x100000004_analogout_02").state == "7.3"
    )

    fake_clu.set_value("ANA0002", 0, None)
    await wait_for(
        hass,
        lambda: (
            hass.states.get("number.x100000004_analogout_02").state == STATE_UNKNOWN
        ),
    )


async def test_set_value(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    for value, lua in ((4.5, "4.5"), (10, "10"), (0, "0")):
        await hass.services.async_call(
            NUMBER_DOMAIN,
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: "number.ventilation", ATTR_VALUE: value},
            blocking=True,
        )
        assert fake_clu.calls[-1] == Call("ANA0001", "set", [0, value])
        assert hass.states.get("number.ventilation").state == str(float(value))
        sent = [r.lua for r in fake_clu.requests if r.lua and ":set(" in r.lua]
        assert sent[-1] == f"ANA0001:set(0, {lua})"
