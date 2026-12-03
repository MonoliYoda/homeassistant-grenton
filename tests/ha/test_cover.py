"""Covers: every roller shutter, position as-is, motion from State."""

from __future__ import annotations

import pytest
from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_POSITION,
    SERVICE_CLOSE_COVER,
    SERVICE_OPEN_COVER,
    SERVICE_SET_COVER_POSITION,
    SERVICE_STOP_COVER,
    CoverEntityFeature,
    CoverState,
)
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_SUPPORTED_FEATURES,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import DOMAIN
from tests.ha.conftest import wait_for
from tests.lib.fake_clu import Call, FakeClu

# unique ID (the object id) → (entity_id, friendly name); the fixture's shutters.
EXPECTED = {
    "ROL0001": ("cover.shutter_living", "Shutter_Living"),
    "ROL0002": ("cover.shutter_kitchen", "Shutter_Kitchen"),
}
LIVING = "cover.shutter_living"
"""ROL0001: open (100 %), MaxTime 30000 ms in the fixture."""
KITCHEN = "cover.shutter_kitchen"
"""ROL0002: closed (0 %), MaxTime 45000 ms in the fixture."""


async def _call(
    hass: HomeAssistant, service: str, entity_id: str, **data: object
) -> None:
    await hass.services.async_call(
        COVER_DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


async def test_one_cover_per_shutter(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    registry = er.async_get(hass)
    covers = [
        e
        for e in er.async_entries_for_config_entry(registry, loaded_entry.entry_id)
        if e.domain == COVER_DOMAIN
    ]
    assert {e.unique_id for e in covers} == set(EXPECTED)
    for unique_id, (entity_id, name) in EXPECTED.items():
        assert registry.async_get_entity_id(COVER_DOMAIN, DOMAIN, unique_id) == (
            entity_id
        )
        state = hass.states.get(entity_id)
        assert state.attributes[ATTR_FRIENDLY_NAME] == name
        assert state.attributes[ATTR_DEVICE_CLASS] == "shutter"
        features = CoverEntityFeature(state.attributes[ATTR_SUPPORTED_FEATURES])
        assert features == (
            CoverEntityFeature.OPEN
            | CoverEntityFeature.CLOSE
            | CoverEntityFeature.STOP
            | CoverEntityFeature.SET_POSITION
        )
        assert not features & CoverEntityFeature.SET_TILT_POSITION

    living = hass.states.get(LIVING)
    assert living.state == CoverState.OPEN
    assert living.attributes[ATTR_CURRENT_POSITION] == 100
    kitchen = hass.states.get(KITCHEN)
    assert kitchen.state == CoverState.CLOSED
    assert kitchen.attributes[ATTR_CURRENT_POSITION] == 0


async def test_subscribes_state_position_and_max_time(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    pairs = loaded_entry.runtime_data.coordinator.pairs
    assert sorted(p for p in pairs if p[0] in EXPECTED) == [
        ("ROL0001", 0),
        ("ROL0001", 7),
        ("ROL0001", 9),
        ("ROL0002", 0),
        ("ROL0002", 7),
        ("ROL0002", 9),
    ]


async def test_position_and_motion_follow_push(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    def shown() -> tuple[str, int | None]:
        state = hass.states.get(LIVING)
        return state.state, state.attributes.get(ATTR_CURRENT_POSITION)

    fake_clu.set_value("ROL0001", 0, 2)  # down
    await wait_for(hass, lambda: shown() == (CoverState.CLOSING, 100))

    fake_clu.set_value("ROL0001", 7, 40)  # position reported as-is
    await wait_for(hass, lambda: shown() == (CoverState.CLOSING, 40))

    fake_clu.set_value("ROL0001", 0, 0)  # stopped part-way
    await wait_for(hass, lambda: shown() == (CoverState.OPEN, 40))

    fake_clu.set_value("ROL0001", 0, 1)  # up
    await wait_for(hass, lambda: shown() == (CoverState.OPENING, 40))

    fake_clu.set_value("ROL0001", 0, 3)  # blocked: neither opening nor closing
    await wait_for(hass, lambda: shown() == (CoverState.OPEN, 40))

    fake_clu.set_value("ROL0001", 7, 0)
    await wait_for(hass, lambda: shown() == (CoverState.CLOSED, 0))

    fake_clu.set_value("ROL0001", 7, None)
    await wait_for(hass, lambda: shown() == (STATE_UNKNOWN, None))


async def test_open_close_stop_move_for_max_time(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    await _call(hass, SERVICE_OPEN_COVER, KITCHEN)
    assert fake_clu.calls[-1] == Call("ROL0002", "execute", [0, 45000])

    await _call(hass, SERVICE_CLOSE_COVER, LIVING)
    assert fake_clu.calls[-1] == Call("ROL0001", "execute", [1, 30000])

    await _call(hass, SERVICE_STOP_COVER, LIVING)
    assert fake_clu.calls[-1] == Call("ROL0001", "execute", [3])

    sent = [r.lua for r in fake_clu.requests if r.lua and ":execute(" in r.lua]
    assert sent == [
        "ROL0002:execute(0, 45000)",
        "ROL0001:execute(1, 30000)",
        "ROL0001:execute(3)",
    ]


async def test_max_time_follows_the_clu(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    fake_clu.set_value("ROL0001", 9, 60000.0)
    await wait_for(hass, lambda: coordinator.value(("ROL0001", 9)) == 60000)

    await _call(hass, SERVICE_CLOSE_COVER, LIVING)
    sent = [r.lua for r in fake_clu.requests if r.lua and ":execute(" in r.lua]
    assert sent == ["ROL0001:execute(1, 60000)"]


async def test_no_full_move_without_max_time(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    fake_clu.set_value("ROL0001", 9, None)
    await wait_for(hass, lambda: coordinator.value(("ROL0001", 9)) is None)

    with pytest.raises(HomeAssistantError, match="MaxTime"):
        await _call(hass, SERVICE_CLOSE_COVER, LIVING)
    assert not [c for c in fake_clu.calls if c.object_id == "ROL0001"]

    # Stop and set-position need no MaxTime.
    await _call(hass, SERVICE_STOP_COVER, LIVING)
    assert fake_clu.calls[-1] == Call("ROL0001", "execute", [3])


async def test_set_position(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    for position in (50, 0, 100):
        await _call(
            hass, SERVICE_SET_COVER_POSITION, LIVING, **{ATTR_POSITION: position}
        )
        assert fake_clu.calls[-1] == Call("ROL0001", "execute", [10, position])
    sent = [r.lua for r in fake_clu.requests if r.lua and ":execute(" in r.lua]
    assert sent == [
        "ROL0001:execute(10, 50)",
        "ROL0001:execute(10, 0)",
        "ROL0001:execute(10, 100)",
    ]
