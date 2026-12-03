"""Fans: AnalogOUTs chosen in the options, 10-100 % as 1-10 V, Off as 0 V."""

from __future__ import annotations

import pytest
from homeassistant.components.fan import (
    ATTR_PERCENTAGE,
    ATTR_PERCENTAGE_STEP,
    SERVICE_SET_PERCENTAGE,
)
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import CONF_FANS, DOMAIN
from tests.ha.conftest import CLU_SERIAL, ENTRY_DATA, wait_for
from tests.lib.fake_clu import FakeClu
from tests.lib.fake_tftp import FakeTftp

FAN = "fan.ventilation"
"""ANA0001 ("Ventilation"), chosen as a fan; ANA0002 stays a number."""


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """The usual entry, with ANA0001 chosen as a fan."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=CLU_SERIAL,
        data=dict(ENTRY_DATA),
        options={CONF_FANS: ["ANA0001"]},
    )
    entry.add_to_hass(hass)
    return entry


def _sent_sets(fake_clu: FakeClu) -> list[str]:
    return [r.lua for r in fake_clu.requests if r.lua and ":set(" in r.lua]


async def _call(hass: HomeAssistant, service: str, **data: object) -> None:
    await hass.services.async_call(
        FAN_DOMAIN, service, {ATTR_ENTITY_ID: FAN, **data}, blocking=True
    )


async def test_chosen_output_is_a_fan_not_a_number(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    assert registry.async_get_entity_id(FAN_DOMAIN, DOMAIN, "ANA0001") == FAN
    assert registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, "ANA0001") is None
    assert registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, "ANA0002") == (
        "number.x100000004_analogout_02"
    )
    fans = [
        e
        for e in er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
        if e.domain == FAN_DOMAIN
    ]
    assert [e.unique_id for e in fans] == ["ANA0001"]

    state = hass.states.get(FAN)
    assert state.attributes[ATTR_FRIENDLY_NAME] == "Ventilation"
    assert state.attributes[ATTR_PERCENTAGE_STEP] == 10
    # The fixture output is at 0 V: handed back to the unit's own panel.
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_PERCENTAGE] == 0


async def test_set_percentage(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    await _call(hass, SERVICE_SET_PERCENTAGE, **{ATTR_PERCENTAGE: 40})
    state = hass.states.get(FAN)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] == 40

    # Between steps rounds up to the next one; never below 10 %.
    await _call(hass, SERVICE_SET_PERCENTAGE, **{ATTR_PERCENTAGE: 45})
    await _call(hass, SERVICE_SET_PERCENTAGE, **{ATTR_PERCENTAGE: 1})
    await _call(hass, SERVICE_SET_PERCENTAGE, **{ATTR_PERCENTAGE: 100})
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 100

    await _call(hass, SERVICE_SET_PERCENTAGE, **{ATTR_PERCENTAGE: 0})
    assert hass.states.get(FAN).state == STATE_OFF

    assert _sent_sets(fake_clu) == [
        "ANA0001:set(0, 4)",
        "ANA0001:set(0, 5)",
        "ANA0001:set(0, 1)",
        "ANA0001:set(0, 10)",
        "ANA0001:set(0, 0)",
    ]


async def test_turn_on_restores_last_percentage(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    await _call(hass, SERVICE_TURN_ON)  # nothing set yet: 100 %
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 100

    await _call(hass, SERVICE_TURN_ON, **{ATTR_PERCENTAGE: 30})
    await _call(hass, SERVICE_TURN_OFF)
    assert hass.states.get(FAN).state == STATE_OFF

    await _call(hass, SERVICE_TURN_ON)
    state = hass.states.get(FAN)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] == 30

    assert _sent_sets(fake_clu) == [
        "ANA0001:set(0, 10)",
        "ANA0001:set(0, 3)",
        "ANA0001:set(0, 0)",
        "ANA0001:set(0, 3)",
    ]


async def test_state_follows_the_clu(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    """A change made on the CLU itself (its boost button) shows up."""
    fake_clu.set_value("ANA0001", 0, 10)
    await wait_for(hass, lambda: hass.states.get(FAN).state == STATE_ON)
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 100

    fake_clu.set_value("ANA0001", 0, 6.5)
    await wait_for(hass, lambda: hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 65)

    # Below 1 V is off: the unit follows its own panel.
    fake_clu.set_value("ANA0001", 0, 0.5)
    await wait_for(hass, lambda: hass.states.get(FAN).state == STATE_OFF)
    assert hass.states.get(FAN).attributes[ATTR_PERCENTAGE] == 0

    fake_clu.set_value("ANA0001", 0, None)
    await wait_for(hass, lambda: hass.states.get(FAN).state == STATE_UNKNOWN)


async def test_options_flow_moves_outputs_between_platforms(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    fake_tftp: FakeTftp,
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title=CLU_SERIAL, data=dict(ENTRY_DATA))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    assert registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, "ANA0001")

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    selector = next(
        value for key, value in result["data_schema"].schema.items() if key == CONF_FANS
    )
    assert [(o["value"], o["label"]) for o in selector.config["options"]] == [
        ("ANA0001", "Ventilation"),
        ("ANA0002", "x100000004_AnalogOUT_02"),
    ]
    assert selector.config["multiple"] is True

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_FANS: ["ANA0001"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()

    # Saving reloaded the entry: ANA0001 is now a fan and its number is gone.
    assert entry.state is ConfigEntryState.LOADED
    assert entry.options == {CONF_FANS: ["ANA0001"]}
    assert registry.async_get_entity_id(FAN_DOMAIN, DOMAIN, "ANA0001") == FAN
    assert registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, "ANA0001") is None
    assert hass.states.get("number.ventilation") is None
    assert hass.states.get(FAN).state == STATE_OFF

    # And back again.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_FANS: []}
    )
    await hass.async_block_till_done()
    assert registry.async_get_entity_id(FAN_DOMAIN, DOMAIN, "ANA0001") is None
    assert registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, "ANA0001")
    assert hass.states.get(FAN) is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_options_flow_needs_a_loaded_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"
