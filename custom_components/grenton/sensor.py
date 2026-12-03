"""Sensors: touch-panel temperature and light, 1-Wire temperature."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .objects import GrentonObject, ObjectClass

PARALLEL_UPDATES = 0

VALUE = 0
"""Feature 0 of every sensor class: the reading."""


@dataclass(frozen=True, slots=True)
class SensorKind:
    """How one object class becomes a sensor."""

    suffix: str
    """Appended to the object name, as before the rewrite (frozen)."""
    unit: str
    """Unit of measurement (frozen: a change starts a new statistics series)."""
    device_class: SensorDeviceClass | None


SENSOR_KINDS: dict[int, SensorKind] = {
    ObjectClass.PANEL_SENS_TEMP: SensorKind(
        "Temperature", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE
    ),
    ObjectClass.ONEWIRE_SENSOR: SensorKind(
        "Temperature", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE
    ),
    ObjectClass.PANEL_SENS_LIGHT: SensorKind("Light", PERCENTAGE, None),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        GrentonSensor(coordinator, obj, SENSOR_KINDS[obj.cls])
        for obj in coordinator.project.of_class(*SENSOR_KINDS)
    )


class GrentonSensor(GrentonEntity, SensorEntity):
    """A measuring object. Unique ID: the object id (frozen).

    Named ``<object name> <Temperature|Light>`` and measured in ``°C`` or
    ``%``, exactly as before the rewrite.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: GrentonCoordinator, obj: GrentonObject, kind: SensorKind
    ) -> None:
        super().__init__(coordinator, obj, pairs=[(obj.id, VALUE)])
        self._attr_name = f"{obj.name or obj.id} {kind.suffix}"
        self._attr_native_unit_of_measurement = kind.unit
        self._attr_device_class = kind.device_class

    @property
    def native_value(self) -> float | None:
        value = self.feature(VALUE)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return value
