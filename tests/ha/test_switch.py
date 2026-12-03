"""Switches: legacy unique IDs and names, state from the coordinator, writes."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.grenton.const import DOMAIN
from tests.lib.fake_clu import Call, FakeClu
from tests.lib.fake_tftp import FakeTftp

# Every DOUT in the fixture om.lua, by unique ID (the object id, as before the
# rewrite) → friendly name (the om.lua name, as before) and the entity_id a new
# install gets (the name, slugified, with no device prefix). DOU0009 is REMOVED.
EXPECTED = {
    "DOU0001": ("Relay_Hall", "switch.relay_hall"),
    "DOU0002": ("Pokój_Gościnny", "switch.pokoj_goscinny"),
    "DOU0003": ("x100000001_DOUT_03", "switch.x100000001_dout_03"),
    "DOU0004": ("x100000001_DOUT_04", "switch.x100000001_dout_04"),
    "DOU0005": ("Light_Porch", "switch.light_porch"),
}


def _entity_id(hass: HomeAssistant, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(SWITCH_DOMAIN, DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


async def test_unique_ids_and_names(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    entries = er.async_entries_for_config_entry(
        er.async_get(hass), loaded_entry.entry_id
    )
    switches = [e for e in entries if e.domain == SWITCH_DOMAIN]
    assert {e.unique_id for e in switches} == set(EXPECTED)
    for unique_id, (name, entity_id) in EXPECTED.items():
        assert _entity_id(hass, unique_id) == entity_id
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.attributes[ATTR_FRIENDLY_NAME] == name


async def test_existing_registry_entry_is_kept(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    fake_tftp: FakeTftp,
    config_entry: MockConfigEntry,
) -> None:
    """An entity registered by the pre-rewrite code keeps its entity_id."""
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        SWITCH_DOMAIN,
        DOMAIN,
        "DOU0001",
        config_entry=config_entry,
        suggested_object_id="renamed_by_user",
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert _entity_id(hass, "DOU0001") == old.entity_id == "switch.renamed_by_user"
    state = hass.states.get(old.entity_id)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_FRIENDLY_NAME] == "Relay_Hall"
    assert registry.async_get(old.entity_id).device_id is None
    assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_state_follows_poll(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    assert hass.states.get("switch.relay_hall").state == STATE_ON
    assert hass.states.get("switch.light_porch").state == STATE_OFF

    fake_clu.objects["DOU0001"][0] = 0
    fake_clu.objects["DOU0005"][0] = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("switch.relay_hall").state == STATE_OFF
    # nil from the CLU is "no value", not a reading.
    assert hass.states.get("switch.light_porch").state == STATE_UNKNOWN


async def test_poll_reads_only_declared_pairs(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    switch_pairs = [p for p in coordinator.pairs if p[0].startswith("DOU")]
    assert sorted(switch_pairs) == sorted((uid, 0) for uid in EXPECTED)

    fake_clu.requests.clear()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done(wait_background_tasks=True)

    fetches = [r.lua for r in fake_clu.requests if r.lua and "fetchValues" in r.lua]
    assert len(fetches) == 1
    for uid in EXPECTED:
        assert f"{{{uid},0}}" in fetches[0]


async def test_unavailable_when_clu_silent(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    coordinator.client.timeout = 0.05
    fake_clu.drop_next = 2  # the request and its one retry

    await coordinator.async_refresh()

    assert hass.states.get("switch.relay_hall").state == STATE_UNAVAILABLE

    await coordinator.async_refresh()

    assert hass.states.get("switch.relay_hall").state == STATE_ON


async def test_turn_on_and_off(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: "switch.light_porch"},
        blocking=True,
    )
    assert fake_clu.calls == [Call("DOU0005", "set", [0, 1])]
    assert hass.states.get("switch.light_porch").state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "switch.light_porch"},
        blocking=True,
    )
    assert fake_clu.calls[-1] == Call("DOU0005", "set", [0, 0])
    assert hass.states.get("switch.light_porch").state == STATE_OFF
    # The exact text the CLU receives, as the pre-rewrite client sent it.
    sent = [r.lua for r in fake_clu.requests if r.lua and ":set(" in r.lua]
    assert sent == ["DOU0005:set(0, 1)", "DOU0005:set(0, 0)"]
