"""Fans: Grenton analog outputs (AnalogOUT) chosen as fans in the options.

Made for a ventilation unit (ERV) whose airflow follows an external 0-10 V
input: 10-100 % is written as 1-10 V. Off writes 0 V, which such a unit (e.g.
an IZZI) treats as "follow your own panel and schedule", so Off hands control
back rather than stopping the unit.

State always follows the CLU's value, so a change made on the CLU itself (a
boost button driving the same output) shows up as it happens.
"""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_FANS
from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .number import MAX_VOLTS, VALUE, read_volts
from .objects import GrentonObject, ObjectClass

PARALLEL_UPDATES = 0

SPEEDS = 10
"""Speeds 1-10: 10 % steps, written as 1-10 V."""
ON_VOLTS = 1.0
"""The output counts as on from this voltage up (the lowest speed)."""
DEFAULT_ON_PERCENTAGE = 100


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    fans = set(entry.options.get(CONF_FANS, []))
    async_add_entities(
        GrentonFan(coordinator, obj)
        for obj in coordinator.project.of_class(ObjectClass.ANALOG_OUT)
        if obj.id in fans
    )


class GrentonFan(GrentonEntity, FanEntity):
    """An AnalogOUT driving a fan's 0-10 V speed input.

    Unique ID: the object id (frozen; the same id a number would have had).
    ``turn_on`` without a percentage restores the last percentage Home
    Assistant set (100 % before any).
    """

    _attr_speed_count = SPEEDS
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: GrentonCoordinator, obj: GrentonObject) -> None:
        super().__init__(coordinator, obj, pairs=[(obj.id, VALUE)])
        self._last_on_percentage = DEFAULT_ON_PERCENTAGE

    @property
    def is_on(self) -> bool | None:
        volts = read_volts(self.feature(VALUE))
        return None if volts is None else volts >= ON_VOLTS

    @property
    def percentage(self) -> int | None:
        volts = read_volts(self.feature(VALUE))
        if volts is None:
            return None
        if volts < ON_VOLTS:
            return 0
        return min(100, round(volts * 100 / MAX_VOLTS))

    async def async_set_percentage(self, percentage: int) -> None:
        if percentage <= 0:
            await self.async_turn_off()
            return
        # Round up to the next 10 % step: 45 % runs at 5 V, never below 1 V.
        speed = min(SPEEDS, max(1, math.ceil(percentage * SPEEDS / 100)))
        self._last_on_percentage = speed * 100 // SPEEDS
        await self._async_call(f"set({VALUE}, {speed * MAX_VOLTS / SPEEDS:g})")

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        await self.async_set_percentage(
            self._last_on_percentage if percentage is None else percentage
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_call(f"set({VALUE}, 0)")
