"""Measured values: a deadband plus a 30 s trailing publish, nothing else held.

Pushes come from the fake CLU; time moves with the Home Assistant test clock
(``freezer`` + ``async_fire_time_changed``), not by sleeping. The clock ticks
along with real time as well (``tick=True``): a frozen clock freezes the event
loop's too, and every UDP wait (``wait_for``, the client's timeouts) would
hang.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_PRESET_MODE,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, STATE_UNAVAILABLE
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HassJob,
    HomeAssistant,
    callback,
)
from homeassistant.helpers.event import async_track_state_change_event
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    get_scheduled_timer_handles,
)

from custom_components.grenton.const import MEASURED_INTERVAL
from custom_components.grenton.protocol import LuaValue
from custom_components.grenton.throttle import MeasuredValue
from tests.ha.conftest import wait_for
from tests.lib.fake_clu import FakeClu

TEMPERATURE = "sensor.temp_air_hall_temperature"  # PAN0001, starts at 21.5
LIGHT = "sensor.touch4b_hall_panelsenslight_01_light"  # PAN0002, starts at 40
LIVING = "climate.thermostat_living"  # THE0001, current 20.5, heat, target 21.5

MODE, POINT, CURRENT = 8, 3, 14

pytestmark = pytest.mark.freeze_time(tick=True)


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _push(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    entry: MockConfigEntry,
    object_id: str,
    index: int,
    value: LuaValue,
) -> None:
    """Push one change and wait until the coordinator holds it."""
    coordinator = entry.runtime_data.coordinator
    fake_clu.set_value(object_id, index, value)
    await wait_for(hass, lambda: coordinator.value((object_id, index)) == value)


def _changes(hass: HomeAssistant, entity_id: str) -> list[Event]:
    """Collect the state changes ``entity_id`` records from now on."""
    events: list[Event[EventStateChangedData]] = []

    @callback
    def record(event: Event[EventStateChangedData]) -> None:
        events.append(event)

    async_track_state_change_event(hass, entity_id, record)
    return events


def _state(hass: HomeAssistant, entity_id: str) -> str:
    return hass.states.get(entity_id).state


def _current(hass: HomeAssistant) -> float:
    return hass.states.get(LIVING).attributes[ATTR_CURRENT_TEMPERATURE]


def _pending_publishes(hass: HomeAssistant) -> list[object]:
    """Scheduled trailing publishes (``async_call_later`` jobs) of any entity."""
    return [
        handle
        for handle in get_scheduled_timer_handles(hass.loop)
        if not handle.cancelled()
        and any(
            isinstance(arg, HassJob)
            and getattr(arg.target, "__func__", None)
            is MeasuredValue._async_interval_over
            for arg in getattr(handle, "_args", None) or ()
        )
    ]


async def _dither(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    entry: MockConfigEntry,
    object_id: str,
    index: int,
) -> None:
    """20.7 and 20.8 alternately, once a simulated second for 120 s."""
    for second in range(120):
        await _push(hass, fake_clu, entry, object_id, index, (20.7, 20.8)[second % 2])
        await _tick(hass, freezer, 1)


async def test_dithering_sensor_is_throttled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    changes = _changes(hass, TEMPERATURE)

    await _dither(hass, freezer, fake_clu, loaded_entry, "PAN0001", 0)

    assert 1 <= len(changes) <= 5
    # The last push (20.8) shows within 30 s of the pushes stopping.
    await _tick(hass, freezer, MEASURED_INTERVAL - 1)
    assert _state(hass, TEMPERATURE) == "20.8"


@pytest.mark.parametrize(
    ("entity_id", "object_id", "start", "small", "large"),
    [
        (TEMPERATURE, "PAN0001", "21.5", 21.9, 22.0),  # deadband 0.5 °C
        (LIGHT, "PAN0002", "40", 44, 45),  # deadband 5 %
    ],
)
async def test_deadband(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    entity_id: str,
    object_id: str,
    start: str,
    small: float,
    large: float,
) -> None:
    await _push(hass, fake_clu, loaded_entry, object_id, 0, small)
    assert _state(hass, entity_id) == start  # held

    await _push(hass, fake_clu, loaded_entry, object_id, 0, large)
    assert _state(hass, entity_id) == str(large)  # a deadband away: at once

    await _push(hass, fake_clu, loaded_entry, object_id, 0, small)
    assert _state(hass, entity_id) == str(large)  # held again
    await _tick(hass, freezer, MEASURED_INTERVAL - 1)
    assert _state(hass, entity_id) == str(large)
    await _tick(hass, freezer, 1)
    assert _state(hass, entity_id) == str(small)  # trailing publish


async def test_quiet_sensor_publishes_at_once(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    """With nothing published for 30 s, a small change shows on its push."""
    await _tick(hass, freezer, MEASURED_INTERVAL + 1)

    await _push(hass, fake_clu, loaded_entry, "PAN0001", 0, 21.6)
    assert _state(hass, TEMPERATURE) == "21.6"


async def test_dithering_thermostat_is_throttled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    changes = _changes(hass, LIVING)

    await _dither(hass, freezer, fake_clu, loaded_entry, "THE0001", CURRENT)

    assert 1 <= len(changes) <= 5
    await _tick(hass, freezer, MEASURED_INTERVAL - 1)
    assert _current(hass) == 20.8


@pytest.mark.parametrize(
    ("index", "value", "check"),
    [
        (MODE, 2, lambda state: state.state == HVACMode.AUTO),
        (POINT, 23.0, lambda state: state.attributes[ATTR_TEMPERATURE] == 23.0),
    ],
)
async def test_thermostat_change_shows_at_once_with_latest_temperature(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    index: int,
    value: LuaValue,
    check: Callable[..., bool],
) -> None:
    await _push(hass, fake_clu, loaded_entry, "THE0001", CURRENT, 20.6)
    assert _current(hass) == 20.5  # held inside the 30 s window

    await _push(hass, fake_clu, loaded_entry, "THE0001", index, value)

    state = hass.states.get(LIVING)
    assert check(state)
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 20.6
    assert state.attributes[ATTR_PRESET_MODE] is not None


async def test_unavailable_shows_at_once(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    coordinator.client.timeout = 0.05
    await _push(hass, fake_clu, loaded_entry, "PAN0001", 0, 21.6)
    assert _state(hass, TEMPERATURE) == "21.5"  # held
    silent = True
    evaluate = fake_clu._evaluate

    def silent_registers(lua: str) -> str | None:
        if silent and lua.startswith("SYSTEM:clientRegister"):
            return None
        return evaluate(lua)

    monkeypatch.setattr(fake_clu, "_evaluate", silent_registers)

    await coordinator.async_renew()
    await coordinator.async_renew()
    assert _state(hass, TEMPERATURE) == STATE_UNAVAILABLE

    silent = False
    await coordinator.async_renew()
    assert _state(hass, TEMPERATURE) == "21.6"  # back, with the latest reading


async def test_unload_leaves_no_pending_publish(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    await _push(hass, fake_clu, loaded_entry, "PAN0001", 0, 21.6)
    assert _pending_publishes(hass)

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()

    assert _pending_publishes(hass) == []
    await _tick(hass, freezer, MEASURED_INTERVAL + 1)
