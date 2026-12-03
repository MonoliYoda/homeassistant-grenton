"""Binary sensors: Grenton digital inputs (DIN)."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .objects import GrentonObject, ObjectClass

PARALLEL_UPDATES = 0

VALUE = 0
"""DIN feature 0: the input state, 0 (open) or 1 (closed)."""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        GrentonBinarySensor(coordinator, obj)
        for obj in coordinator.project.of_class(ObjectClass.DIN)
    )


class GrentonBinarySensor(GrentonEntity, BinarySensorEntity):
    """A digital input, on while closed. Unique ID: the object id (frozen).

    No device class: a DIN can be wired to a button, a contact or a detector,
    and ``om.lua`` does not say which.
    """

    def __init__(self, coordinator: GrentonCoordinator, obj: GrentonObject) -> None:
        super().__init__(coordinator, obj, pairs=[(obj.id, VALUE)])

    @property
    def is_on(self) -> bool | None:
        value = self.feature(VALUE)
        if isinstance(value, bool):
            return value
        if isinstance(value, int | float):
            return value != 0
        return None
