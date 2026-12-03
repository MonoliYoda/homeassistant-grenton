"""Lights: one per LEDRGB channel, brightness per channel, fades on the CLU."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_MODE,
    ColorMode,
)
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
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
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from tests.lib.fake_clu import Call, FakeClu

# unique ID → (entity_id, friendly name); the fixture's one LEDRGB object.
EXPECTED = {
    f"LED0001_{c}": (f"light.x100000003_ledrgb_01_{c}", f"x100000003_LEDRGB_01_{c}")
    for c in "rgbw"
}


async def test_one_light_per_channel(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    lights = [
        e
        for e in er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
        if e.domain == LIGHT_DOMAIN
    ]
    assert {e.unique_id for e in lights} == set(EXPECTED)
    for unique_id, (entity_id, name) in EXPECTED.items():
        assert registry.async_get_entity_id(LIGHT_DOMAIN, "grenton", unique_id) == (
            entity_id
        )
        state = hass.states.get(entity_id)
        assert state.attributes[ATTR_FRIENDLY_NAME] == name


async def test_brightness_per_channel(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    # Fixture levels: R 255, G 0, B 128, W 0 (feature 15).
    red = hass.states.get("light.x100000003_ledrgb_01_r")
    assert red.state == STATE_ON
    assert red.attributes[ATTR_BRIGHTNESS] == 255
    assert red.attributes[ATTR_COLOR_MODE] == ColorMode.BRIGHTNESS
    assert hass.states.get("light.x100000003_ledrgb_01_g").state == STATE_OFF
    blue = hass.states.get("light.x100000003_ledrgb_01_b")
    assert blue.attributes[ATTR_BRIGHTNESS] == 128
    assert hass.states.get("light.x100000003_ledrgb_01_w").state == STATE_OFF

    coordinator = loaded_entry.runtime_data.coordinator
    assert {p for p in coordinator.pairs if p[0] == "LED0001"} == {
        ("LED0001", 3),
        ("LED0001", 4),
        ("LED0001", 5),
        ("LED0001", 15),
    }


async def test_state_follows_poll(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.objects["LED0001"][15] = 64.4
    fake_clu.objects["LED0001"][3] = None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done(wait_background_tasks=True)

    white = hass.states.get("light.x100000003_ledrgb_01_w")
    assert white.state == STATE_ON
    assert white.attributes[ATTR_BRIGHTNESS] == 64
    assert hass.states.get("light.x100000003_ledrgb_01_r").state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("channel", "index"), [("r", 3), ("g", 4), ("b", 5), ("w", 12)]
)
async def test_turn_on_and_off(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    channel: str,
    index: int,
) -> None:
    entity_id = f"light.x100000003_ledrgb_01_{channel}"

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id, ATTR_BRIGHTNESS: 100},
        blocking=True,
    )
    assert fake_clu.calls == [Call("LED0001", "execute", [index, 100, 2000])]
    # The fade target shows at once, as before the rewrite.
    state = hass.states.get(entity_id)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_BRIGHTNESS] == 100

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert fake_clu.calls[-1] == Call("LED0001", "execute", [index, 0, 2000])
    assert hass.states.get(entity_id).state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    # No brightness given: full, as before the rewrite.
    assert fake_clu.calls[-1] == Call("LED0001", "execute", [index, 255, 2000])
    assert hass.states.get(entity_id).attributes[ATTR_BRIGHTNESS] == 255
    sent = [r.lua for r in fake_clu.requests if r.lua and ":execute(" in r.lua]
    assert sent == [
        f"LED0001:execute({index}, 100, 2000)",
        f"LED0001:execute({index}, 0, 2000)",
        f"LED0001:execute({index}, 255, 2000)",
    ]


async def test_failed_write_raises(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    loaded_entry.runtime_data.coordinator.client.timeout = 0.05
    fake_clu.drop_next = 1  # writes are never retried

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: "light.x100000003_ledrgb_01_g"},
            blocking=True,
        )

    assert fake_clu.calls == []
    assert hass.states.get("light.x100000003_ledrgb_01_g").state == STATE_OFF
