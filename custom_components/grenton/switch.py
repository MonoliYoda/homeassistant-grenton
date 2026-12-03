"""Switches: Grenton digital outputs (DOUT)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GrentonConfigEntry
from .entity import GrentonEntity
from .objects import ObjectClass

PARALLEL_UPDATES = 0

VALUE = 0
"""DOUT feature 0: the output state, 0 or 1."""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        GrentonSwitch(coordinator, obj)
        for obj in coordinator.project.of_class(ObjectClass.DOUT)
    )


class GrentonSwitch(GrentonEntity, SwitchEntity):
    """A DOUT relay output. Unique ID: the object id (frozen)."""

    @property
    def is_on(self) -> bool | None:
        value = self.feature(VALUE)
        if isinstance(value, bool):
            return value
        if isinstance(value, int | float):
            return value != 0
        return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_call(f"set({VALUE}, 1)")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_call(f"set({VALUE}, 0)")
