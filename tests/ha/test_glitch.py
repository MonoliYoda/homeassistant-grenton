"""Failed reads: out-of-range readings never reach the state machine.

Same clock pattern as ``test_throttle.py``: ``freeze_time(tick=True)`` keeps
the event loop's clock moving, ``freezer.tick()`` jumps it, and
``async_fire_time_changed`` fires the timers that became due.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.climate import ATTR_CURRENT_TEMPERATURE, HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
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

from custom_components.grenton.const import GLITCH_HOLD, MEASURED_INTERVAL
from custom_components.grenton.glitch import ValidReading
from custom_components.grenton.protocol import LuaValue
from tests.ha.conftest import wait_for
from tests.lib.fake_clu import FakeClu

FLOOR = "sensor.temp_floor_temperature"  # ONE0001 (1-Wire), starts at 19.25
LIGHT = "sensor.touch4b_hall_panelsenslight_01_light"  # PAN0002, starts at 40
LIVING = "climate.thermostat_living"  # THE0001, current 20.5, heat

MODE, CURRENT = 8, 14
FAILED = -255  # the CLU's 1-Wire read-failure value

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


def _pending_holds(hass: HomeAssistant) -> list[object]:
    """Scheduled ends of a failed-read hold (``async_call_later`` jobs)."""
    return [
        handle
        for handle in get_scheduled_timer_handles(hass.loop)
        if not handle.cancelled()
        and any(
            isinstance(arg, HassJob)
            and getattr(arg.target, "__func__", None) is ValidReading._async_hold_over
            for arg in getattr(handle, "_args", None) or ()
        )
    ]


async def _show_21_6(
    hass: HomeAssistant, fake_clu: FakeClu, entry: MockConfigEntry
) -> None:
    """Bring the floor sensor to 21.6 (a jump past the deadband: at once)."""
    await _push(hass, fake_clu, entry, "ONE0001", 0, 21.6)
    assert _state(hass, FLOOR) == "21.6"


async def test_failed_read_keeps_last_value(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    await _show_21_6(hass, fake_clu, loaded_entry)
    changes = _changes(hass, FLOOR)

    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, FAILED)
    await _tick(hass, freezer, MEASURED_INTERVAL + 1)  # past any trailing publish

    assert _state(hass, FLOOR) == "21.6"
    assert changes == []


async def test_after_a_glitch_the_throttle_rule_applies(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    """As if the glitch never happened: 21.6 is still the published value."""
    await _show_21_6(hass, fake_clu, loaded_entry)
    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, FAILED)

    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, 21.7)
    assert _state(hass, FLOOR) == "21.6"  # under the deadband, inside 30 s: held
    await _tick(hass, freezer, MEASURED_INTERVAL)
    assert _state(hass, FLOOR) == "21.7"  # trailing publish

    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, FAILED)
    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, 22.2)
    assert _state(hass, FLOOR) == "22.2"  # a deadband away from 21.7: at once


async def test_persistent_failure_shows_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    await _show_21_6(hass, fake_clu, loaded_entry)
    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, FAILED)

    await _tick(hass, freezer, GLITCH_HOLD - 1)
    assert _state(hass, FLOOR) == "21.6"
    await _tick(hass, freezer, 2)
    assert _state(hass, FLOOR) == STATE_UNAVAILABLE

    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, 21.7)
    assert _state(hass, FLOOR) == "21.7"  # back at once, with that value


async def test_nothing_to_hold_is_unavailable_at_once(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    fake_clu.objects["ONE0001"][0] = None
    fake_clu.set_value("PAN0001", 0, 25)  # pushes the whole chunk
    await wait_for(hass, lambda: _state(hass, FLOOR) == STATE_UNKNOWN)

    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, FAILED)
    assert _state(hass, FLOOR) == STATE_UNAVAILABLE

    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, 20.0)
    assert _state(hass, FLOOR) == "20.0"


@pytest.mark.parametrize(
    ("value", "shown"),
    [(125, "125"), (-55, "-55"), (125.1, "21.6"), (-55.1, "21.6")],
)
async def test_temperature_bounds(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    value: float,
    shown: str,
) -> None:
    await _show_21_6(hass, fake_clu, loaded_entry)

    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, value)
    assert _state(hass, FLOOR) == shown


@pytest.mark.parametrize(("value", "shown"), [(101, "40"), (-1, "40"), (100, "100")])
async def test_light_bounds(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    value: float,
    shown: str,
) -> None:
    await _push(hass, fake_clu, loaded_entry, "PAN0002", 0, value)
    assert _state(hass, LIGHT) == shown


async def test_thermostat_failed_read(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    await _push(hass, fake_clu, loaded_entry, "THE0001", CURRENT, FAILED)
    state = hass.states.get(LIVING)
    assert state.state == HVACMode.HEAT
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 20.5

    await _push(hass, fake_clu, loaded_entry, "THE0001", MODE, 2)
    state = hass.states.get(LIVING)
    assert state.state == HVACMode.AUTO  # at once, inside the glitch
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] == 20.5

    await _tick(hass, freezer, GLITCH_HOLD + 1)
    state = hass.states.get(LIVING)
    assert state.state == HVACMode.AUTO  # never unavailable for a failed read
    assert state.attributes[ATTR_CURRENT_TEMPERATURE] is None

    await _push(hass, fake_clu, loaded_entry, "THE0001", CURRENT, 20.6)
    assert hass.states.get(LIVING).attributes[ATTR_CURRENT_TEMPERATURE] == 20.6


async def test_unload_during_hold_leaves_no_callback(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    await _push(hass, fake_clu, loaded_entry, "ONE0001", 0, FAILED)
    await _push(hass, fake_clu, loaded_entry, "THE0001", CURRENT, FAILED)
    assert len(_pending_holds(hass)) == 2

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()

    assert _pending_holds(hass) == []
    await _tick(hass, freezer, GLITCH_HOLD + 1)
